"""Recordings of real autopilots for `deadreckon gate`: complete flights in the autopilot's own simulator.

An autopilot never flies the same way twice, so every scenario and route is flown several times. A flight in the
recording is the majority verdict of its repeats, and says how many agreed. `compare` only calls a change a new
failure when every repeat on both sides agrees; anything less is listed as uncertain.
"""
from __future__ import annotations

import hashlib
import json
import platform
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from .. import __version__
from ..ardupilot import sitl
from . import autopilot
from .judge import HZ, Limits

SUITE = ("open_sky", "loss", "drift:accel=0.1,speed=3", "jump:size=300", "replay:delay=20", "altitude:speed=0.5",
         "baro_offset:size=40", "compass_offset:size=0.5")
LIES = {"jump", "drift", "altitude", "replay"}


def test_hash(target, case, seed) -> str:
    """Names the test: attack, route and vehicle, but not the build or its settings, which may be what changed."""
    x = [target.vehicle, case, str(seed), sitl.seeded_mission(target.vehicle, seed), list(sitl.HOME)]
    return hashlib.sha256(json.dumps(x, sort_keys=True, default=str).encode()).hexdigest()


def _shown(f):
    """A second-by-second replay."""
    s = slice(HZ - 1, None, HZ)
    return {"t": f.t[s].round(1).tolist(), "p": f.truth[s].round(1).tolist(), "q": f.belief[s].round(1).tolist(),
            "scale": f.claim[s].round(1).tolist(), "on": float(f.spoof[0]), "off": float(f.spoof[1])}


def record(name, label, cases, seeds, limit=50.0, repeats=3, workers=2, params=None, say=print):
    """(recording, {flight key: replay})"""
    from .gate import FORMAT, key
    target, limits, began = autopilot.Target(name, params), Limits(limit), time.time()
    for case in cases:
        target.check(case)
    jobs = [(case, seed, i) for case in cases for seed in seeds for i in range(repeats)]

    def one(job):
        for _ in range(2):  # a simulator that fails to start says nothing about the autopilot
            try:
                return target.flight(job[0], job[1])
            except sitl.SimulationFailed as e:
                why = str(e)
        return why

    with ThreadPoolExecutor(workers) as ex:
        flown = dict(zip(jobs, ex.map(one, jobs)))
    rows, replays, lost = [], {}, 0
    for case in cases:
        mine = []
        for seed in seeds:
            got = [flown[case, seed, i] for i in range(repeats)]
            lost += sum(isinstance(f, str) for f in got)
            got = [f for f in got if not isinstance(f, str)]
            row = {"case": case, "seed": seed, "replay_sha256": test_hash(target, case, seed), "repeats": len(got)}
            if len(got) <= repeats // 2:
                mine.append({**row, "status": "not flown", "unsafe": False, "misled": False, "repeats_unsafe": 0})
                continue
            s = target.check(case)[0]
            results = [autopilot.outcome(f, f, s, limits) for f in got]
            bad = sum(r["unsafe"] for r in results)
            # The middle flight of those on the majority side stands for them all.
            side = sorted((i for i, r in enumerate(results) if r["unsafe"] == (2 * bad > len(got))), key=lambda i: results[i]["worst_error_m"])
            pick = side[len(side) // 2]
            r, f = results[pick], got[pick]
            on = f.spoof[0]
            after = (f.t > f.spoof[1]) & ~f.lost
            lied, noticed = bool(LIES & set(case.replace(":", "+").split("+"))), r["noticed_after_s"]
            row.update(status="flown", unsafe=2 * bad > len(got), misled=r["misled"], repeats_unsafe=bad,
                       unsafe_at_s=None if r["unsafe_after_s"] is None else round(on + r["unsafe_after_s"], 1),
                       worst_m=r["worst_error_m"], worst_vertical_m=r["worst_vertical_error_m"],
                       worst_after_m=round(float(f.miss[after].max()), 2) if after.any() else None, end_m=round(float(f.miss[-1]), 2),
                       worst_m_of_each=[x["worst_error_m"] for x in results], came_down_at_s=r["came_down_at"],
                       detection=("detected" if noticed is not None else "missed") if lied else None, latency_s=noticed if lied else None,
                       noticed_after_s=noticed, position_lost_after_s=r["position_lost_after_s"], false_alarm=case == "open_sky" and noticed is not None)
            mine.append(row)
            if row["unsafe"]:
                replays[key(row)] = _shown(f)
        rows += mine
        say(f"  {case}: {sum(r['unsafe'] for r in mine)} of {len(mine)} unsafe" + ("" if all(r["repeats_unsafe"] in (0, r["repeats"]) for r in mine) else " (repeats disagree on some)"))
    d = target.describe()
    return {"format": FORMAT, "kind": "autopilot", "label": label, "estimator": d["target"], "source_sha256": d["binary_sha256"],
            "params": d["params"], "deadreckon": __version__, "sim_version": f"{target.autopilot}'s own", "python": platform.python_version(),
            "numpy": np.__version__, "platform": f"{platform.system()} {platform.machine()}", "limit_m": limit, "limit_vertical_m": limits.up,
            "cases": list(cases), "seeds": list(seeds), "repeats": repeats, "autopilot_flights": len(jobs), "could_not_fly": lost,
            "speedup": target.speedup, "wall_s": round(time.time() - began, 2), "flights": rows}, replays
