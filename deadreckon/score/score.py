"""The scorer. One function, run locally or behind HTTP.

A request names the runs and carries only the estimator's output. Truth is recomputed here from
the threat and seeds, and the replay hashes prove both sides mean the same measurements.
"""
from __future__ import annotations

from importlib import resources

import numpy as np
import yaml

from .. import threats
from ..env import simulate
from ..rng import SIM_VERSION
from ..truth import DT
from ..types import Flags
from . import metrics
from .metrics import CHI2_95_3DOF, cep, nees

SCHEMA = 1
UPPER = np.triu_indices(3)

# Threats with a false signal to detect. Names only: one takes effect once it is registered.
SPOOFS = ("slow_drift", "carry_off", "replay", "altitude_ladder", "jump")
CORRIDOR_M = 500.0
MIN_SATS = 4       # fewer than this is no fix
MIN_OUTAGE_S = 30  # shorter gaps are not a sustained outage


class ScoreError(ValueError):
    """The submission cannot be scored."""


def load_weights():
    return yaml.safe_load(resources.files("deadreckon.score").joinpath("weights.yaml").read_text())


def make_request(threat, seeds, estimator, runs):
    """`runs` is one (replay_sha256, p, P) or (replay_sha256, p, P, flags) per seed, sampled at
    t = 1, 2, 3... seconds. Leave flags out, or pass None, if they are unknown."""
    return {"schema": SCHEMA, "sim_version": SIM_VERSION, "threat": threat, "seeds": list(seeds),
            "estimator": estimator, "runs": [_run(i, run) for i, run in enumerate(runs)]}


def _run(i, run):
    if len(run) not in (3, 4):
        raise ScoreError(f"run {i}: expected (hash, p, P) or (hash, p, P, flags), got {len(run)} items")
    try:
        p, P = np.asarray(run[1], float), np.asarray(run[2], float)
    except (TypeError, ValueError):
        raise ScoreError(f"run {i}: p and P must be numeric arrays") from None
    if p.ndim != 2 or p.shape[1] != 3:
        raise ScoreError(f"run {i}: p must be (n, 3), got {p.shape}")
    if P.ndim != 3 or len(P) != len(p) or P.shape[1:] not in ((3, 3), (6, 6), (9, 9)):
        raise ScoreError(f"run {i}: P must be ({len(p)}, k, k) with k = 3, 6 or 9, got {P.shape}")
    P = P[:, :3, :3]
    if not np.allclose(P, P.transpose(0, 2, 1), rtol=1e-6, equal_nan=True):
        raise ScoreError(f"run {i}: covariance is not symmetric")
    out = {"replay_sha256": run[0], "p": p.tolist(), "P": P[:, UPPER[0], UPPER[1]].tolist()}
    if len(run) == 4 and run[3] is not None:
        try:
            flags = np.asarray(run[3])
        except ValueError:
            raise ScoreError(f"run {i}: flags must be a flat list of integers") from None
        if flags.shape != (len(p),) or flags.dtype.kind not in "iu":
            raise ScoreError(f"run {i}: flags must be {len(p)} integers, or left out if unknown")
        out["flags"] = flags.tolist()
    return out


def _samples(runs, key, shape):
    try:
        x = np.array([r[key] for r in runs], float)
    except (KeyError, TypeError, ValueError):
        x = None
    if x is None or x.shape != shape:
        raise ScoreError(f"{key}: expected {shape[1]} one-second samples per run, {shape[2]} numbers each")
    return x


def _alarm(seed, run, n):
    """Spoof alarm for each second, or None if this run has no flags."""
    flags = run.get("flags")
    if flags is None:
        return None
    if not isinstance(flags, list) or len(flags) != n or not all(
            isinstance(f, int) and not isinstance(f, bool) and f >= 0 for f in flags):
        raise ScoreError(f"seed {seed}: flags must be {n} non-negative integers, or left out if unknown")
    return np.array([bool(int(f) & int(Flags.SPOOF_DETECTED)) for f in flags])


