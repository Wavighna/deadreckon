"""Prepares and runs one ArduPilot simulation. Needs no ground station and no MAVLink."""
from __future__ import annotations

import hashlib
import json
import math
import random
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
from dataclasses import asdict, dataclass
from importlib import resources
from pathlib import Path

from ..rng import Stream

DATA = resources.files("deadreckon.ardupilot") / "data"
HOME = (-35.363262, 149.165237, 584.0, 353.0)  # ArduPilot's usual test field


class SimulationFailed(RuntimeError):
    pass


class SimulationKilled(SimulationFailed):
    """Something outside the test stopped the simulator, so the flight says nothing about the autopilot."""


KILLED = tuple(-int(getattr(signal, n)) for n in ("SIGINT", "SIGTERM", "SIGKILL", "SIGHUP") if hasattr(signal, n))


@dataclass(frozen=True)
class Scenario:
    """What happens to the aircraft's sensors, the same for every autopilot. It starts `start` seconds after
    take-off, stops after `duration`, and can combine:

    a false offset along `dir` (north, east, up): a `jump`, growing at `accel` until it moves at `speed`,
    and staying put once it reaches `cap` (0: never); positions and velocities from `delay` seconds ago;
    `loss` of every fix; and `faults` in other sensors, as (name, size) pairs from FAULTS."""
    dir: tuple = (0.0, 1.0, 0.0)
    jump: float = 0.0
    accel: float = 0.0
    speed: float = 0.0
    start: float = 90.0
    duration: float = 240.0
    after: float = 60.0
    cap: float = 0.0
    delay: float = 0.0
    loss: bool = False
    faults: tuple = ()

    def offset(self, tau):
        """Size of the false offset, m, `tau` seconds after it begins. The relays do the same sum."""
        d = self.jump + 0.0 * tau
        if self.accel:
            ramp = self.speed / self.accel
            d += 0.5 * self.accel * tau ** 2 if tau < ramp else self.speed * (tau - 0.5 * ramp)
        return min(d, self.cap) if self.cap else d

    def quiet(self):
        """The control: the same flight and the same relay, with nothing wrong."""
        return Scenario(start=self.start, duration=self.duration, after=self.after)

    @classmethod
    def load(cls, d: dict):
        """From JSON, where tuples became lists. Unknown settings are an error, never ignored."""
        fix = {"faults": lambda v: tuple((str(a), float(b)) for a, b in v), "dir": tuple}
        return cls(**{k: fix.get(k, lambda v: v)(v) for k, v in d.items()})


SCENARIOS = {
    "slow_drift": Scenario(accel=0.02, speed=3.0),
    "jump": Scenario(jump=300.0),
    "altitude_drift": Scenario(dir=(0.0, 0.0, 1.0), accel=0.01, speed=0.5),
    "carry_off": Scenario(accel=0.05, speed=3.0, cap=150.0),
    "replay": Scenario(delay=60.0),
    "gps_loss": Scenario(loss=True, duration=120.0),
    "baro_offset": Scenario(faults=(("baro_offset", 40.0),)),
    "compass_offset": Scenario(faults=(("compass_offset", 0.15),)),
    "gyro_bias": Scenario(faults=(("gyro_bias", 0.03),)),
    "accel_bias": Scenario(faults=(("accel_bias", 1.0),)),
}

# Sensor faults: the unit of their size, and the simulator parameters that cause them.
FAULTS = {
    "baro_offset": ("m", lambda v: {"SIM_BARO_GLITCH": v, "SIM_BAR2_GLITCH": v}),
    "compass_offset": ("gauss, forward", lambda v: {f"SIM_MAG{i}_OFS_X": 1000 * v for i in (1, 2, 3)}),
    "gyro_bias": ("rad/s, every gyro, roll axis", lambda v: {f"SIM_GYR{i}_BIAS_X": v for i in (1, 2, 3)}),
    "accel_bias": ("m/s2, every accelerometer, forward", lambda v: {f"SIM_ACC{i}_BIAS_X": v for i in (1, 2, 3)}),
}


