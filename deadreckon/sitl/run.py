"""Paired, fixed SITL hover trial. Keep both raw logs local and publish de-identified traces."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import math
import platform
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from .. import __version__
from ..ardupilot.install import InstallFailed
from ..ardupilot.sitl import SimulationFailed
from . import HOME, PLAN, copter, px4
from .logs import analyze

SCHEMA = "hover-v1"
TOLERANCE = dict(observed_loss_s=1.5, failsafe_s=3.0, unavailable_s=4.0,
                 max_horizontal_m=5.0, max_vertical_m=5.0, lowest_height_m=6.0, breach_s=3.0)


def compare(original, current):
    if (original["schema"], original["mission"]) != (current["schema"], current["mission"]):
        raise ValueError("incompatible SITL plan")
    comparisons = []
    if len(original["flights"]) != len(current["flights"]):
        raise ValueError("different flight counts")
    for old, new in zip(original["flights"], current["flights"]):
        identity = lambda r: (r["build"]["autopilot"], r["build"]["source"], r["case"], r["trial"])
        if identity(old) != identity(new):
            raise ValueError("different autopilot, scenario, version or trial number")
        different = []
        for key, slack in TOLERANCE.items():
            a, b = old[key], new[key]
            match = a is b if a is None or b is None else abs(a - b) <= slack
            if not match:
                different.append(key)
        comparisons.append({"flight": identity(new), "different": different})
    return comparisons


def experiment(stack, px4_build, trials, speed, out):
    if stack not in ("px4", "copter", "both") or not 1 <= trials <= 50 or not math.isfinite(speed) or not 1 <= speed <= 20:
        raise ValueError("use a supported stack, 1 to 50 trials and a speed between 1 and 20")
    stacks = ("copter", "px4") if stack == "both" else (stack,)
    if "px4" in stacks:
        if not px4_build or not (Path(px4_build) / "bin/px4").is_file():
            raise ValueError("build PX4 first and pass --px4-build /path/to/build/px4_sitl_default")
        try:
            import pyulog  # noqa: F401
        except ImportError:
            raise ValueError("install deadreckon with the sitl extra to read PX4 logs") from None
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError("choose an empty output directory, existing results will be preserved")
    spec = {"schema": SCHEMA, "type": "software-in-the-loop", "package": __version__,
            "mission": dict(PLAN, home=list(HOME[:3])), "stack": stack, "trials": trials,
            "speedup": speed, "start_utc": datetime.now(timezone.utc).isoformat(),
            "platform": f"{platform.system()} {platform.machine()}", "tolerance": TOLERANCE, "flights": [],
            "invalid": []}
    start = time.monotonic()
    for trial in range(1, trials + 1):
        for name in stacks:
            for loss in (False, True):
                label = f"{name}-{trial}-{'loss' if loss else 'control'}"
                print(f"Flying {label} ...", flush=True)
                with tempfile.TemporaryDirectory(prefix="dr-sitl-") as tmp:
                    work = Path(tmp) / "flight"
                    if name == "copter":
                        log, meta = copter.fly(work, loss, speed)
                    else:
                        log, meta = px4.fly(px4_build, work, loss, speed)
                    path = out / (label + log.suffix)
                    shutil.copyfile(log, path)
                    try:
                        row = analyze(path, meta, loss)
                    except SimulationFailed as exc:
                        spec["invalid"].append(dict(log=path.name, build=meta, reason=str(exc)))
                        spec["wall_s"] = round(time.monotonic() - start, 3)
                        (out / "partial.json").write_text(json.dumps(spec, allow_nan=False), encoding="utf-8")
                        raise
                    row.update(trial=trial, log=path.name)
                    spec["flights"].append(row)
                    print(f"  observed outage {row['observed_loss_s']}s, unavailable {row['unavailable_s']}s, "
                          f"failsafe {row['failsafe_s']} (s from start, None if unobserved)", flush=True)
                    (out / "partial.json").write_text(json.dumps(spec, allow_nan=False), encoding="utf-8")
    spec["wall_s"] = round(time.monotonic() - start, 3)
    (out / "partial.json").unlink()
    return spec


def arguments(parser):
    parser.add_argument("--stack", choices=["both", "copter", "px4"], default="both")
    parser.add_argument("--px4-build", type=Path, help="PX4 v1.17.0 build/px4_sitl_default")
    parser.add_argument("--trials", type=int, default=1)
    parser.add_argument("--speedup", type=float, default=3)
    parser.add_argument("--repeat", type=Path, help="compare a fresh campaign to hover.json")
    parser.add_argument("--out", type=Path, default=Path("runs/hover"))


def main(args):
    from .report import render

    if args.repeat:
        old = json.loads(args.repeat.read_text(encoding="utf-8"))
        if old.get("schema") != SCHEMA or old.get("stack") not in ("both", "px4", "copter"):
            raise ValueError("expected a hover-v1 report")
        if not isinstance(old["trials"], int) or not 1 <= old["trials"] <= 50:
            raise ValueError("invalid or oversized replay")
        args.stack, args.trials = old["stack"], old["trials"]
        args.speedup = float(old["speedup"])
    data = experiment(args.stack, args.px4_build, args.trials, args.speedup, args.out)
    if args.repeat:
        data["comparison"] = compare(old, data)
    (args.out / "hover.json").write_text(json.dumps(data, allow_nan=False, indent=1), encoding="utf-8")
    (args.out / "hover.html").write_text(render(data), encoding="utf-8")
    print(f"Report saved in {args.out}. Keep raw .ulg and .BIN files private.")
    if args.repeat:
        differences = [c for c in data["comparison"] if c["different"]]
        if differences:
            print(json.dumps(differences, indent=2))
            return 2
        print("Every flight matched within the published tolerances.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    arguments(parser)
    try:
        raise SystemExit(main(parser.parse_args()))
    except (ValueError, KeyError, OSError, RuntimeError, InstallFailed, SimulationFailed, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
