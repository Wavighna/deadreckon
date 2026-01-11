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
from .metrics import CHI2_95_3DOF, cep, nees

SCHEMA = 1
UPPER = np.triu_indices(3)


class ScoreError(ValueError):
    """The submission cannot be scored."""


def load_weights():
    return yaml.safe_load(resources.files("deadreckon.score").joinpath("weights.yaml").read_text())


def make_request(threat, seeds, estimator, runs):
    """`runs` is one (replay_sha256, p, P) per seed, sampled at t = 1, 2, 3... seconds."""
    return {"schema": SCHEMA, "sim_version": SIM_VERSION, "threat": threat, "seeds": list(seeds),
            "estimator": estimator,
            "runs": [{"replay_sha256": sha, "p": np.asarray(p).tolist(),
                      "P": np.asarray(P)[:, UPPER[0], UPPER[1]].tolist()} for sha, p, P in runs]}


def _covariance(upper):
    P = np.empty(upper.shape[:-1] + (3, 3))
    P[..., UPPER[0], UPPER[1]] = upper
    P[..., UPPER[1], UPPER[0]] = upper
    return P


def score(req: dict) -> dict:
    if req.get("schema") != SCHEMA or req.get("sim_version") != SIM_VERSION:
        raise ScoreError(f"needs schema {SCHEMA} and sim version {SIM_VERSION}")
    seeds = tuple(str(s) for s in req["seeds"])
    if not seeds or len(req["runs"]) != len(seeds):
        raise ScoreError("one run per seed is required")
    th = threats.get(req["threat"])
    logs, truth = simulate(req["threat"], seeds)
    hashes = [log.sha256() for log in logs]
    for seed, ours, run in zip(seeds, hashes, req["runs"]):
        if run["replay_sha256"] != ours:
            raise ScoreError(f"seed {seed}: replay hash mismatch, measurements differ from ours")

    n = int(th.duration)
    p = np.array([r["p"] for r in req["runs"]], float)
    upper = np.array([r["P"] for r in req["runs"]], float)
    if p.shape != (len(seeds), n, 3) or upper.shape != (len(seeds), n, 6):
        raise ScoreError(f"expected {n} one-second samples per run")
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
    phases = {}
    for i, name in enumerate(th.phase_names):
        inside = (t > edges[:, i, None]) & (t <= edges[:, i + 1, None])
        at_end = miss[np.arange(len(seeds)), edges[:, i + 1] - 1]
        x = consistency[inside]
        phases[name] = {"cep50": cep(at_end, 50), "cep90": cep(at_end, 90), "anees": float(x.mean()),
                        "outside_95": float((x > CHI2_95_3DOF).mean())}
    w = load_weights()
    return {"estimator": req["estimator"], "threat": req["threat"], "runs": len(seeds),
            "score": combine(phases, w), "phases": phases,
            "sim_version": SIM_VERSION, "weights_version": w["version"],
            "seeds": list(seeds), "replay_sha256": hashes}


def combine(phases, w):
    """Weighted geometric mean of accuracy and honesty, averaged over phases, out of 100.

    It is a product so that neither can buy the other: an honest estimate with no idea where it is
    scores close to zero, and so does an accurate-looking one whose error bars are fiction.
    """
    acc, con = w["accuracy"], w["consistency"]
    total = 0.0
    for name, ph in phases.items():
        accuracy = 1 / (1 + ph["cep90"] / acc["half_score_m"])
        r = np.log(ph["anees"] / 3)
        honesty = np.exp(-con["k_overconfident" if r > 0 else "k_underconfident"] * abs(r))
        total += w["phases"][name] * accuracy ** acc["weight"] * honesty ** con["weight"]
    return float(100 * total / sum(w["phases"][name] for name in phases))
