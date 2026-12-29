"""Prepares and runs one PX4 simulation: PX4's own flight code with PX4's own headless aircraft model (SIH).

It flies the same missions and scenarios as the ArduPilot tests. Needs no ground station and no network:
PX4's MAVLink startup is replaced with nothing.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from ..ardupilot.sitl import FINISHED, HOME, KILLED, Scenario, SimulationFailed, SimulationKilled, fault_params, mission_home
from .analysis import TOPICS

DATA = resources.files("deadreckon.px4") / "data"


@dataclass(frozen=True)
class Vehicle:
    airframe: int
    extra: tuple = ()


VEHICLES = {"copter": Vehicle(10040), "plane": Vehicle(10041)}

# What the test needs, applied last. The receiver is ours, and our missions circle instead of landing.
RELAY = (("SENS_EN_GPSSIM", 0), ("MIS_TKO_LAND_REQ", 0), ("SDLOG_MODE", 1), ("NAV_DLL_ACT", 0))

# From a real aircraft's parameter file, keep what decides how it navigates and reacts. Where sensors sit,
# how late they report, and how the airframe is tuned describe hardware that the simulated one does not have.
NAVIGATION = re.compile(r"^(EKF2_(?!.*(_POS_|_DELAY|IMU_POS|MULTI_|OF_|EV_|RNG_))|COM_(POS|VEL|ARM_EKF|FAIL_ACT|OBL|POSCTL)|"
                        r"SENS_GPS_|NAV_(?!DLL)|RTL_|GF_|MIS_(?!TKO_LAND)|WV_)")

FAULTS = {
    # SIM_BARO_OFF_P is added in pascals. At the test field a metre of height is about 11.3 Pa.
    "baro_offset": ("m", lambda v: {"SIM_BARO_OFF_P": -11.3 * v}),
    "compass_offset": ("gauss, forward", lambda v: {"SIM_MAG_OFFSET_X": v}),
}  # PX4's built-in simulator has no way to upset the gyros and accelerometers

NAV, JUMP = {16, 17, 19, 20, 21, 22}, 177


def split_params(params: dict):
    """(applied, ignored) for a real aircraft's parameters."""
    used = {k: v for k, v in params.items() if NAVIGATION.match(k)}
    return used, {k: v for k, v in params.items() if k not in used}


def _mission(text: str, home) -> str:
    """The same QGC WPL 110 mission the ArduPilot test flies, in the few numbers our PX4 module needs."""
    out = []
    for row in text.splitlines()[2:]:  # the first row is home
        f = row.split()
        if len(f) < 11:
            continue
        frame, cmd, p1, p2, lat, lon, alt = int(f[2]), int(f[3]), float(f[4]), float(f[5]), f[8], f[9], float(f[10])
        if cmd == JUMP:  # item numbers here do not count home, and PX4 has no "forever"
            p1, p2 = p1 - 1, p2 if p2 >= 0 else 10000
        elif cmd not in NAV or frame not in (0, 3):
            raise SimulationFailed(f"the PX4 test does not support mission command {cmd} in frame {frame}")
        elif frame == 0:
            alt -= home[2]
        out.append(f"{cmd} {lat} {lon} {alt:g} {p1:g} {p2:g}")
    if not out:
        raise SimulationFailed("the mission has no items after home")
    return "\n".join(out) + "\n"


