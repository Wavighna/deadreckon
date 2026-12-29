"""Flies (attack, seed) cases on a real autopilot's simulator and judges them exactly as the fast ones are.

A target is written `ardupilot-plane`, `px4-copter` or, for a certain release, `px4-1.16.2-copter`. Your own
build is `px4-copter@/path/to/PX4-Autopilot` or `ardupilot-plane@/path/to/arduplane`.

The seed decides the route, and PX4's GPS noise. Everything else is the autopilot's own simulation, which is
not perfectly repeatable: its threads are scheduled by the computer. So one flight is one sample, and results
near a boundary need repeats.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from .. import threats
from ..ardupilot import run, sitl
from ..ardupilot.analysis import findings
from ..ardupilot.install import sha256
from ..threats import spec
from .judge import Limits, judge

START, LENGTH, AFTER = 90.0, 150.0, 40.0  # s, shorter than the single tests, so that more flights fit in an hour
HERE = {"jump", "drift", "altitude", "replay", "loss", "gyro_bias", "accel_bias", "baro_offset", "compass_offset", "flight"}


def scenario(attack: str):
    """(Scenario, wind) for an attack's text. What these simulators cannot do is refused."""
    if attack == "open_sky":
        attack = "flight"
    if attack in threats.THREATS:
        raise ValueError(f"{attack} is drawn from the seed in the fast simulator; describe the attack instead, such as 'drift'")
    p = spec.parse(attack)
    how = p.pop("flight", {k: v[0] for k, v in spec.FAMILIES["flight"].items()})
    if set(p) - HERE or how["gust"] != 1 or how["speed"] or how["imu"] != 1:
        raise ValueError(f"the autopilot simulators cannot do {', '.join(sorted(set(p) - HERE)) or 'gust, speed or imu settings'}")
    if p.get("loss", {}).get("every"):
        raise ValueError("the autopilot simulators only support losing GPS for the whole attack")
    if "altitude" in p and {"jump", "drift"} & set(p):
        raise ValueError("the autopilot simulators move GPS along one line: altitude cannot be combined with jump or drift")
    if {"jump", "drift"} <= set(p) and p["jump"]["heading"] != p["drift"]["heading"]:
        raise ValueError("on an autopilot, a jump and a drift must share one heading")
    d = {"start": how["start"] or START, "duration": how["length"] or LENGTH, "after": AFTER}
    for k in ("jump", "drift"):
        if k in p:
            a = np.radians(p[k]["heading"])
            d["dir"] = (round(float(np.cos(a)), 9), round(float(np.sin(a)), 9), 0.0)
    if "jump" in p:
        d["jump"] = p["jump"]["size"]
    move = p.get("drift") or p.get("altitude")
    if move:
        d.update(accel=move["accel"], speed=abs(move["speed"]), cap=move["cap"])
    if "altitude" in p:
        d["dir"] = (0.0, 0.0, float(np.sign(move["speed"]) or 1))
    if "replay" in p:
        d["delay"] = p["replay"]["delay"]
    d["loss"] = "loss" in p
    axis = lambda k: round(p[k]["axis"]) != 0
    if any(k in p and axis(k) for k in ("gyro_bias", "accel_bias")):
        raise ValueError("on an autopilot, gyro and accelerometer faults act on axis 0")
    size = {"gyro_bias": spec.DEG / 3600, "accel_bias": 9.80665e-3, "baro_offset": 1.0, "compass_offset": 1.0}
    d["faults"] = tuple((k, round(p[k]["size"] * c, 9)) for k, c in size.items() if k in p and p[k]["size"])
    return sitl.Scenario(**d), how["wind"]


def case_id(attack, seed, settings=()) -> str:
    return hashlib.sha256(json.dumps([attack, str(seed), dict(settings)], sort_keys=True).encode()).hexdigest()[:12]


class Target:
    """One autopilot build to test."""

    def __init__(self, name: str, params=None, speedup=20.0):
        m = re.fullmatch(r"(ardupilot|px4)(?:-(\d[\w.]*))?-(plane|copter)(?:@(.+))?", name)
        if not m:
            raise ValueError(f"unknown autopilot {name!r}; try ardupilot-plane, px4-copter or px4-1.16.2-copter")
        self.name, self.params, self.speedup = name, dict(params or {}), speedup
        self.autopilot, release, self.vehicle, own = m.groups()
        self.sitl, install = run.STACKS[self.autopilot]
        if release and self.autopilot == "ardupilot" and release != install.VERSION:
            raise ValueError(f"only ArduPilot {install.VERSION} is pinned; for another, pass your build after an @")
        self.version = "(own build)" if own else release or install.VERSION
        if own and self.autopilot == "ardupilot":
            self.binary = Path(own)
        else:
            self.binary = run.fetch(self.autopilot, self.vehicle, release, own)
        if not self.binary.exists():
            raise ValueError(f"no simulator at {self.binary}")

    def describe(self):
        return {"target": self.name.split("@")[0], "version": self.version, "binary_sha256": sha256(self.binary),
                "params": self.params, "speedup": self.speedup}

    def check(self, attack):
        """Raises ValueError if this simulator cannot fly the attack."""
        s, wind = scenario(attack)
        try:
            sitl.fault_params(s, self.sitl.FAULTS)
        except sitl.SimulationFailed as e:
            raise ValueError(str(e)) from None
        if wind and self.autopilot == "px4":
            raise ValueError("PX4's built-in simulator has no wind")
        return s, wind

    def flight(self, attack, seed, settings=(), keep=None):
        """One flight, as an analysis.Flight. `keep` is a directory for its raw log."""
        s, wind = self.check(attack)
        mission = sitl.seeded_mission(self.vehicle, seed)
        test = {"autopilot": self.autopilot, "vehicle": self.vehicle, "mission": mission, "home": sitl.HOME, "wind": wind,
                "params": {**self.params, **dict(settings)}, "speedup": self.speedup,
                "seed": int(seed) if str(seed).isdigit() else 1}
        work = Path(tempfile.mkdtemp(prefix="deadreckon-"))
        try:
            fingerprint, log, f = run._fly(self.binary, work / "w", test, s)
            f.fingerprint = fingerprint
            if keep:
                Path(keep).mkdir(parents=True, exist_ok=True)
                shutil.copy2(log, Path(keep) / f"flight{log.suffix}")
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return f


