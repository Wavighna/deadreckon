"""`deadreckon ardupilot` and `deadreckon px4`: attacked flight, control flight, verdict, report."""
from __future__ import annotations

import json
import math
import os
import shutil
import tempfile
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

from .. import __version__
from ..px4 import analysis as px4_analysis
from ..px4 import install as px4_install
from ..px4 import sitl as px4_sitl
from . import edge, install, report, sitl
from .analysis import Flight, Stuttered, findings

# Each autopilot supplies: sitl (prepare, fly, VEHICLES, FAULTS, split_params) and install (binary, VERSION).
STACKS = {"ardupilot": (sitl, install), "px4": (px4_sitl, px4_install)}


def stack(test):
    return STACKS[test.get("autopilot", "ardupilot")]


def fetch(autopilot, vehicle, release=None, source=None) -> Path:
    """The simulator to fly: a pinned release, or for PX4 also your own source tree."""
    get = STACKS[autopilot][1]
    if autopilot == "px4":
        return get.binary(vehicle, source=source, version=release or get.VERSION)
    return get.binary(vehicle)


def load(test, log):
    """The flight in a log, as truth, belief and claimed accuracy."""
    return (px4_analysis.Flight if test.get("autopilot") == "px4" else Flight)(log, test["home"])


def supported(autopilot):
    """The scenarios this autopilot's simulator can produce."""
    faults = STACKS[autopilot][0].FAULTS
    return sorted(k for k, v in sitl.SCENARIOS.items() if all(name in faults for name, _ in v.faults))


def add_arguments(p, autopilot="ardupilot"):
    p.set_defaults(autopilot=autopilot)
    p.add_argument("--scenario", default="slow_drift", choices=supported(autopilot))
    p.add_argument("--vehicle", default="plane", choices=sorted(sitl.VEHICLES))
    p.add_argument("--params", metavar="FILE", help="your aircraft's parameter file; navigation settings are applied")
    p.add_argument("--mission", metavar="FILE", help="your mission, as a QGC WPL 110 waypoint file")
    p.add_argument("--limit", type=float, default=50, metavar="M", help="horizontal error that counts as unsafe (default 50)")
    p.add_argument("--limit-vertical", type=float, default=20, metavar="M", help="vertical error that counts as unsafe (default 20)")
    p.add_argument("--find-edge", action="store_true",
                   help="search for the smallest spoof of this scenario that turns navigation unsafe")
    p.add_argument("--repeat", metavar="REPORT", help="fly the test inside a report again and compare")
    if autopilot == "px4":
        p.add_argument("--source", metavar="DIR", help="build and test your own PX4-Autopilot source tree")
        p.add_argument("--release", default=px4_install.VERSION, choices=list(px4_install.COMMITS),
                       help=f"which pinned PX4 release to test (default {px4_install.VERSION})")
    else:
        p.add_argument("--binary", metavar="PATH", help="use your own ArduPilot SITL binary")
    p.add_argument("--out", default="deadreckon-report", metavar="DIR", help="where to write (default deadreckon-report)")
    p.add_argument("--speedup", type=float, default=os.environ.get("DEADRECKON_SPEEDUP", "20"),
                   help="simulation speed (default 20, or DEADRECKON_SPEEDUP)")
    p.add_argument("--no-open", action="store_true", help="do not open the report in a browser")
    p.add_argument("--gif", action="store_true", help="also record a GIF (needs Chrome and Pillow)")


def _fly(binary, work, test, scenario):
    """One flight. Repeats it more slowly if the computer could not keep up."""
    speed, ap = test["speedup"], stack(test)[0]
    while True:
        shutil.rmtree(work, ignore_errors=True)
        fingerprint = ap.prepare(work, test["vehicle"], scenario, test["mission"], test["params"],
                                 test.get("seed", 1), test.get("wind", 0.0))
        log = ap.fly(binary, work, test["vehicle"], test["home"], speed, timeout=600 + 1200 / speed)
        try:
            return fingerprint, log, load(test, log)
        except Stuttered as why:
            if speed <= 1:
                raise sitl.SimulationFailed(f"this computer is too busy to fly the test fairly: {why}") from None
            speed = max(1, speed / 2)
            print(f"Discarding a flight ({why}); flying it again at {speed:g}x.", flush=True)


