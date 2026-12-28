"""Checks and reports a campaign: replays a sample the slow, sealed way, and sums up with honest intervals."""
from __future__ import annotations

import hashlib
import json
import multiprocessing as mp
import os
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from .. import threats
from ..rng import Stream
from . import campaign, mix, verdict
from .campaign import FAULTS, FILTERS, FLAGS, NUMBERS, code_hash, finished, lies

# --- replaying a sample the slow way

TOLERANCE_M = 0.5  # how far the sealed replay's worst error may be from the campaign's


def _replay(args):
    """One run from scratch: simulated alone, navigated by the reference filter in its own sealed process."""
    name, row, r, limit = args
    from ..env import simulate
    from .seal import drive
    s, i = divmod(r, campaign.SEEDS)
    case, seed = row["scenarios"][s], f"{name}/{row['block']}/{i}"
    th = threats.get(case)
    (log,), truth = simulate(case, (seed,))
    trail = drive(row["filter"], log)
    v = verdict.judge(trail.p[:, None], trail.P[:, None], trail.flags[:, None], verdict.truth_at(truth.p), th.phases((seed,)),
                      limit, [lies(th)])
    worst = lambda x: max(x[k] for k in ("worst_before_m", "worst_during_m", "worst_after_m"))
    was, now = worst({k: row[k][r] for k in NUMBERS}), float(worst({k: v[k][0] for k in NUMBERS}))
    sha, picked = log.sha256(), row["audit"] and row["audit"]["run"] == r
    return {"filter": row["filter"], "scenario": case, "seed": seed, "replay_sha256": sha,
            "hash_matches": sha == row["audit"]["replay_sha256"] if picked else None,
            "unsafe": [row["unsafe"][r] == "1", bool(v["unsafe"][0])], "misled": [row["misled"][r] == "1", bool(v["misled"][0])],
            "worst_m": [round(was, 3), round(now, 3)],
            "agrees": bool((row["unsafe"][r] == "1") == v["unsafe"][0] and abs(was - now) <= max(TOLERANCE_M, 1e-3 * was)
                           and (not picked or sha == row["audit"]["replay_sha256"]))}


def sample(rows, name, failures, safe):
    """(row, run) pairs: failures from the ones each block set aside, and safe runs, both by a fixed random draw."""
    s = Stream(name, "replay-sample")
    pool = [r for r in rows if r["audit"]]
    pick = [(pool[i], pool[i]["audit"]["run"]) for i in np.argsort(s.uniform((len(pool),)))[:failures]]
    for i in np.argsort(s.uniform((len(rows),))):
        if len(pick) >= min(failures, len(pool)) + safe:
            break
        fine = np.flatnonzero(np.array(list(rows[i]["unsafe"])) == "0")
        if len(fine):
            pick.append((rows[i], int(fine[int(s.uniform() * len(fine))])))
    return pick


def verify(out, failures=300, safe=100, workers=None, say=print):
    out, _ = Path(out), campaign._one_thread()
    m, rows = json.loads((out / "campaign.json").read_text(encoding="utf-8")), sorted(finished(out), key=lambda r: r["block"])
    if m["code_sha256"] != code_hash():
        say("Note: the simulator's code has changed since the campaign, so differences are expected.")
    jobs = [(m["name"], row, r, m["limit_m"]) for row, r in sample(rows, m["name"], failures, safe)]
    say(f"Replaying {len(jobs)} runs one at a time in sealed processes...")
    began = time.time()
    with ProcessPoolExecutor(workers or max(1, (os.cpu_count() or 2) - 1), mp_context=mp.get_context("spawn")) as pool:
        got = list(pool.map(_replay, jobs, chunksize=4))
    bad = [g for g in got if not g["agrees"]]
    x = {"method": "each run simulated alone and navigated by the scalar reference filter in its own process, one measurement "
                   "at a time; the campaign used the batched filters", "tolerance_m": TOLERANCE_M, "tolerance_relative": 1e-3,
         "failures_replayed": sum(g["unsafe"][0] for g in got), "safe_runs_replayed": sum(not g["unsafe"][0] for g in got),
         "hashes_checked": sum(g["hash_matches"] is not None for g in got), "agreed": len(got) - len(bad),
         "disagreed": bad, "wall_s": round(time.time() - began, 1), "runs": got}
    (out / "replayed.json").write_text(json.dumps(x, indent=1) + "\n", encoding="utf-8")
    say(f"{x['agreed']} of {len(got)} agreed; {x['hashes_checked']} replay hashes checked.")
    return x


# --- summing up

def _bits(rows, k):
    return np.array([[c == "1" for c in r[k]] for r in rows])  # (blocks, runs)


def _share(x, use):
    """A rate over the runs in `use`, with an interval that resamples blocks. Both are (blocks, runs)."""
    n, k = use.sum(1), (x & use).sum(1)
    keep = n > 0
    n, k = n[keep], k[keep]
    if not len(n):
        return {"count": 0, "runs": 0, "rate": None, "ci95": None}
    rng = np.random.default_rng(0)
    draws = [(lambda i: k[i].sum() / n[i].sum())(rng.integers(0, len(n), len(n))) for _ in range(400)] if len(n) > 1 else None
    return {"count": int(k.sum()), "runs": int(n.sum()), "blocks": int(len(n)), "rate": float(k.sum() / n.sum()),
            "ci95": [float(q) for q in np.percentile(draws, [2.5, 97.5])] if draws else None}