def outcome(f, control, s, limits=Limits()):
    """The same verdict fields as the fast simulator's runs, plus what only an autopilot has."""
    n = len(f.t)
    P = np.zeros((n, 1, 3, 3))
    P[:, 0, [0, 1, 2], [0, 1, 2]] = f.var
    lost = np.zeros(n, bool) if f.lost is None else f.lost
    belief = f.belief.copy()
    belief[lost, :2] = f.truth[lost, :2]  # it can't be wrong about a position it says it doesn't have
    # Off means the attack's planned end, even if the aircraft came down before it.
    on, off = f.spoof
    edges = np.array([[0.0, on, off, f.t[-1]]])
    r = judge(f.t, belief[:, None], P, np.zeros((n, 1), int), f.truth[:, None], edges, limits)[0]
    more = findings(f, control, limits.across, limits.up, s)
    r.pop("false_alarm")
    r["position_lost_after_s"] = None if more["position_lost_at"] is None else round(more["position_lost_at"] - on, 1)
    r["noticed_after_s"] = round(more["noticed_at"] - on, 1) if more["noticed_during_spoof"] else None
    r.update(came_down_at=more["came_down_at"], believed_fraction=more["believed_fraction"],
             off_route_m=round(more["furthest_off_route_m"], 1), fingerprint=f.fingerprint)
    return r


def fly(target: Target, cases, limits=Limits(), workers=2, progress=None, keep=None, log=None):
    """Judges every (attack, seed) or (attack, seed, settings) case. Each seed and set of conditions also gets
    a clean control. Returns (outcomes, controls by key, timing). A flight that could not be flown is None.
    `log` (hunt.Log) remembers every result, so that an interrupted hunt needn't fly it again."""
    from .engine import control_of
    cases = [tuple(c) + ((),) * (3 - len(c)) for c in cases]
    for a in {c[0] for c in cases}:
        target.check(a)
    began, flown = time.time(), [0]
    stalls = getattr(target.sitl, "stalls", [])
    stalled = len(stalls)
    clean = list(dict.fromkeys((control_of(a), str(s), tuple(x)) for a, s, x in cases))
    out, verdicts = {}, {}
    if log:
        out, verdicts = log.batch(cases, clean)
    left = [i for i in range(len(cases)) if i not in out]
    # A remembered control must be flown again if a flight that is still to come has to be compared with it.
    needed = {(control_of(a), str(s), tuple(x)) for a, s, x in (cases[i] for i in left)}
    todo = [k for k in clean if k in needed or k not in verdicts]

    def one(case):
        try:
            f = target.flight(*case, keep=keep and Path(keep) / case_id(*case))
        except sitl.SimulationFailed as e:
            if log and isinstance(e, sitl.SimulationKilled):
                raise  # saved as "no result", it would spoil the hunt that continues from this log
            print(f"  no result for {case[0]} seed {case[1]}: {e}", flush=True)
            f = None
        flown[0] += 1
        if progress:
            progress(flown[0], len(todo) + len(left))
        return f

    failed, controls = 0, {}
    with ThreadPoolExecutor(workers) as ex:
        for k, c in zip(todo, ex.map(one, todo)):
            controls[k], failed = c, failed + (c is None)
            if k not in verdicts:
                verdicts[k] = None if c is None else outcome(c, c, sitl.Scenario(), limits)
                if log:
                    log.add("control", clean.index(k), verdicts[k])
        for i, f in zip(left, ex.map(one, [cases[i] for i in left])):
            (a, s, x), failed = cases[i], failed + (f is None)
            c = controls[control_of(a), str(s), tuple(x)]
            out[i] = None if f is None or c is None else outcome(f, c, target.check(a)[0], limits)
            if log:
                log.add("case", i, out[i])
    return [out[i] for i in range(len(cases))], verdicts, {
        "runs": flown[0], "failed_to_fly": failed,
        "simulator_stalls_discarded": len(stalls) - stalled, "workers": workers, "wall_s": round(time.time() - began, 1)}