def _covariance(upper):
    P = np.empty(upper.shape[:-1] + (3, 3))
    P[..., UPPER[0], UPPER[1]] = upper
    P[..., UPPER[1], UPPER[0]] = upper
    return P


def score(req: dict) -> dict:
    if not isinstance(req, dict):
        raise ScoreError("a request must be an object")
    if req.get("schema") != SCHEMA or req.get("sim_version") != SIM_VERSION:
        raise ScoreError(f"needs schema {SCHEMA} and sim version {SIM_VERSION}")
    if not all(isinstance(req.get(k), (list, tuple)) for k in ("seeds", "runs")):
        raise ScoreError("seeds and runs must be lists")
    seeds = tuple(str(s) for s in req["seeds"])
    if not seeds or len(req["runs"]) != len(seeds):
        raise ScoreError("one run per seed is required")
    if len(set(seeds)) != len(seeds):
        raise ScoreError("repeated seed: the same flight twice is not two flights")
    if not all(isinstance(r, dict) for r in req["runs"]):
        raise ScoreError("each run must be an object")
    th = threats.get(req["threat"])
    logs, truth = simulate(req["threat"], seeds)
    hashes = [log.sha256() for log in logs]
    for seed, ours, run in zip(seeds, hashes, req["runs"]):
        if run.get("replay_sha256") != ours:
            raise ScoreError(f"seed {seed}: replay hash mismatch, measurements differ from ours")

    n = int(th.duration)
    p = _samples(req["runs"], "p", (len(seeds), n, 3))
    upper = _samples(req["runs"], "P", (len(seeds), n, 6))
    alarms = [_alarm(seed, run, n) for seed, run in zip(seeds, req["runs"])]
    if not (np.isfinite(p).all() and np.isfinite(upper).all()):
        raise ScoreError("non-finite position or covariance")
    P = _covariance(upper)
    if (np.linalg.eigvalsh(P)[..., 0] <= 0).any():
        raise ScoreError("covariance is not positive definite")

    step = int(round(1 / DT))
    err = p - truth.p[step::step].transpose(1, 0, 2)
    miss = np.hypot(err[..., 0], err[..., 1])
    consistency = np.minimum(nees(err, P), 1e9)

    edges = th.phases(seeds).astype(int)
    t = np.arange(1, n + 1)
    phases, calibration = {}, {}
    for i, name in enumerate(th.phase_names):
        inside = (t > edges[:, i, None]) & (t <= edges[:, i + 1, None])
        at_end = miss[np.arange(len(seeds)), edges[:, i + 1] - 1]
        x = consistency[inside]
        phases[name] = {"cep50": cep(at_end, 50), "cep90": cep(at_end, 90), "anees": float(x.mean()),
                        "outside_95": float((x > CHI2_95_3DOF).mean())}
        calibration[name] = metrics.coverage(err, P, inside)
    w = load_weights()
    return {"estimator": req["estimator"], "threat": req["threat"], "runs": len(seeds),
            "score": combine(phases, w), "phases": phases,
            "sim_version": SIM_VERSION, "weights_version": w["version"],
            "seeds": list(seeds), "replay_sha256": hashes,
            # Reported beside the score, never part of it. A section is None if it does not apply.
            "diagnostics": {
                "drift_rate": _drift(seeds, logs, miss),
                "corridor": _corridor(seeds, miss, metrics.bound95(P), n),
                "spoof_detection": _detection(seeds, alarms, edges) if req["threat"] in SPOOFS else None,
                "false_alarms": metrics.false_alarms(alarms) if req["threat"] == "open_sky" else None,
                "calibration": calibration,
                "nis": {"available": False,
                        "reason": "NavSolution carries no innovations or innovation covariance"}}}


