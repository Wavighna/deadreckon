"""Did navigation fail? The same answer, from the same arithmetic, for one flight or ten thousand.

Everything is at 5 Hz, sample k at (k + 1) / 5 s. "For a second" means six samples in a row.

    unsafe   the true horizontal error stayed above the limit for a second
    misled   the same, while the filter claimed a 95% radius below the limit: wrong and sure of itself
"""
from __future__ import annotations

import numpy as np

from ..types import Flags
from .seal import SAMPLE_EVERY
from .search import HOLD, HZ

RUN = int(HOLD * HZ) + 1
OUTCOMES = ("none", "detected", "missed", "alarmed_before_onset")


def truth_at(truth_p):
    """Truth (T+1, n, 3) at the 5 Hz samples."""
    return truth_p[SAMPLE_EVERY::SAMPLE_EVERY]


def lasting(bad):
    """Index where the first full second of True begins in each column; -1 if there is none."""
    count = np.cumsum(bad, 0, dtype=int)
    held = count[RUN - 1:].copy()
    held[1:] -= count[:-RUN]
    held = held == RUN
    return np.where(held.any(0), np.argmax(held, 0), -1)


def judge(p, P, flags, truth, edges, limit, lies):
    """Verdicts for n flights as a dict of arrays of length n.

    p (T,n,3), P (T,n,3,3), flags (T,n) and truth (T,n,3) are at 5 Hz; edges (n,4) are the phase edges, s;
    `lies` (n,) says whether the GPS signal was false during the fault, which is when detection is scored.
    """
    T, n = p.shape[:2]
    t = ((np.arange(T) + 1) / HZ)[:, None]
    start, stop = edges[:, 1], edges[:, 2]
    err = p - truth
    miss = np.hypot(err[..., 0], err[..., 1])
    before, during, after = t <= start, (t > start) & (t <= stop), t > stop
    a, b, c = P[..., 0, 0], P[..., 0, 1], P[..., 1, 1]
    radius = np.sqrt(5.991464547 * ((a + c) / 2 + np.hypot((a - c) / 2, b)))
    unsafe, misled = lasting(miss > limit), lasting((miss > limit) & (radius < limit))
    with np.errstate(all="ignore"):
        s = slice(HZ - 1, None, HZ)
        x = np.linalg.solve(P[s], err[s][..., None])[..., 0]
        nees = np.minimum((err[s] * x).sum(-1), 1e9).mean(0) / 3

    # A second counts as alarmed if the flag is up at its end.
    second = (np.arange(T // HZ) + 1)[:, None]
    alarm = (flags[s] & int(Flags.SPOOF_DETECTED)) != 0
    early = (alarm & (second <= start)).any(0)
    raised = alarm & ~np.vstack([np.zeros((1, n), dtype=bool), alarm[:-1]])
    hit = raised & (second > start) & (second <= stop)
    lies = np.asarray(lies, bool)
    at_start = alarm[np.maximum(0, start.astype(int) - 1), np.arange(n)] & (start > 0)
    outcome = np.where(~lies, 0, np.where(hit.any(0), 1, np.where(at_start, 3, 2)))
    latency = np.where(outcome == 1, np.argmax(hit, 0) + 1 - start, np.nan)

    worst = lambda mask: np.where(mask, miss, 0).max(0)
    first = lambda mask: np.where(mask.any(0), t[mask.argmax(0), 0], np.nan)
    return {"unsafe": unsafe >= 0, "unsafe_at_s": np.where(unsafe >= 0, t[unsafe, 0], np.nan),
            "bound_out_s": first(radius > 500), "error_out_s": first(miss > 500),
            "misled": misled >= 0, "worst_before_m": worst(before), "worst_during_m": worst(during),
            "worst_after_m": worst(after), "worst_m": miss.max(0), "end_m": miss[-1], "nees": nees,
            "detection": outcome, "latency_s": latency,
            "false_alarm": np.where(lies, early, alarm.any(0))}
