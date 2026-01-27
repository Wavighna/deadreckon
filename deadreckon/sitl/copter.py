"""ArduCopter SITL, using its built-in simulated loss of a GPS fix."""
from __future__ import annotations

import shutil
from importlib import resources
from pathlib import Path

from ..ardupilot import install, sitl
from . import HOME, PLAN

PARAMS = """SCR_ENABLE 1
SCR_HEAP_SIZE 200000
AUTO_OPTIONS 3
SIM_GPS1_ENABLE 1
GPS2_TYPE 0
LOG_FILE_BUFSIZE 4096
LOG_FILE_RATEMAX 10
LOG_DISARMED 1
"""


def fly(work: Path, outage: bool, speed: float):
    binary = install.binary("copter")
    (work / "scripts").mkdir(parents=True)
    cfg = sitl._lua(dict(PLAN, outage=int(outage)))
    script = resources.files("deadreckon.sitl").joinpath("hover.lua").read_text(encoding="utf-8")
    (work / "scripts" / "hover.lua").write_text(cfg + script, encoding="utf-8")
    (work / "relay.parm").write_text(PARAMS, encoding="utf-8")
    (work / "yours.parm").touch()
    shutil.copyfile(sitl.DATA / "copter.parm", work / "vehicle.parm")
    log = sitl.fly(binary, work, "copter", HOME, speed, 180)
    return log, {"autopilot": "ArduCopter", "version": install.VERSION, "source": install.COMMIT,
                 "binary_sha256": install.sha256(binary), "parameters": PARAMS.splitlines(),
                 "script_sha256": install.sha256(work / "scripts" / "hover.lua"),
                 "airframe_sha256": install.sha256(work / "vehicle.parm")}
