"""Runs an estimator in its own process, one measurement at a time.

    bench (has truth) -> driver process (has the measurement log) -> estimator process (has neither)

The estimator process receives a measurement only after answering the previous one, so it cannot
look ahead, and it is never told the seed or the threat. This stops mistakes and casual cheating.
Hostile code also needs a container and secret seeds: see CONSTRAINTS.md section 3.
"""
from __future__ import annotations

import importlib
import importlib.util
import multiprocessing as mp
import os
import pickle
import struct
import sys
import threading
import traceback
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass

import numpy as np

from ..types import Imu

SAMPLE_EVERY = 10  # keep one solution per 10 IMU samples: 5 Hz
SCORE_EVERY = 5    # of those, one per second is scored
RUN_TIMEOUT = 600.0  # wall-clock s for one flight


class EstimatorFailed(RuntimeError):
    pass


@dataclass(frozen=True)
class Trail:
    """What the estimator said, at 5 Hz starting at t = 0.2 s."""
    t: np.ndarray
    p: np.ndarray
    q: np.ndarray
    P: np.ndarray  # (n,3,3) position covariance
    flags: np.ndarray

    def scored(self):
        s = slice(SCORE_EVERY - 1, None, SCORE_EVERY)
        return self.p[s], self.P[s]


def load(spec: str):
    """A reference name, `package.module:Class` or `path/to/file.py:Class`."""
    from ..nav import REFERENCE
    if spec in REFERENCE:
        return REFERENCE[spec]
    module, _, name = spec.rpartition(":")
    if not module:
        raise ValueError(f"unknown estimator {spec!r}; use one of {sorted(REFERENCE)}, "
                         "package.module:Class or file.py:Class")
    if module.endswith(".py"):
        s = importlib.util.spec_from_file_location("submitted_estimator", module)
        mod = importlib.util.module_from_spec(s)
        s.loader.exec_module(mod)
    else:
        sys.path.insert(0, os.getcwd())
        mod = importlib.import_module(module)
    return getattr(mod, name)


# IMU samples and answers are the hot path, so they travel as raw doubles rather than pickles.
_IMU = struct.Struct("<8d")
_ANSWER = struct.Struct("<17d")


def _estimator_process(conn, spec):
    try:
        est = load(spec)()
        home, t0 = conn.recv()
        est.reset(home, t0)
        while True:
            raw = conn.recv_bytes()
            if len(raw) == _IMU.size:
                x = np.frombuffer(raw)
                m = Imu(float(x[0]), float(x[1]), x[2:5], x[5:8])
            else:
                m = pickle.loads(raw)
            if m is None:
                return
            s = est.update(m)
            p, q, P = np.asarray(s.p, float), np.asarray(s.q, float), np.asarray(s.P, float)
            if p.shape != (3,) or q.shape != (4,) or P.shape not in ((3, 3), (6, 6), (9, 9)):
                raise ValueError(f"expected p (3,), q (4,), P 3x3, 6x6 or 9x9; "
                                 f"got {p.shape}, {q.shape}, {P.shape}")
            conn.send_bytes(_ANSWER.pack(*p, *q, *P[:3, :3].ravel(), int(s.flags)))
    except EOFError:
        pass
    except Exception:
        conn.send_bytes(b"!" + traceback.format_exc().encode())


def _check(answer, t):
    x = np.array(_ANSWER.unpack(answer))
    p, q, P = x[:3], x[3:7], x[7:16].reshape(3, 3)
    if not np.isfinite(x).all():
        raise EstimatorFailed(f"t={t:.2f}: non-finite solution")
    if not np.allclose(P, P.T, rtol=1e-6) or np.linalg.eigvalsh(P)[0] <= 0:
        raise EstimatorFailed(f"t={t:.2f}: position covariance is not positive definite")
    return p, q, 0.5 * (P + P.T), int(x[16])


def drive(spec, log) -> Trail:
    sys.argv = ["deadreckon"]  # child processes inherit argv, and ours names the seed
    ctx = mp.get_context("spawn")
    ours, theirs = ctx.Pipe()
    proc = ctx.Process(target=_estimator_process, args=(theirs, spec), daemon=True)
    proc.start()
    theirs.close()
    watchdog = threading.Timer(RUN_TIMEOUT, proc.kill)
    watchdog.daemon = True
    watchdog.start()
    rows, last, k = [], None, 0

    def keep():
        rows.append((k * dt, *_check(last, k * dt)))

    try:
        ours.send((log.home, 0.0))
        dt = 0.0
        for m in log:
            # A sample is taken once every measurement up to its time has been used.
            if isinstance(m, Imu):
                if k and k % SAMPLE_EVERY == 0:
                    keep()
                k, dt = k + 1, m.dt
                ours.send_bytes(_IMU.pack(m.t, m.dt, *m.dtheta, *m.dv))
            else:
                ours.send(m)
            last = ours.recv_bytes()
            if last[:1] == b"!" and len(last) != _ANSWER.size:
                raise EstimatorFailed("estimator raised:\n" + last[1:].decode())
        keep()
        ours.send(None)
    except (EOFError, BrokenPipeError, ConnectionResetError):
        raise EstimatorFailed(f"estimator process died or ran past {RUN_TIMEOUT:.0f} s") from None
    finally:
        watchdog.cancel()
        ours.close()
        proc.join(2)
        if proc.is_alive():
            proc.kill()
    return Trail(*(np.array(c) for c in zip(*rows)))


def _job(args):
    return drive(*args)


def run_all(jobs, workers=None):
    """`jobs` is a list of (estimator spec, MeasurementLog). Results keep the order."""
    workers = min(len(jobs), workers or max(1, (os.cpu_count() or 2) - 1))
    with ProcessPoolExecutor(workers, mp_context=mp.get_context("spawn")) as pool:
        yield from pool.map(_job, jobs)