def fault_params(scenario, table):
    """The parameters a simulator needs changed during the attack, or an error if it has no such fault."""
    out = {}
    for name, size in scenario.faults:
        if name not in table:
            raise SimulationFailed(f"this simulator cannot produce the sensor fault {name!r}")
        out.update(table[name][1](size))
    return out


@dataclass(frozen=True)
class Vehicle:
    binary: str
    model: str
    auto_mode: int
    defaults: str
    extra: tuple = ()


VEHICLES = {
    "plane": Vehicle("arduplane", "plane", 10, "plane.parm"),
    # Copter normally wants a pilot to raise the throttle before an AUTO take-off.
    "copter": Vehicle("arducopter", "+", 3, "copter.parm", (("AUTO_OPTIONS", 3),)),
}

# What the relay needs. Applied last, over everything else.
RELAY = (("SCR_ENABLE", 1), ("SCR_HEAP_SIZE", 300000), ("SCR_SDEV_EN", 1), ("SCR_SDEV1_PROTO", 5),
         ("SERIAL3_PROTOCOL", 5), ("SERIAL4_PROTOCOL", -1), ("GPS1_TYPE", 1), ("GPS2_TYPE", 2),
         ("GPS_PRIMARY", 1), ("GPS_AUTO_SWITCH", 0), ("GPS_AUTO_CONFIG", 0), ("LOG_DISARMED", 0),
         ("LOG_BACKEND_TYPE", 1), ("LOG_FILE_BUFSIZE", 4096), ("LOG_FILE_RATEMAX", 10))  # the logger cannot keep up otherwise

# From a real aircraft's parameter file, keep what decides how it navigates and reacts. Calibration,
# wiring and tuning describe hardware that the simulated airframe does not have.
NAVIGATION = re.compile(r"^(EK2_|EK3_|AHRS_|FS_|FENCE_|NAVL1_|WP_|WPNAV_|RTL_|TKOFF_|AIRSPEED_|ARSPD_USE|"
                        r"GPS_(NAVFILTER|MIN_ELEV|SBAS|HDOP)|GPS_HDOP_GOOD|PLND_ENABLED|TERRAIN_|LAND_|"
                        r"AUTO_|THR_FAILSAFE|BARO_ALT|COMPASS_USE|RNGFND_LANDING)")


def read_params(text: str):
    """NAME VALUE or NAME,VALUE per line, as Mission Planner, QGroundControl and MAVProxy save them."""
    out = {}
    for line in text.splitlines():
        parts = re.split(r"[\s,=]+", line.split("#")[0].strip())
        if len(parts) == 5 and parts[0].isdigit():  # QGroundControl: sysid compid name value type
            parts = parts[2:4]
        if len(parts) >= 2 and re.fullmatch(r"[A-Z][A-Z0-9_]{0,15}", parts[0]):
            try:
                out[parts[0]] = float(parts[1])
            except ValueError:
                continue
    return out


def split_params(params: dict):
    """(applied, ignored) for a real aircraft's parameters."""
    used = {k: v for k, v in params.items() if NAVIGATION.match(k)}
    return used, {k: v for k, v in params.items() if k not in used}


