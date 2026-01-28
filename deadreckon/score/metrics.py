"""Pure functions on arrays. Definitions, denominators and caveats are in docs/metrics.md.

Sample i is the solution at t = i + 1 seconds. `None` means unknown or undetermined, never zero.
"""
from __future__ import annotations

import numpy as np

CHI2_95_3DOF = 7.8147
Z95 = 1.959964
T95 = (12.7062, 4.3027, 3.1824, 2.7764, 2.5706, 2.4469, 2.3646, 2.3060, 2.2622)  # 1-9 dof
LEVELS = (0.5, 0.9, 0.95, 0.99)


def cep(miss, percent):
    """Radius containing `percent` of the horizontal misses."""
    return float(np.percentile(miss, percent))


def nees(err, P):
    """Normalised estimation error squared over 3D position. Averages 3 for an honest filter."""
    x = np.linalg.solve(P, err[..., None])[..., 0]
    return np.einsum("...i,...i->...", err, x)


def chi2_2dof(level):
    return -2 * np.log1p(-level)


def _finite(x):
    return float(x) if np.isfinite(x) else None


# --- 95% confidence. A flight is the independent unit; seconds within one flight are not.

def rate(count, flights):
    """A proportion of flights with its Wilson interval.

    `count` may be fractional: a sum over flights of values in [0, 1] varies no more than a
    binomial, so the interval is then conservative.
    """
    if not flights:
        return {"count": None, "flights": 0, "rate": None, "ci95": None}
    p, z2 = count / flights, Z95 ** 2
    mid = (p + z2 / (2 * flights)) / (1 + z2 / flights)
    half = Z95 * np.sqrt(p * (1 - p) / flights + z2 / (4 * flights ** 2)) / (1 + z2 / flights)
    return {"count": count, "flights": flights, "rate": float(p),
            "ci95": [float(max(0.0, mid - half)), float(min(1.0, mid + half))]}


def mean_ci(x):
    """Mean and Student-t interval. One value has no interval."""
    x = np.asarray(x, float)
    if not len(x):
        return None, None
    mean, dof = x.mean(), len(x) - 1
    if not dof:
        return _finite(mean), None
    z = Z95
    q = T95[dof - 1] if dof <= len(T95) else (
        z + (z ** 3 + z) / (4 * dof) + (5 * z ** 5 + 16 * z ** 3 + 3 * z) / (96 * dof ** 2))
    half = q * x.std(ddof=1) / np.sqrt(len(x))
    return _finite(mean), ([float(mean - half), float(mean + half)] if np.isfinite(half) else None)


def time_to_event(times, censored_at):
    """Kaplan-Meier median. `times[i]` is None if flight i was watched until `censored_at[i]`
    without the event. The median, and either end of its log-log interval, is None where the data
    do not determine it."""
    seen = np.array([x is not None for x in times], bool)
    t = np.array([c if x is None else x for x, c in zip(times, censored_at)], float)
    surv, var, median, lo, hi = 1.0, 0.0, None, None, None
    for u in np.unique(t[seen]):
        at_risk, d = int((t >= u).sum()), int(((t == u) & seen).sum())
        surv *= 1 - d / at_risk
        if median is None and surv <= 0.5 + 1e-12:
            median = float(u)
        if d == at_risk:
            break  # the curve is at zero, where the interval is undefined
        var += d / (at_risk * (at_risk - d))
        k = Z95 * np.sqrt(var) / abs(np.log(surv))
        if lo is None and surv ** np.exp(k) <= 0.5:
            lo = float(u)
        if hi is None and surv ** np.exp(-k) <= 0.5:
            hi = float(u)
    return {"flights": len(t), "events": int(seen.sum()), "right_censored": int((~seen).sum()),
            "median_s": median, "median_ci95_s": [lo, hi]}


# --- drift

def longest_run(mask):
    """(first, last) index of the longest unbroken run of True, or None."""
    edge = np.flatnonzero(np.diff(np.r_[0, np.asarray(mask, int), 0]))
    if not len(edge):
        return None
    a, b = edge[::2], edge[1::2]
    i = np.argmax(b - a)
    return int(a[i]), int(b[i]) - 1


def slope(t, y):
    """Least-squares slope of y against t, and R^2 (None if y is constant)."""
    t, y = np.asarray(t, float), np.asarray(y, float)
    dt, dy = t - t.mean(), y - y.mean()
    sxx, sxy, syy = dt @ dt, dt @ dy, dy @ dy
    return _finite(sxy / sxx), (_finite(sxy ** 2 / (sxx * syy)) if syy > 0 else None)


# --- hazard

def bound95(P):
    """Major radius of the reported horizontal 95% ellipse, m."""
    return np.sqrt(chi2_2dof(0.95) * np.linalg.eigvalsh(P[..., :2, :2])[..., 1])


def first_second(bad):
    """Time of the first True sample, or None."""
    k = np.flatnonzero(bad)
    return int(k[0]) + 1 if len(k) else None


# --- alarms

def _raised(alarm):
    return alarm & ~np.r_[False, alarm[:-1]]


def detect(alarm, start, stop):
    """(outcome, latency in s or None) for a spoof active from second `start` to `stop` inclusive.

    Only an alarm raised inside the window counts. One already sounding at the onset was a false
    alarm, and earns no credit for the spoof that happened to follow it.
    """
    hit = np.flatnonzero(_raised(alarm)[start - 1:stop])
    if len(hit):
        return "detected", int(hit[0])
    return ("alarmed_before_onset" if alarm[start - 1] else "missed"), None


def false_alarms(alarms):
    """`alarms` has one boolean array per flight, None where flags were not supplied."""
    known = [a for a in alarms if a is not None]
    out = {"flights": len(alarms), "flags_unknown": len(alarms) - len(known),
           "flights_with_alarm": rate(sum(bool(a.any()) for a in known), len(known)),
           "alarms_raised": None, "exposure_hours": None, "per_hour": None, "per_hour_ci95": None,
           "time_in_alarm": None}
    if not known:
        return out
    k = int(sum(_raised(a).sum() for a in known))
    # A sounding alarm can't be raised again, so only quiet time is exposure.
    hours = float(sum(1 + (~a[:-1]).sum() for a in known)) / 3600
    # Byar's approximation to the exact Poisson interval.
    lo = k * max(0.0, 1 - 1 / (9 * k) - Z95 / (3 * k ** 0.5)) ** 3 if k else 0.0
    hi = (k + 1) * (1 - 1 / (9 * (k + 1)) + Z95 / (3 * (k + 1) ** 0.5)) ** 3
    return {**out, "alarms_raised": k, "exposure_hours": hours, "per_hour": k / hours,
            "per_hour_ci95": [lo / hours, hi / hours],
            "time_in_alarm": float(np.mean([a.mean() for a in known]))}


# --- calibration

def coverage(err, P, inside):
    """How often truth falls in the reported horizontal ellipse at each nominal level.

    Averaged within each flight first, over the samples marked `inside` (flights, seconds).
    """
    d2 = nees(err[..., :2], P[..., :2, :2])
    used = inside.any(1)
    levels = []
    for level in LEVELS:
        hit = (d2 <= chi2_2dof(level)) & inside
        per_flight = hit[used].sum(1) / inside[used].sum(1)
        r = rate(float(per_flight.sum()), int(used.sum()))
        levels.append({"nominal": level, "observed": r["rate"], "ci95": r["ci95"]})
    return {"flights": int(used.sum()), "samples": int(inside.sum()), "levels": levels}
