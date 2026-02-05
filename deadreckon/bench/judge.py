"""What counts as a failure. One definition, for every search, campaign and release comparison."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..score.metrics import bound95
from ..types import Flags

HZ, HOLD = 5, 1.0  # samples per second, seconds a condition must last


@dataclass(frozen=True)
class Limits:
    """Errors beyond these are unsafe, m."""
    across: float = 50.0
    up: float = 20.0


def first_lasting(bad):
    """For each column, the first row where `bad` begins and stays true for HOLD seconds; -1 if it never does."""
    n = int(HOLD * HZ) + 1
    if len(bad) < n:
        return np.full(bad.shape[1], -1)
    run = np.lib.stride_tricks.sliding_window_view(bad, n, axis=0).all(-1)
    return np.where(run.any(0), run.argmax(0), -1)


def judge(t, p, P, flags, truth, edges, limits=Limits()):
    """One dict per run. t (T,), p and truth (T,n,3), P (T,n,3,3), flags (T,n); edges (n,4) from the threat.

    unsafe          error stayed beyond a limit for a second during the attack
    misled          ... while the estimator's own 95% bound said it was within that limit
    unsafe_after_s  how long after the attack began
    noticed_after_s first time after the attack began that the estimator stopped trusting GPS
    stuck           still beyond a limit over the last ten seconds, after genuine GPS came back
    false_alarm     declared spoofing before there was any
    """
    err = p - truth
    across, up = np.hypot(err[..., 0], err[..., 1]), np.abs(err[..., 2])
    start, stop = edges[:, 1], edges[:, 2]
    during = (t[:, None] >= start) & (t[:, None] <= stop)
    bad_across, bad_up = across > limits.across, up > limits.up
    unsafe = first_lasting(during & (bad_across | bad_up))
    claims_ok = (bad_across & (bound95(P) < limits.across)) | (bad_up & (1.96 * np.sqrt(P[..., 2, 2]) < limits.up))
    misled = first_lasting(during & claims_ok)
    doubts = (flags & int(Flags.COASTING | Flags.SPOOF_DETECTED)) != 0
    alarm = (flags & int(Flags.SPOOF_DETECTED)) != 0
    noticed = during & doubts
    severity = np.where(during, np.maximum(across / limits.across, up / limits.up), -1)
    worst = severity.argmax(0)
    tail = t > t[-1] - 10
    out = []
    for i in range(p.shape[1]):
        out.append({
            "unsafe": bool(unsafe[i] >= 0), "misled": bool(misled[i] >= 0),
            "unsafe_after_s": round(float(t[unsafe[i]] - start[i]), 1) if unsafe[i] >= 0 else None,
            "noticed_after_s": round(float(t[noticed[:, i].argmax()] - start[i]), 1) if noticed[:, i].any() else None,
            "stuck": bool((bad_across | bad_up)[tail, i].all()),
            "false_alarm": bool(alarm[t < start[i], i].any()),
            "severity": round(float(severity[worst[i], i]), 4),
            "worst_error_m": round(float(np.where(during[:, i], across[:, i], 0).max()), 2),
            "worst_vertical_error_m": round(float(np.where(during[:, i], up[:, i], 0).max()), 2),
            "claimed_95_m": round(float(bound95(P[worst[i], i])), 2),
        })
    return out