def _drift(seeds, logs, miss):
    rows = []
    for i, log in enumerate(logs):
        run = metrics.longest_run([len(epoch[0]) < MIN_SATS for epoch in log.gnss])
        if run is None or run[1] - run[0] + 1 < MIN_OUTAGE_S:
            continue
        a, b = run
        m, r2 = metrics.slope(np.arange(a, b + 1), miss[i, a:b + 1])
        rows.append({"seed": seeds[i], "start_s": a + 1, "end_s": b + 1, "slope_mps": m, "r2": r2})
    if not rows:
        return None
    slopes = [r["slope_mps"] for r in rows if r["slope_mps"] is not None]
    mean, ci = metrics.mean_ci(slopes)
    return {"flights": len(seeds), "flights_with_outage": len(rows), "flights_fitted": len(slopes),
            "mean_mps": mean, "mean_ci95_mps": ci, "per_flight": rows}


def _corridor(seeds, miss, bound, n):
    rows = []
    for seed, e, b in zip(seeds, miss, bound):
        true, reported = metrics.first_second(e > CORRIDOR_M), metrics.first_second(b > CORRIDOR_M)
        rows.append({"seed": seed, "true_error_s": true, "reported_bound_s": reported,
                     "earlier_s": min((x for x in (true, reported) if x is not None), default=None)})
    out = {"radius_m": CORRIDOR_M, "censored_at_s": n}
    for key in ("true_error", "reported_bound", "earlier"):
        times = [r[key + "_s"] for r in rows]
        out[key] = {"left": metrics.rate(sum(x is not None for x in times), len(times)),
                    "time": metrics.time_to_event(times, [n] * len(times))}
    return {**out, "per_flight": rows}


def _detection(seeds, alarms, edges):
    rows = []
    for seed, alarm, edge in zip(seeds, alarms, edges):
        start, stop = int(edge[1]), int(edge[-2])  # end of the first phase to start of the last
        # The phase boundary is the last clean sample. A rise there cannot be a detection.
        outcome, latency = ("unknown", None) if alarm is None else metrics.detect(alarm, start + 1, stop)
        if latency is not None:
            latency += 1  # seconds since the phase boundary
        rows.append({"seed": seed, "onset_s": start, "end_s": stop, "outcome": outcome,
                     "latency_s": latency,
                     "right_censored_at_s": stop - start if outcome == "missed" else None})
    count = {k: sum(r["outcome"] == k for r in rows)
             for k in ("detected", "missed", "alarmed_before_onset", "unknown")}
    known = len(rows) - count["unknown"]
    timed = [r for r in rows if r["outcome"] in ("detected", "missed")]
    return {"flights": len(rows), "flags_unknown": count["unknown"],
            **{k: metrics.rate(count[k], known) for k in ("detected", "missed", "alarmed_before_onset")},
            "latency": metrics.time_to_event([r["latency_s"] for r in timed],
                                             [r["end_s"] - r["onset_s"] for r in timed]),
            "per_flight": rows}


def combine(phases, w):
    """Weighted geometric mean of accuracy and honesty, averaged over phases, out of 100.

    It is a product so that neither can buy the other: an honest estimate with no idea where it is
    scores close to zero, and so does an accurate-looking one whose error bars are fiction.
    """
    acc, con = w["accuracy"], w["consistency"]
    total = 0.0
    for name, ph in phases.items():
        accuracy = 1 / (1 + ph["cep90"] / acc["half_score_m"])
        ratio = ph["anees"] / 3
        # At zero the consistency factor tends to zero. Keep this phase in the denominator.
        if ratio == 0:
            continue
        r = np.log(ratio)
        honesty = np.exp(-con["k_overconfident" if r > 0 else "k_underconfident"] * abs(r))
        total += w["phases"][name] * accuracy ** acc["weight"] * honesty ** con["weight"]
    return float(100 * total / sum(w["phases"][name] for name in phases))