def prepare(workdir: Path, vehicle: str, scenario: Scenario, mission: str, params: dict, seed=1, wind=0.0):
    """Writes every input of the run and returns their fingerprint, which excludes the autopilot."""
    if wind:
        raise SimulationFailed("PX4's built-in simulator has no wind")
    shutil.rmtree(workdir, ignore_errors=True)
    for d in ("bin", "etc/logging"):
        (workdir / d).mkdir(parents=True)
    home = mission_home(mission) if mission.startswith("QGC") else HOME
    cfg = [f"{k} {getattr(scenario, k):.10g}" for k in ("jump", "accel", "speed", "cap", "start", "duration", "after", "delay")]
    cfg += ["dir " + " ".join(f"{x:.10g}" for x in scenario.dir), f"loss {int(scenario.loss)}", f"seed {seed}"]
    cfg += [f"fault {k} {v:.10g}" for k, v in fault_params(scenario, FAULTS).items()]
    settings = {**params, **dict(VEHICLES[vehicle].extra + RELAY)}
    files = {
        "deadreckon.cfg": "\n".join(cfg) + "\n",
        "mission.txt": _mission(mission, home),
        # Startup files PX4 finds before its own of the same name. Parameters are set here, after the
        # airframe's defaults, because PX4 forgets an earlier setting that equals its built-in default.
        "bin/px4-rc.mavlink": "# deadreckon: no network\n",
        "bin/px4-rc.sihsim": (DATA / "px4-rc.sihsim").read_text(encoding="utf-8").replace(
            "# PARAMETERS\n", "".join(f"param set {k} {v:.10g}\n" for k, v in sorted(settings.items()))),
        "etc/logging/logger_topics.txt": "".join(f"{k} {ms}\n" for k, ms in TOPICS.items()),
    }
    digest = hashlib.sha256()
    for name, text in {**files, "home": json.dumps(home), "airframe": str(VEHICLES[vehicle].airframe)}.items():
        digest.update(json.dumps([name, text]).encode())
        if name in files:
            (workdir / name).write_text(text, encoding="utf-8")
    return digest.hexdigest()


STARTUP, SILENCE = 60, 30  # s of real time to start, which normally takes two, and between signs of life
ATTEMPTS = 4
stalls = []  # why each flight thrown away in this process was thrown away; campaigns report how many

_taken, _lock = set(), threading.Lock()


def _free_instance():
    """PX4 names its control socket after an instance number, from 0 to 249. Find one nobody is using."""
    with _lock:
        for i in random.sample(range(1, 250), 249):
            if i not in _taken and not os.path.exists(f"/tmp/px4-sock-{i}"):
                _taken.add(i)
                return i
    raise SimulationFailed("too many PX4 simulations are running; if none are, delete /tmp/px4-sock-*")


def _finished_log(workdir, deadline):
    """The logger runs behind the flight; stopping PX4 early would cut the end off."""
    while True:
        logs = sorted((workdir / "log").glob("*/*.ulg"))
        if logs:
            with open(logs[-1], "rb") as f:
                f.seek(max(0, logs[-1].stat().st_size - (4 << 20)))
                if b"deadreckon: test complete" in f.read():
                    return logs[-1]
        if time.monotonic() > deadline:
            return logs[-1] if logs else None
        time.sleep(0.1)


class _Stalled(SimulationFailed):
    pass


def fly(binary: Path, workdir: Path, vehicle: str, home, speedup=20, timeout=600) -> Path:
    """Runs a prepared directory to the end and returns the ULog.

    Now and then PX4's simulation stops working: its startup script hangs, or its simulated timers stop and
    sensors go quiet with them. That says nothing about navigation, so the flight is thrown away, counted in
    `stalls` and flown again. Those symptoms are the only reason; how the aircraft navigated never is."""
    for attempt in range(ATTEMPTS):
        try:
            return _fly(binary, workdir, vehicle, home, speedup, timeout)
        except _Stalled as why:
            stalls.append(str(why))
            print(f"Discarding a flight ({why}); flying it again.", flush=True)
            for name in ("log", "dataman", "parameters.bson", "parameters_backup.bson", "result.txt", "progress.txt"):
                old = Path(workdir) / name
                shutil.rmtree(old, ignore_errors=True) if old.is_dir() else old.unlink(missing_ok=True)
    raise SimulationFailed(f"PX4's simulation stalled {ATTEMPTS} times in a row; see {workdir}/console.txt")