def default_mission(vehicle: str) -> str:
    """A closed loop: about 6 km at 22 m/s for a plane, about 2 km for a copter."""
    lat, lon, alt, _ = HOME
    scale, height = (1.0, 100) if vehicle == "plane" else (0.35, 60)
    legs = [(900, 200), (1300, 1200), (600, 2000), (-500, 1900), (-900, 900), (-300, -100)]
    rows = ["QGC WPL 110", f"0 1 0 16 0 0 0 0 {lat} {lon} {alt:.0f} 1"]

    def add(cmd, p1, p2, n, e, z):
        y, x = lat + n * scale / 111319.5, lon + e * scale / 111319.5 / math.cos(math.radians(lat))
        rows.append(f"{len(rows) - 1} 0 3 {cmd} {p1} {p2} 0 0 {y:.7f} {x:.7f} {z} 1")

    add(22, 15, 0, 300, 0, height)
    for n, e in legs:
        add(16, 0, 0, n, e, height + 20)
    rows.append(f"{len(rows) - 1} 0 3 177 2 -1 0 0 0 0 0 1")  # go round again
    return "\n".join(rows) + "\n"


def seeded_mission(vehicle: str, seed) -> str:
    """The default mission for seed 0, otherwise a loop of its own for each seed: turned, resized and bent."""
    if str(seed) == "0":
        return default_mission(vehicle)
    u = Stream(seed, "autopilot-route").uniform((8, 2))
    lat, lon, alt, _ = HOME
    size, height = (1.0, 100) if vehicle == "plane" else (0.35, 60)
    turn, way = 2 * math.pi * u[6, 0], -1 if u[6, 1] < 0.5 else 1
    around = [turn + way * 2 * math.pi * (i + 0.5 * (u[i, 0] - 0.5)) / 6 for i in range(6)]
    ring = [((900 + 500 * u[i, 1]) * math.cos(a), (900 + 500 * u[i, 1]) * math.sin(a)) for i, a in enumerate(around)]
    rows = default_mission(vehicle).splitlines()[:3]  # header, home and the take-off
    for n, e in ring:
        y, x = lat + size * n / 111319.5, lon + size * e / 111319.5 / math.cos(math.radians(lat))
        rows.append(f"{len(rows) - 1} 0 3 16 0 0 0 0 {y:.7f} {x:.7f} {height + 20} 1")
    rows.append(f"{len(rows) - 1} 0 3 177 2 -1 0 0 0 0 0 1")
    return "\n".join(rows) + "\n"


def mission_home(text: str):
    """Fly from where the mission says home is."""
    rows = [r.split() for r in text.splitlines()[1:] if r.strip()]
    if not text.startswith("QGC WPL 110") or not rows or len(rows[0]) < 11:
        raise SimulationFailed("the mission must be a QGC WPL 110 waypoint file (Mission Planner's or "
                               "MAVProxy's format; QGroundControl .plan files need exporting first)")
    lat, lon, alt = (float(x) for x in rows[0][8:11])
    if lat == 0 and lon == 0:
        raise SimulationFailed("mission item 0 must hold the home position")
    return lat, lon, alt, 0.0


def _lua(cfg: dict) -> str:
    def value(v):
        if isinstance(v, (tuple, list)):
            return "{" + ", ".join(value(x) for x in v) + "}"
        return json.dumps(v)  # numbers, strings and booleans read the same in Lua
    return "local CFG = {" + ", ".join(f"{k} = {value(v)}" for k, v in cfg.items()) + "}\n"


FINISHED = ("complete", "disarmed in flight")

_taken, _lock = set(), threading.Lock()


def _free_instance():
    """ArduPilot derives its network ports from an instance number. Find one nobody is using, starting
    somewhere random so that several copies of deadreckon do not race for the same one."""
    with _lock:
        first = random.randrange(2000)
        for i in range(first, first + 200):
            if i in _taken:
                continue
            try:
                with socket.socket() as a, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as b:
                    a.bind(("127.0.0.1", 5760 + 10 * i))
                    b.bind(("127.0.0.1", 5501 + 10 * i))
            except OSError:
                continue
            _taken.add(i)
            return i
    raise SimulationFailed("no free ports for the simulator")