def execute(test, binary, out: Path):
    """Flies a test and its control. Returns (spoofed flight, control flight, findings)."""
    scenario = sitl.Scenario.load(test["scenario"])
    quiet = scenario.quiet()
    work = Path(tempfile.mkdtemp(prefix="deadreckon-"))
    try:
        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(_fly, binary, work / "spoofed", test, scenario)
            b = pool.submit(_fly, binary, work / "control", test, quiet)
            (fingerprint, log, spoofed), (_, _, control) = a.result(), b.result()
        out.mkdir(parents=True, exist_ok=True)
        shutil.copy2(log, out / f"flight{log.suffix}")
        shutil.copy2(b.result()[1], out / f"control{log.suffix}")
    except sitl.SimulationFailed:
        print(f"Files from the failed flight are in {work}")
        raise
    shutil.rmtree(work, ignore_errors=True)
    test["fingerprint"] = fingerprint
    return spoofed, control, findings(spoofed, control, test["limit"], test["limit_vertical"], scenario)


def find_edge(test, binary, out: Path) -> dict:
    """Bisect the scenario's strength to the smallest spoof that becomes unsafe, and write its report."""
    base = sitl.SCENARIOS[test["scenario_name"]]
    field = edge.KNOB[test["scenario_name"]][0]
    work = Path(tempfile.mkdtemp(prefix="deadreckon-edge-"))
    step = [0]

    def fly_spoofed(scenario):
        value = getattr(scenario, field)
        print(f"  trying {field} = {value:g} {edge.KNOB[test['scenario_name']][1]}...", flush=True)
        step[0] += 1
        fingerprint, _, flight = _fly(binary, work / f"s{step[0]}", test, scenario)
        return fingerprint, flight

    def fly_control():
        return _fly(binary, work / "control", test, base.quiet())[2]

    try:
        result = edge.find(test, fly_spoofed, fly_control)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    out.mkdir(parents=True, exist_ok=True)
    summary = {k: v for k, v in result.items() if k not in ("flight", "control", "result", "scenario", "result_at_full")}
    if result["found"]:
        summary["scenario"] = asdict(result["scenario"])
        test_edge = {**test, "scenario": asdict(result["scenario"]), "fingerprint": result["fingerprint"]}
        report.write(out / "report.html", result["flight"], result["control"], result["result"], test_edge)
        (out / "report.json").write_text(json.dumps({"test": test_edge, "result": result["result"]}, indent=1), encoding="utf-8")
    (out / "edge.json").write_text(json.dumps(summary, indent=1, default=float), encoding="utf-8")
    return result


def compare(old, new):
    """Rows of (what, before, now, close enough). Timing jitter in the simulator allows small differences."""
    rows = []
    for key, label, slack in (("unsafe_at", "unsafe at", 3.0), ("noticed_at", "first doubt at", 5.0),
                              ("worst_error_m", "worst error", None), ("worst_vertical_error_m", "worst vertical error", None)):
        a, b = old[key], new[key]
        if a is None or b is None:
            same = a is b
        else:
            same = math.isclose(a, b, abs_tol=slack if slack else max(3.0, 0.03 * a))
        unit = "s" if slack else "m"
        show = lambda x: "never" if x is None else f"{x:.1f} {unit}"
        rows.append((label, show(a), show(b), same))
    return rows