def _fly(binary, workdir, vehicle, home, speedup, timeout):
    workdir, binary = Path(workdir).resolve(), Path(binary).resolve()
    rootfs, result, progress = binary.parent.parent / "etc", workdir / "result.txt", workdir / "progress.txt"
    if not (rootfs / "init.d-posix" / "rcS").exists():
        raise SimulationFailed(f"PX4's startup files are missing from {rootfs}")
    for part in rootfs.iterdir():  # a real directory, so that our own logging list can sit in it
        link = workdir / "etc" / part.name
        if part.name != "logging" and not link.is_symlink():
            link.symlink_to(part)
    if not shutil.which("bc"):  # PX4's startup multiplies a few timeouts with it
        shim = workdir / "bin" / "bc"
        shim.write_text('#!/bin/sh\nread -r x; awk "BEGIN { print $x }"\n', encoding="utf-8")
        shim.chmod(0o755)
    i = _free_instance()
    env = {k: v for k, v in os.environ.items() if k in ("HOME", "TMPDIR", "LANG", "LD_LIBRARY_PATH")}
    env.update(PATH=os.pathsep.join([str(workdir / "bin"), str(binary.parent), os.environ.get("PATH", "/usr/bin:/bin")]),
               PX4_SYS_AUTOSTART=str(VEHICLES[vehicle].airframe), PX4_SIM_SPEED_FACTOR=f"{speedup:g}",
               PX4_HOME_LAT=str(home[0]), PX4_HOME_LON=str(home[1]), PX4_HOME_ALT=str(home[2]))
    log = None
    with open(workdir / "console.txt", "wb") as out:
        proc = subprocess.Popen([str(binary), "-d", "-i", str(i), "-w", str(workdir), str(rootfs)], cwd=workdir,
                                env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                start_new_session=True)
        try:
            limit, ready = time.monotonic() + timeout, time.monotonic() + STARTUP
            beat, heard = "", None
            while not result.exists() or not result.read_text(encoding="utf-8").endswith("\n"):
                if proc.poll() is not None:
                    if proc.returncode in KILLED:
                        raise SimulationKilled(f"something stopped the simulator from outside ({proc.returncode})")
                    raise SimulationFailed(f"PX4 exited early ({proc.returncode}); see {workdir}/console.txt")
                if ready and b"Startup script returned" in (workdir / "console.txt").read_bytes():
                    ready, heard = None, time.monotonic()
                if ready and time.monotonic() > ready:
                    raise _Stalled(f"PX4's startup script stalled for {STARTUP} s")
                now = progress.read_text(encoding="utf-8") if progress.exists() else ""
                if now != beat:
                    beat, heard = now, time.monotonic()
                if heard and time.monotonic() > heard + SILENCE:
                    raise _Stalled(f"PX4's simulation went quiet {beat.strip() or '0'} s in")
                if time.monotonic() > limit:
                    raise SimulationFailed(f"no result after {timeout:g} s; see {workdir}/console.txt")
                time.sleep(0.1)
            said = result.read_text(encoding="utf-8").strip()
            if said.startswith("simulator stalled"):
                raise _Stalled(said)
            refused = re.findall(r"Parameter (\w+) not found", (workdir / "console.txt").read_text(encoding="utf-8", errors="replace"))
            if refused:
                raise SimulationFailed(f"this PX4 has no parameter {', '.join(sorted(set(refused)))}")
            if said in FINISHED:
                log = _finished_log(workdir, time.monotonic() + 30)
        finally:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                pass
            try:  # PX4 and anything its startup script left behind
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            proc.wait()
            for leftover in (f"/tmp/px4-sock-{i}", f"/tmp/px4_lock-{i}"):  # ours: named after our instance
                if os.path.exists(leftover):
                    os.unlink(leftover)
            _taken.discard(i)
    if log is None:
        raise SimulationFailed(f"the flight did not finish: {said}; see {workdir}/console.txt")
    return log