def prepare(workdir: Path, vehicle: str, scenario: Scenario, mission: str, params: dict, seed=1, wind=0.0):
    """Writes every input of the run and returns their fingerprint, which excludes the autopilot.

    ArduPilot's simulator draws its own sensor noise and takes no seed, so `seed` is accepted and unused."""
    v = VEHICLES[vehicle]
    shutil.rmtree(workdir, ignore_errors=True)
    (workdir / "scripts").mkdir(parents=True)
    cfg = {**asdict(scenario), "arm_mode": v.auto_mode, "auto_mode": v.auto_mode,
           "faults": tuple(fault_params(scenario, FAULTS).items())}
    files = {
        "scripts/deadreckon.lua": _lua(cfg) + (DATA / "spoof.lua").read_text(encoding="utf-8"),
        "mission.txt": mission,
        "vehicle.parm": (DATA / v.defaults).read_text(encoding="utf-8"),
        "yours.parm": "".join(f"{k} {x:.10g}\n" for k, x in sorted(params.items())),
        "relay.parm": "".join(f"{k} {x}\n" for k, x in v.extra + RELAY
                              + ((("SIM_WIND_SPD", wind), ("SIM_WIND_DIR", 180)) if wind else ())),
    }
    digest = hashlib.sha256()
    for name, text in files.items():
        (workdir / name).write_text(text, encoding="utf-8")
        digest.update(json.dumps([name, text]).encode())
    return digest.hexdigest()


def _wait_for_log(workdir, deadline):
    """The logger runs behind the flight; stopping the simulator early would cut the end off."""
    while time.monotonic() < deadline:
        for log in (workdir / "logs").glob("*.BIN"):
            with open(log, "rb") as f:
                f.seek(max(0, log.stat().st_size - (8 << 20)))
                if b"deadreckon: test complete" in f.read():
                    return
        if (workdir / "result.txt").read_text(encoding="utf-8").strip() not in FINISHED + ("",):
            return
        time.sleep(0.2)


def fly(binary: Path, workdir: Path, vehicle: str, home, speedup=20, timeout=600) -> Path:
    """Runs a prepared directory to the end and returns the DataFlash log."""
    workdir = Path(workdir).resolve()
    result = workdir / "result.txt"
    cmd = [str(Path(binary).resolve()), "--model", VEHICLES[vehicle].model, "--speedup", str(speedup),
           "--home", ",".join(str(x) for x in home), "--defaults", "vehicle.parm,yours.parm,relay.parm",
           "--instance", str(_free_instance()), "--wipe"]
    for port in (0, 1, 2):
        cmd += [f"--serial{port}", "none"]
    with open(workdir / "console.txt", "wb") as out:
        proc = subprocess.Popen(cmd, cwd=workdir, stdout=out, stderr=subprocess.STDOUT)
        try:
            limit = time.monotonic() + timeout
            while not result.exists():
                if proc.poll() is not None:
                    if proc.returncode in KILLED:
                        raise SimulationKilled(f"something stopped the simulator from outside ({proc.returncode})")
                    # Apple chips kill a program that divides by zero while ArduPilot's trap for it is on. The compiler can cause one by
                    # moving a division ahead of its zero check, as it does in ArduPlane 4.6.3.
                    hint = " If this build runs on Linux, try --param SIM_FLOAT_EXCEPT=0." if proc.returncode == -signal.SIGILL else ""
                    raise SimulationFailed(f"ArduPilot exited early ({proc.returncode}); see {workdir}/console.txt.{hint}")
                if time.monotonic() > limit:
                    raise SimulationFailed(f"no result after {timeout} s; see {workdir}/console.txt")
                time.sleep(0.1)
            _wait_for_log(workdir, time.monotonic() + 30)
        finally:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
    said = result.read_text(encoding="utf-8").strip()
    if said not in FINISHED:
        raise SimulationFailed(f"the flight did not finish: {said}; see {workdir}/console.txt")
    logs = sorted((workdir / "logs").glob("*.BIN"))
    if not logs:
        raise SimulationFailed("ArduPilot wrote no log")
    return logs[-1]