def main(a) -> int:
    before = None
    ap, get = STACKS[a.autopilot]
    own, release = getattr(a, "binary", None) or getattr(a, "source", None), getattr(a, "release", get.VERSION)
    if a.repeat and a.find_edge:
        print("--find-edge and --repeat cannot be used together")
        return 1
    if a.repeat:
        saved = report.embedded_test(Path(a.repeat).read_text(encoding="utf-8"))
        test, before = saved["test"], saved["result"]
        # Speed changes wall time only. Timing quality is checked on each replay.
        test["speedup"] = a.speedup
        theirs = test.get("autopilot", "ardupilot")
        if theirs != a.autopilot:
            print(f"This report is about {theirs}; repeat it with: deadreckon {theirs} --repeat {a.repeat}")
            return 1
        if a.autopilot == "px4" and report.version(test) in get.COMMITS:
            release = report.version(test)
        elif report.version(test) != get.VERSION and not own:
            print(f"This report used version {report.version(test)}; this deadreckon installs {get.VERSION}.")
            return 1
    else:
        params, ignored = {}, {}
        if a.params:
            found = sitl.read_params(Path(a.params).read_text(encoding="utf-8"))
            params, ignored = ap.split_params(found)
            if not found:
                print(f"No parameters found in {a.params}")
                return 1
            print(f"Applying {len(params)} navigation parameters; leaving out {len(ignored)} about your hardware and tuning"
                  + (": " + ", ".join(sorted(ignored)) if ignored else "") + ".")
        mission = Path(a.mission).read_text(encoding="utf-8") if a.mission else sitl.default_mission(a.vehicle)
        test = {"vehicle": a.vehicle, "autopilot": a.autopilot, "version": "(own build)" if own else release,
                "scenario_name": a.scenario, "scenario": asdict(sitl.SCENARIOS[a.scenario]), "params": params,
                "mission": mission, "home": sitl.mission_home(mission) if a.mission else sitl.HOME,
                "limit": a.limit, "limit_vertical": a.limit_vertical, "speedup": a.speedup,
                "custom_params": bool(a.params), "custom_mission": bool(a.mission)}
    if not all(math.isfinite(test[k]) and test[k] > 0 for k in ("speedup", "limit", "limit_vertical")):
        raise ValueError("speedup and error limits must be finite and positive")
    binary = Path(a.binary) if getattr(a, "binary", None) else fetch(a.autopilot, test["vehicle"], release, getattr(a, "source", None))
    if not binary.exists():
        print(f"No simulator at {binary}")
        return 1
    test.update(deadreckon=__version__, binary_sha256=install.sha256(binary))
    out = Path(a.out)

    if a.find_edge:
        if a.scenario not in edge.KNOB:
            print(f"--find-edge does not support the {a.scenario} scenario")
            return 1
        print(f"Searching for the smallest {a.scenario} that makes {report.name(test)} unsafe...", flush=True)
        result = find_edge(test, binary, out)
        print("\n" + edge.describe(result))
        if result["found"]:
            print(f"Flew {result['flights']} times. Report: {out / 'report.html'}")
            if not a.no_open:
                webbrowser.open((out / "report.html").resolve().as_uri())
        return 0

    print(f"Flying {report.name(test)} twice, with and without {test['scenario_name']}...", flush=True)
    spoofed, control, result = execute(test, binary, out)
    page = out / "report.html"
    report.write(page, spoofed, control, result, test)
    (out / "report.json").write_text(json.dumps({"test": test, "result": result}, indent=1), encoding="utf-8")

    head, text = report.verdict(report.title(test), result)
    print(f"\n{head}.\n{text}\n\nReport: {page}")
    print(f"Raw logs in {out} can include the computer's name. Share the report instead.")
    code = 0
    if before:
        rows = compare(before, result)
        print("\nCompared with the original report:")
        for label, old, new, same in rows:
            print(f"  {label:22}{old:>10} -> {new:>10}  {'same' if same else 'DIFFERENT'}")
        good = all(r[3] for r in rows)
        print("Reproduced." if good else "Not reproduced.")
        code = 0 if good else 2
    if a.gif:
        from ..viz import record
        record(report.replay(spoofed, control, result, report.title(test)), out / "replay.gif")
        print(f"GIF: {out / 'replay.gif'}")
    if not a.no_open:
        webbrowser.open(page.resolve().as_uri())
    return code
