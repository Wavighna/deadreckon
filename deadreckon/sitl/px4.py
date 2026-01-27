"""PX4 SIH in software. Only the new local instance is addressed, through its own client."""
from __future__ import annotations

import os
import random
import re
import subprocess
import time
from pathlib import Path

from ..ardupilot.install import sha256
from ..ardupilot.sitl import SimulationFailed
from . import HEIGHT, HOME, OUTAGE, RECOVERY, SETTLE

VERSION = "1.17.0"
COMMIT = "d6f12ad1c4f70ad3230afd7d86e971421e02fef4"


def _startup(build):
    # The pinned SIH airframe needs neither MAVLink streams nor a DDS agent.
    # Use a local startup copy so nothing can connect a real vehicle to this test.
    script = (build / "etc/init.d-posix/rcS").read_text(encoding="utf-8")
    skip = ("uxrce_dds_client start ", ". px4-rc.mavlink", "mavlink boot_complete")
    if not all(any(line.startswith(x) for line in script.splitlines()) for x in skip):
        raise SimulationFailed("Unexpected PX4 startup script. Use the pinned build.")
    return "\n".join(line for line in script.splitlines() if not line.startswith(skip)) + "\n"


def fly(build, work: Path, outage: bool, speed: float):
    build = Path(build).resolve()
    work = work.resolve()
    work.mkdir(parents=True)
    binary = build / "bin/px4"
    if not binary.is_file():
        raise SimulationFailed("Pass --px4-build /path/to/build/px4_sitl_default")
    startup = work / "start"
    startup.write_text(_startup(build), encoding="utf-8")
    settings = dict(PX4_SIM_MODEL="sihsim_quadx", PX4_SIM_SPEED_FACTOR=str(speed),
                    PX4_PARAM_MIS_TAKEOFF_ALT=str(HEIGHT), PX4_HOME_LAT=str(HOME[0]),
                    PX4_HOME_LON=str(HOME[1]), PX4_HOME_ALT=str(HOME[2]))
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "TMPDIR")}
    env.update(settings)
    env["HOME"] = str(work)
    instance = str(random.SystemRandom().randrange(20, 220))
    console = work / "console.txt"
    deadline = time.monotonic() + 180

    def check():
        if proc.poll() is not None or time.monotonic() > deadline:
            raise SimulationFailed("PX4 exited or timed out. Check the simulator build and airframe.")

    def client(module, *args):
        check()
        cmd = [build / "bin" / ("px4-" + module), "--instance", instance, *args]
        result = subprocess.run(cmd, cwd=work, env=env, capture_output=True, text=True, timeout=8)
        # The shutdown client can see EOF (255) as the daemon closes its socket.
        if result.returncode and not (module == "shutdown" and result.returncode == 255):
            raise SimulationFailed(f"PX4 {module} failed: {result.stderr[:200]}")
        return result.stdout

    def clock():
        stamp = re.search(r"Uptime \(since boot\): (\d+) s", client("system_time", "get"))
        if not stamp:
            raise SimulationFailed("missing PX4 simulation time")
        return int(stamp[1])

    def wait_until(until):
        while True:
            t = clock()
            if t >= until:
                return t
            time.sleep(min(0.7, (until - t) / speed))

    cmd = [binary, "-d", "-i", instance, "-s", "start", build / "etc", "-w", work]
    with console.open("wb") as out:
        proc = subprocess.Popen(cmd, env=env, cwd=work, stdout=out, stderr=out)
        try:
            while "Ready for takeoff" not in console.read_text(errors="replace"):
                check()
                time.sleep(0.1)
            wait_until(clock() + 3)
            client("commander", "takeoff")
            # SIH needs about 22 s to reach the commanded hover. Check the
            # actual height and the observed outage from ULog after shutdown.
            start = wait_until(clock() + 22 + SETTLE)
            if outage:
                client("param", "set", "SIM_GPS_USED", "0")
            end = wait_until(start + OUTAGE)
            if outage:
                client("param", "set", "SIM_GPS_USED", "10")
            wait_until(end + RECOVERY)
            client("shutdown")
            if proc.wait(timeout=10) != 0:
                raise SimulationFailed("PX4 did not exit cleanly")
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
    logs = list((work / "log").glob("*/*.ulg"))
    if len(logs) != 1:
        raise SimulationFailed("expected a single PX4 ULog")
    return logs[0], {"autopilot": "PX4", "version": VERSION, "source": COMMIT,
                     "binary_sha256": sha256(binary), "parameters": settings,
                     "script_sha256": sha256(startup), "window_s": [start, end]}
