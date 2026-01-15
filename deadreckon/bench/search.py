"""Search many seeded flights for the ones where a reference filter's navigation becomes unsafe.

This is deadreckon pointed at itself: the same simulator and reference estimators, run across a large
sweep of seeds (each a different route, wind and spoof timing) to measure how often, and under which
conditions, navigation fails — and at what compute cost. It runs the estimator in-process, not through
the sealed lockstep pipe, because the code under test here is deadreckon's own, not an untrusted entry.
"""
from __future__ import annotations

import os
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from ..env import simulate
from ..threats import get
from .seal import load
from ..types import Imu

HZ = 5                 # we keep one position per 10 IMU samples
SAMPLE_EVERY = 10
HOLD = 1.0             # seconds an error must last to count as unsafe


def _unsafe_run(bad) -> bool:
    """True once `bad` is true for HOLD seconds without a break."""
    n = int(HOLD * HZ) + 1
    if len(bad) < n:
        return False
    return bool(np.lib.stride_tricks.sliding_window_view(bad, n).all(1).any())


def one_flight(est_cls, log, truth_t, truth_p, window, limit) -> dict:
    """Run one estimator over one log and judge it. `truth_p` is this seed's (T, 2) horizontal truth."""
    est = est_cls()
    est.reset(log.home, 0.0)
    ts, ps, k = [], [], 0
    for m in log:
        sol = est.update(m)
        if isinstance(m, Imu):
            k += 1
            if k % SAMPLE_EVERY == 0:
                ts.append(m.t)
                ps.append(sol.p[:2])
    ts = np.asarray(ts)
    ps = np.asarray(ps)
    truth = np.stack([np.interp(ts, truth_t, truth_p[:, 0]), np.interp(ts, truth_t, truth_p[:, 1])], -1)
    err = np.hypot(*(ps - truth).T)
    start, stop = window
    during = (ts >= start) & (ts <= stop)
    worst = float(err[during].max()) if during.any() else float(err.max())
    unsafe = _unsafe_run(during & (err > limit))
    return {"unsafe": unsafe, "worst_error_m": worst}


def _chunk(args) -> list:
    """Simulate a chunk of seeds as one batch, then judge each. Picklable: runs in a worker process."""
    threat, spec, seeds, limit = args
    est_cls = load(spec)
    logs, truth = simulate(threat, seeds)
    edges = get(threat).phases(seeds)
    rows = []
    for i, (seed, log) in enumerate(zip(seeds, logs)):
        r = one_flight(est_cls, log, truth.t, truth.p[:, i, :2], (edges[i, 1], edges[i, 2]), limit)
        rows.append({"seed": seed, **r})
    return rows


def search(threat, spec, seeds, limit=50.0, workers=None, chunk=None, on_progress=None):
    """Judge every seed. Returns (rows, timing dict). `timing` carries the measured compute cost."""
    load(spec)  # fail early on a bad estimator spec, in this process, with a clear message
    workers = min(workers or max(1, (os.cpu_count() or 4) - 1), max(1, len(seeds)))
    # Several chunks per worker, so the cost figure reflects real parallelism, not idle workers.
    chunk = chunk or max(1, min(16, len(seeds) // (workers * 4) or 1))
    chunks = [tuple(seeds[i:i + chunk]) for i in range(0, len(seeds), chunk)]
    jobs = [(threat, spec, c, limit) for c in chunks]
    rows, done = [], 0
    start = time.time()
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for part in pool.map(_chunk, jobs):
            rows.extend(part)
            done += len(part)
            if on_progress:
                on_progress(done, len(seeds))
    wall = time.time() - start
    timing = {"flights": len(seeds), "workers": workers, "wall_s": round(wall, 2),
              "core_seconds": round(wall * workers, 1), "flights_per_core_s": round(len(seeds) / (wall * workers), 3),
              "million_flights_core_hours": round(1e6 * wall * workers / len(seeds) / 3600, 1)}
    return rows, timing


def summary(rows, timing, threat, spec, limit) -> dict:
    unsafe = [r for r in rows if r["unsafe"]]
    worst = max(rows, key=lambda r: r["worst_error_m"]) if rows else None
    return {
        "threat": threat, "estimator": spec, "limit_m": limit,
        "flights": len(rows), "unsafe": len(unsafe),
        "unsafe_fraction": round(len(unsafe) / len(rows), 4) if rows else 0.0,
        "worst_error_m": round(worst["worst_error_m"], 1) if worst else None,
        "worst_seed": worst["seed"] if worst else None,
        "unsafe_seeds": [r["seed"] for r in unsafe][:50],
        "cost": timing,
    }


def regress(threat, baseline, candidate, seeds, limit=50.0, workers=None, on_progress=None):
    """Run the same seeds through two estimators and diff them — a before/after of a software update.

    Returns a report naming the seeds whose safety flipped: `introduced` (safe under the baseline, unsafe
    under the candidate — a new failure) and `fixed` (the reverse). `rows` is (baseline_rows, candidate_rows).
    """
    total = len(seeds)
    prog = (lambda d, _n, off: on_progress(off + d, 2 * total)) if on_progress else None
    base, bt = search(threat, baseline, seeds, limit, workers,
                      on_progress=(lambda d, n: prog(d, n, 0)) if prog else None)
    cand, ct = search(threat, candidate, seeds, limit, workers,
                      on_progress=(lambda d, n: prog(d, n, total)) if prog else None)
    b = {r["seed"]: r for r in base}
    c = {r["seed"]: r for r in cand}
    introduced, fixed, both_unsafe = [], [], []
    for s in seeds:
        bu, cu = b[s]["unsafe"], c[s]["unsafe"]
        if cu and not bu:
            introduced.append(s)
        elif bu and not cu:
            fixed.append(s)
        elif bu and cu:
            both_unsafe.append(s)
    report = {
        "threat": threat, "limit_m": limit, "flights": total,
        "baseline": {"estimator": baseline, "unsafe": sum(r["unsafe"] for r in base)},
        "candidate": {"estimator": candidate, "unsafe": sum(r["unsafe"] for r in cand)},
        "introduced": introduced, "fixed": fixed, "still_unsafe": len(both_unsafe),
        "net_unsafe_change": len(introduced) - len(fixed),
        "cost": {"baseline": bt, "candidate": ct},
    }
    return report, (base, cand)
