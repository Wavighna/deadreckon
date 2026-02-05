"""A failure as a small file: everything needed to fly it again, and what happened when it was flown.

`deadreckon reproduce case.json` flies it afresh and says whether the result matches.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import platform
import subprocess
from pathlib import Path

import numpy as np

import deadreckon

from ..env import simulate
from ..rng import SIM_VERSION
from . import autopilot, engine, seal
from .judge import HZ, Limits, judge

FORMAT = 1
# How far a second flight may differ and still count as the same finding. The fast simulator repeats to the last
# digits, so its tolerance only allows for CPUs. Autopilots are scheduled by the computer: see docs/hunting.md.
TOLERANCE = {"navigation-only": {"m": 0.01, "share": 1e-4, "s": 0.2}, "autopilot": {"m": 15.0, "share": 0.15, "s": 5.0}}
VERDICTS = ("unsafe", "misled")


def is_autopilot(name: str) -> bool:
    return name.startswith(("ardupilot-", "px4-"))


def source_sha256(estimator: str) -> str:
    """Of the file that defines an estimator, so that a result names the code it came from."""
    return hashlib.sha256(Path(inspect.getsourcefile(seal.load(estimator))).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def commit():
    """The deadreckon commit in use, if it is running from a checkout; `+changes` if files differ from it."""
    here = Path(deadreckon.__file__).parent
    git = lambda *a: subprocess.run(["git", "-C", str(here), *a], capture_output=True, text=True, timeout=10)
    try:
        r = git("rev-parse", "HEAD")
        if r.returncode or git("ls-files", "--error-unmatch", "__init__.py").returncode:
            return None
        return r.stdout.strip() + ("+changes" if git("status", "--porcelain", "--", ".").stdout.strip() else "")
    except (OSError, subprocess.TimeoutExpired):
        return None


def versions() -> dict:
    return {"deadreckon": deadreckon.__version__, "deadreckon_commit": commit(), "sim_version": SIM_VERSION,
            "python": platform.python_version(), "numpy": np.__version__, "platform": f"{platform.system()} {platform.machine()}"}


def sealed(estimator, attack, seed, limits):
    """One fast flight through the slow, separate-process path that ranked runs use. (outcome, replay hash)"""
    logs, _ = simulate(attack, (seed,))
    trail = next(iter(seal.run_all([(estimator, logs[0])], 1)))
    from .. import threats
    from ..env import Flights
    th = threats.get(attack)
    f = Flights((seed,), conditions=th.conditions)
    n = seal.SAMPLE_EVERY
    truth = f.truth.p[n::n]
    t = (np.arange(len(truth)) + 1) / HZ
    r = judge(t, trail.p[:, None], trail.P[:, None], np.asarray(trail.flags)[:, None], truth, th.phases((seed,)), limits)[0]
    return r, logs[0].sha256()


def make(target, attack, seed, settings, result, control, limits, kind, note="", describe=None) -> dict:
    """The file's contents, except for `replay_sha256`, which `reproduce` and `hunt` add for fast flights."""
    return {"format": FORMAT, "simulator": "autopilot" if is_autopilot(target) else "navigation-only",
            "target": target, "target_details": describe or {}, "attack": attack, "seed": str(seed), "settings": dict(settings),
            "limits": {"across": limits.across, "up": limits.up}, "failure": kind, "result": result, "control": control,
            "note": note, "versions": versions()}


def compare(case, fresh) -> list:
    """Differences between a case's recorded result and a fresh one that exceed the stated tolerance."""
    tol, was, out = TOLERANCE[case["simulator"]], case["result"], []
    for k in VERDICTS:
        if was[k] != fresh[k]:
            out.append(f"{k}: was {was[k]}, now {fresh[k]}")
    for k in ("worst_error_m", "worst_vertical_error_m"):
        room = tol["m"] + tol["share"] * abs(was[k])
        if abs(was[k] - fresh[k]) > room:
            out.append(f"{k}: was {was[k]:g}, now {fresh[k]:g} (allowed ±{room:.3g})")
    a, b = was["unsafe_after_s"], fresh["unsafe_after_s"]
    if a is not None and b is not None and abs(a - b) > tol["s"] + tol["share"] * a:
        out.append(f"unsafe_after_s: was {a:g}, now {b:g}")
    return out


def reproduce(path, build=None, say=print) -> int:
    """0 if it matches, 2 if it was flown and differs. `build` replaces the case's autopilot build."""
    case = json.loads(Path(path).read_text(encoding="utf-8"))
    if case.get("format") != FORMAT:
        raise ValueError(f"{path} is not a deadreckon case this version can read")
    limits, name = Limits(**case["limits"]), case["target"]
    say(f"{name}, {case['attack']}, seed {case['seed']}" + (f", {case['settings']}" if case["settings"] else ""))
    if case["simulator"] == "autopilot":
        t = autopilot.Target(f"{name}@{build}" if build else name)
        got, controls, _ = autopilot.fly(t, [(case["attack"], case["seed"], tuple(case["settings"].items()))], limits)
        fresh, control = got[0], next(iter(controls.values()))
        if fresh is None or control is None:
            raise ValueError("the simulator could not complete the flight")
        want = case["target_details"].get("binary_sha256")
        if want and want != t.describe()["binary_sha256"]:
            say("note: a different binary, as expected on another computer; the release is the same" if not build else "note: your own build")
    else:
        if case["versions"]["sim_version"] != SIM_VERSION:
            raise ValueError(f"made with simulator {case['versions']['sim_version']}; this is {SIM_VERSION}")
        fresh, digest = sealed(name, case["attack"], case["seed"], limits)
        control, _ = sealed(name, engine.control_of(case["attack"]), case["seed"], limits)
        if case.get("replay_sha256") not in (None, digest):
            say(f"DIFFERENT: the measurements are not the recorded ones ({digest})")
            return 2
        if case["target_details"].get("source_sha256") not in (None, source_sha256(name)):
            say("note: the estimator's source has changed since this case was made")
    for k in ("unsafe", "misled", "unsafe_after_s", "worst_error_m", "worst_vertical_error_m", "claimed_95_m"):
        say(f"  {k:24}{str(case['result'][k]):>12}{str(fresh[k]):>12}")
    say(f"  clean control: worst error {control['worst_error_m']:g} m across, {control['worst_vertical_error_m']:g} m up or down")
    if control["unsafe"]:
        say("DIFFERENT: the clean control was unsafe too, so this shows nothing about the attack")
        return 2
    differences = compare(case, fresh)
    say("DIFFERENT: " + "; ".join(differences) if differences else "MATCHES within the stated tolerance.")
    return 2 if differences else 0
