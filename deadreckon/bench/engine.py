"""Flies many (attack, seed) cases through an estimator in the fast, navigation-only simulator, and judges them.

Reference estimators use their batched versions. Anything else runs one measurement at a time, in this
process, so only point it at code you trust: strangers' code belongs in `deadreckon.rounds`.
"""
from __future__ import annotations

import os
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from .. import threats
from ..env import Flights
from ..nav import REFERENCE
from ..types import Imu
from . import batch
from .judge import HZ, Limits, judge
from .seal import SAMPLE_EVERY, load

FLIGHTS, RUNS = 32, 128  # at once: flights simulated, and runs through a batched estimator. Bounds memory.
CONTROL = "open_sky"
ONE_THREAD = {"OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "VECLIB_MAXIMUM_THREADS": "1", "MKL_NUM_THREADS": "1"}


def control_of(attack: str) -> str:
    """The same flight in the same conditions at the same times, with nothing wrong. If the conditions are
    themselves what is being tested, the control is a flight in normal ones."""
    if attack in threats.THREATS:
        return CONTROL
    parts = threats.spec.parse(attack)
    return threats.spec.write({"flight": parts["flight"]}) if "flight" in parts and len(parts) > 1 else CONTROL


def _scalar(cls, log):
    est, k, last, rows = cls(), 0, None, []
    est.reset(log.home, 0.0)
    keep = lambda: rows.append((np.array(last.p, float), np.array(last.P, float)[:3, :3], int(last.flags)))
    for m in log:
        if isinstance(m, Imu):
            if k and k % SAMPLE_EVERY == 0:
                keep()
            k += 1
        last = est.update(m)
    keep()
    return tuple(np.array(c) for c in zip(*rows))


def fly(estimators, cases, limits=Limits(), trails=False):
    """Judges every case with every estimator. Returns {estimator: [outcome per case]}, in order.

    With `trails`, returns ({...}, {estimator: [(t, p, P, flags, truth) per case]})."""
    out = {name: [None] * len(cases) for name in estimators}
    kept = {name: [None] * len(cases) for name in estimators}
    how = lambda a: tuple(threats.get(a).conditions[k] for k in ("gust", "speed", "imu"))
    flights = defaultdict(list)  # one simulated flight can serve many attacks
    for j, (attack, seed) in enumerate(cases):
        flights[str(seed), how(attack)].append(j)
    keys = list(flights)
    for a in range(0, len(keys), FLIGHTS):
        some = keys[a:a + FLIGHTS]
        f = Flights([s for s, _ in some], conditions=[dict(zip(("gust", "speed", "imu"), c)) for _, c in some])
        runs = [(i, j) for i, key in enumerate(some) for j in flights[key]]
        truth = f.truth.p[SAMPLE_EVERY::SAMPLE_EVERY]
        t = (np.arange(len(truth)) + 1) / HZ
        for b in range(0, len(runs), RUNS):
            part = runs[b:b + RUNS]
            th = [threats.get(cases[j][0]) for _, j in part]
            imu = np.concatenate([f.imu(x, i) for x, (i, _) in zip(th, part)], 1)
            each = [f.gnss(x, i) for x, (i, _) in zip(th, part)]
            heard = {k: np.concatenate([h[k] for h in each], 1) for k in each[0]}
            edges = np.concatenate([x.phases((f.seeds[i],)) for x, (i, _) in zip(th, part)])
            who = [i for i, _ in part]
            for name in estimators:
                if name in REFERENCE:
                    tr = batch.fly(name, [f.truth.home[i] for i in who], f.align[who], imu, heard)
                    p, P, flags = tr.p, tr.P, tr.flags
                else:
                    each_run = [_scalar(load(name), f.log(i, imu, heard, c)) for c, i in enumerate(who)]
                    p, P, flags = (np.stack(x, 1) for x in zip(*each_run))
                if not (np.isfinite(p).all() and np.isfinite(P).all()):
                    raise ValueError(f"{name} gave a position or covariance that is not finite")
                for c, r in enumerate(judge(t, p, P, flags, truth[:, who], edges, limits)):
                    out[name][part[c][1]] = r
                    if trails:
                        kept[name][part[c][1]] = (t, p[:, c], P[:, c], flags[:, c], truth[:, who[c]])
    return (out, kept) if trails else out


def _job(args):
    began = time.process_time()
    return fly(*args), time.process_time() - began


def pool(workers=None):
    """Worker processes that each use one core. NumPy's own threads would fight over them."""
    os.environ.update({k: v for k, v in ONE_THREAD.items() if k not in os.environ})
    return ProcessPoolExecutor(workers or max(1, (os.cpu_count() or 2) - 1))


def fly_many(estimators, cases, limits=Limits(), workers=None, progress=None, chunk=None):
    """`fly`, spread over processes. Returns (outcomes, {"runs", "workers", "wall_s", "cpu_s"})."""
    for name in estimators:
        load(name)  # a bad name fails here, with a clear message
    for attack in {a for a, _ in cases}:
        threats.get(attack)
    workers = workers or max(1, (os.cpu_count() or 2) - 1)
    # A batch costs seconds however small it is, so few large ones beat many small ones.
    chunk = chunk or max(32, min(RUNS, -(-len(cases) // workers)))
    if workers == 1 or len(cases) <= chunk:
        start = time.time()
        got, used = _job((tuple(estimators), cases, limits))
        return got, {"runs": len(cases) * len(estimators), "workers": 1, "wall_s": round(time.time() - start, 2), "cpu_s": round(used, 2)}
    order = sorted(range(len(cases)), key=lambda j: (str(cases[j][1]), j))  # keeps a seed's cases together
    parts = [order[i:i + chunk] for i in range(0, len(order), chunk)]
    out, done, cpu, start = {n: [None] * len(cases) for n in estimators}, 0, 0.0, time.time()
    with pool(min(workers, len(parts))) as ex:
        for part, (got, used) in zip(parts, ex.map(_job, [(tuple(estimators), [cases[j] for j in p], limits) for p in parts])):
            cpu += used
            for name in estimators:
                for j, r in zip(part, got[name]):
                    out[name][j] = r
            done += len(part)
            if progress:
                progress(done, len(cases))
    return out, {"runs": len(cases) * len(estimators), "workers": min(workers, len(parts)),
                 "wall_s": round(time.time() - start, 2), "cpu_s": round(cpu, 2)}