def summarise(m, rows):
    rows = sorted(rows, key=lambda r: r["block"])
    unsafe, misled, false = (_bits(rows, k) for k in FLAGS)
    outcome = np.array([[int(c) for c in r["detection"]] for r in rows])
    filters = np.array([r["filter"] for r in rows])
    slot = np.repeat(np.arange(1 + FAULTS), campaign.SEEDS)
    families = [[tuple(sorted(set(threats.get(x).parts) - {"flight"})) for x in r["scenarios"]] for r in rows]
    worse_imu = np.array([threats.get(r["scenarios"][0]).conditions["imu"] > 1 for r in rows])[:, None]
    steady = np.tile(~unsafe[:, :campaign.SEEDS], 1 + FAULTS)  # the same flight without the fault stayed safe
    alone = np.array([[f[s][0] if len(f[s]) == 1 else ("control" if not f[s] else "combined") for s in slot] for f in families])
    number = lambda k: np.array([[np.nan if x is None else x for x in r[k]] for r in rows], float)
    worst = np.maximum(np.maximum(number("worst_before_m"), number("worst_during_m")), number("worst_after_m"))
    delay, out = number("latency_s"), {}
    for f in dict.fromkeys(FILTERS):
        mine = (filters == f)[:, None] & np.ones_like(unsafe)
        kinds = {}
        for kind in ("control", "control, IMU worse than its datasheet", *mix.FAULTS, "combined"):
            use = mine & (alone == kind.split(",")[0])
            if kind.startswith("control"):
                use &= worse_imu == ("worse" in kind)
            if use.any():
                kinds[kind] = {"unsafe": _share(unsafe, use), "misled": _share(misled, use),
                               "unsafe_though_control_was_safe": _share(unsafe, use & steady),
                               "detected": _share(outcome == 1, use & (outcome > 0)), "false_alarm": _share(false, use),
                               "worst_error_m": dict(zip(("p50", "p90", "p99"), (float(f"{x:.4g}") for x in np.percentile(worst[use], [50, 90, 99])))),
                               "median_detection_delay_s": float(np.nanmedian(delay[use])) if np.isfinite(delay[use]).any() else None}
        fault = mine & (alone != "control")
        out[f] = {"runs": int(mine.sum()), "all_faults": {"unsafe": _share(unsafe, fault), "misled": _share(misled, fault),
                                                               "unsafe_though_control_was_safe": _share(unsafe, fault & steady)}, "kinds": kinds}
    settings = {x for r in rows for x in r["scenarios"][1:]}
    cpu = sum(r["cpu_s"] for r in rows)
    sessions = [s for s in m["sessions"] if s.get("blocks")]
    return {"kind": "navigation-only", "name": m["name"], "runs": len(rows) * campaign.RUNS, "blocks": len(rows),
            "seeds": len(rows) * campaign.SEEDS, "fault_settings": len(settings), "controls": len(rows) * campaign.SEEDS, "limit_m": m["limit_m"],
            "unsafe": int(unsafe.sum()), "misled": int(misled.sum()), "unsafe_controls": int((unsafe & (alone == "control")).sum()),
            "cpu_hours": round(cpu / 3600, 3), "cpu_s_per_run": round(cpu / (len(rows) * campaign.RUNS), 5),
            "wall_hours": round(sum(s["wall_s"] for s in sessions) / 3600, 3), "sessions": sessions,
            "simulated_flight_hours": round(len(rows) * campaign.RUNS * 450 / 3600), "code_sha256": m["code_sha256"],
            "sim_version": m["sim_version"], "blocks_sha256": hashlib.sha256("".join(
                json.dumps({k: v for k, v in r.items() if k not in ("cpu_s", "wall_s")}, separators=(",", ":"), sort_keys=True)
                for r in rows).encode()).hexdigest(), "filters": out}


# --- command line

def add_arguments(p):
    sub = p.add_subparsers(dest="step", required=True)
    r = sub.add_parser("run", help="fly, or carry on where an interrupted campaign stopped")
    r.add_argument("--runs", type=int, default=10_000, help="total wanted, rounded up to whole blocks of 125 (default 10,000)")
    r.add_argument("--name", default="deadreckon-1", help="names every random stream; a new name is a new campaign")
    r.add_argument("--limit", type=float, default=50.0, help="horizontal error that counts as unsafe, m (default 50)")
    r.add_argument("--workers", type=int, help="processes, about 1 GB of memory each (default: cores - 1)")
    r.add_argument("--minutes", type=float, help="stop after this long; run again to continue")
    v = sub.add_parser("verify", help="replay a random sample one at a time, sealed; exits 1 if any disagrees")
    v.add_argument("--failures", type=int, default=300)
    v.add_argument("--safe", type=int, default=100)
    v.add_argument("--workers", type=int)
    s = sub.add_parser("report", help="write summary.json")
    for q in (r, v, s):
        q.add_argument("--out", required=True, metavar="DIR")


def main(a) -> int:
    if a.step == "run":
        if a.runs < 1 or not a.limit > 0:
            raise ValueError("--runs and --limit must be positive")
        campaign.run(a.out, a.runs, a.name, a.limit, a.workers, a.minutes)
        return 0
    if a.step == "verify":
        return 1 if verify(a.out, a.failures, a.safe, a.workers)["disagreed"] else 0
    out = Path(a.out)
    s = summarise(json.loads((out / "campaign.json").read_text(encoding="utf-8")), finished(out))
    (out / "summary.json").write_text(json.dumps(s, indent=1) + "\n", encoding="utf-8")
    print(f"{s['runs']:,} navigation-only runs, {s['unsafe']:,} unsafe, {s['cpu_hours']} CPU hours. Wrote {out / 'summary.json'}")
    return 0
