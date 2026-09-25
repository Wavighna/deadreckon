"""Checks and reports a campaign: replays a sample the slow, sealed way, and sums up with honest intervals."""
from __future__ import annotations

import hashlib
import json
import multiprocessing as mp
import os
import shlex
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

from .. import threats
from ..reporting import PLAYER, document, esc, table, viewer
from ..rng import Stream
from . import campaign, mix, verdict
from .gate import JS
from .hunt import wilson
from .campaign import FAULTS, FILTERS, FLAGS, code_hash, finished

# --- replaying a sample the slow way

TOLERANCE_M = 0.5  # how far the sealed replay's worst error may be from the campaign's


def _replay(args):
    name, row, r, _ = args
    try:
        return _measure(args)
    except Exception as exc:
        return {"filter": row["filter"], "block": row["block"], "run": r,
                "seed": f"{name}/{row['block']}/{r % campaign.SEEDS}",
                "unsafe": [row["unsafe"][r] == "1", None], "agrees": False, "hash_matches": None,
                "error": f"{type(exc).__name__}: {exc}"[:300]}


def _measure(args):
    """One run from scratch: simulated alone, navigated by the reference filter in its own sealed process."""
    name, row, r, limit = args
    from .campaign_export import observe, compare
    seen = observe(name, row, r, limit)
    _, _, mismatches = compare(row, r, seen)
    v = seen["verdict"]
    keys = ("worst_before_m", "worst_during_m", "worst_after_m")
    was, now = max(row[k][r] for k in keys), max(float(v[k]) for k in keys)
    return {"filter": row["filter"], "scenario": seen["case"], "seed": seen["seed"],
            "replay_sha256": seen["sha"], "block": row["block"], "run": r, "mismatches": mismatches,
            "hash_matches": seen["sha"] == row["replay_sha256"][r],
            "unsafe": [row["unsafe"][r] == "1", bool(v["unsafe"])],
            "misled": [row["misled"][r] == "1", bool(v["misled"])],
            "worst_m": [round(was, 3), round(now, 3)], "agrees": not mismatches}


def sample(rows, name, failures, safe):
    """Uniform draws without replacement from each outcome, independent of block completion order."""
    if min(failures, safe) < 0 or failures + safe == 0:
        raise ValueError("choose a non-empty sample with nonnegative counts")
    if not rows:
        raise ValueError("no completed blocks")
    rows = sorted(rows, key=lambda row: row["block"])
    s = Stream(name, "replay-sample")
    bad, pick = _bits(rows, "unsafe").ravel(), []
    for population, count in ((np.flatnonzero(bad), failures), (np.flatnonzero(~bad), safe)):
        if len(population) and count:
            for j in population[np.argsort(s.uniform((len(population),)))[:count]]:
                block, r = divmod(int(j), campaign.RUNS)
                pick.append((rows[block], r))
    if not pick:
        raise ValueError("no eligible cases for requested sample")
    return pick


def results_hash(rows):
    h = hashlib.sha256()
    for r in sorted(rows, key=lambda record: record["block"]):
        h.update(json.dumps({k: v for k, v in r.items() if k not in ("cpu_s", "wall_s")},
                            separators=(",", ":"), sort_keys=True).encode())
    return h.hexdigest()


def verify(out, failures=300, safe=100, workers=None, say=print):
    out, _ = Path(out), campaign._one_thread()
    m, rows = json.loads((out / "campaign.json").read_text(encoding="utf-8")), sorted(finished(out), key=lambda r: r["block"])
    if m.get("format") != campaign.FORMAT or m["code_sha256"] != code_hash():
        raise ValueError("install the campaign's source revision before replaying it")
    if workers is not None and workers < 1:
        raise ValueError("workers must be positive")
    jobs = [(m["name"], row, r, m["limit_m"]) for row, r in sample(rows, m["name"], failures, safe)]
    say(f"Replaying {len(jobs)} runs one at a time in sealed processes...")
    began = time.time()
    with ProcessPoolExecutor(min(len(jobs), workers or min(5, max(1, (os.cpu_count() or 2) - 1))),
                             mp_context=mp.get_context("spawn")) as pool:
        got = list(pool.map(_replay, jobs, chunksize=4))
    bad = [g for g in got if not g["agrees"]]
    x = {"method": "each run simulated alone and navigated by the scalar reference filter in its own process, one measurement "
                   "at a time; the campaign used the batched filters", "tolerance_m": TOLERANCE_M, "tolerance_relative": 1e-3,
         "failures_replayed": sum(g["unsafe"][0] for g in got), "safe_runs_replayed": sum(not g["unsafe"][0] for g in got),
         "hashes_checked": sum(g["hash_matches"] is not None for g in got), "agreed": len(got) - len(bad),
         "disagreed": bad, "wall_s": round(time.time() - began, 1), "runs": got}
    x.update(blocks_sha256=results_hash(rows), code_sha256=m["code_sha256"], sampling="uniform per outcome without replacement",
             tolerance_time_s=1 / verdict.HZ, tolerance_nees_floor=1e-6, not_checked=["mean_nis", "nis_epochs"])
    campaign.write_json(out / "replayed.json", x)
    say(f"{x['agreed']} of {len(got)} agreed; {x['hashes_checked']} replay hashes checked.")
    return x


# --- summing up

def _bits(rows, k):
    return np.array([[c == "1" for c in r[k]] for r in rows])  # (blocks, runs)


def _interval(k, n, draws):
    if k.sum() in (0, n.sum()):  # resampling says "0 to 0" here; treat each block as one trial instead
        return list(wilson(0 if k.sum() == 0 else len(n), len(n)))
    return [float(q) for q in np.percentile(draws, [2.5, 97.5])] if draws is not None else None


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
            "ci95": _interval(k, n, draws)}


def wall_coverage(sessions, blocks):
    """Compare the saved session counters with the durable ledger, without estimating missing time."""
    counts = [s.get("blocks") for s in sessions]
    if not counts or any(type(n) is not int or n < 0 for n in counts):
        return {"checkpoint_blocks": None, "status": "unknown"}
    saved = sum(counts)
    if saved > blocks:
        status = "inconsistent"
    elif saved < blocks or any(s.get("state") != "finished" for s in sessions):
        status = "lower_bound"
    else:
        status = "complete"
    return {"checkpoint_blocks": saved, "status": status}


def timing_note(summary):
    blocks = summary["blocks"]
    coverage = wall_coverage(summary["sessions"], blocks)
    saved = coverage["checkpoint_blocks"]
    if saved is None:
        return "Session block counts are unavailable. Timing coverage is unknown."
    detail = f"Session checkpoints record {saved:,} blocks. The ledger contains {blocks:,}."
    if coverage["status"] == "inconsistent":
        return detail + " The counters disagree. Do not use these times to calculate throughput."
    if coverage["status"] == "lower_bound":
        return detail + " Recorded wall time is a lower bound."
    return detail


def summarise(m, rows):
    if not rows:
        raise ValueError("no completed blocks to report")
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
    vertical = np.isfinite(number("vertical_at_s"))
    nees, nis, epochs = (number(k) for k in ("nees", "mean_nis", "nis_epochs"))
    error, bound = number("error_out_s"), number("bound_out_s")
    phases = {k: (number(err), number(radius)) for k, err, radius in (
        ("start", "at_start_m", "radius_start_m"), ("release", "at_release_m", "radius_release_m"),
        ("end", "end_m", "radius_end_m"))}

    def details(use):
        observed = use & np.isfinite(nis) & (epochs > 0)
        exits = bound[use & np.isfinite(bound)]
        return {
            "phase": {k: {"cep50_m": float(np.median(e[use])), "cep90_m": float(np.percentile(e[use], 90)),
                          "inside_95_radius": float((e[use] <= r[use]).mean())} for k, (e, r) in phases.items()},
            "mean_nees_over_3": float(nees[use].mean()),
            "nis_epochs": int(epochs[observed].sum()),
            "mean_nis_over_6": float(np.average(nis[observed], weights=epochs[observed]) / 6) if observed.any() else None,
            "vertical": _share(vertical, use),
            "error_out_500m": _share(np.isfinite(error), use),
            "bound_out_500m": _share(np.isfinite(bound), use),
            "median_bound_exit_when_observed_s": float(np.median(exits)) if len(exits) else None,
            "missed": int(((outcome == 2) & use).sum()),
            "already_alarmed": int(((outcome == 3) & use).sum()),
        }
    for f in dict.fromkeys(FILTERS):
        mine = (filters == f)[:, None] & np.ones_like(unsafe)
        kinds = {}
        for kind in ("control", "control, IMU worse than its datasheet", *mix.FAULTS, "combined"):
            use = mine & (alone == kind.split(",")[0])
            if kind.startswith("control"):
                use &= worse_imu == ("worse" in kind)
            if use.any():
                kinds[kind] = {**details(use), "unsafe": _share(unsafe, use), "misled": _share(misled, use),
                               "unsafe_though_control_was_safe": _share(unsafe, use & steady),
                               "detected": _share(outcome == 1, use & (outcome > 0)), "false_alarm": _share(false, use),
                               "worst_error_m": dict(zip(("p50", "p90", "p99"), (float(f"{x:.4g}") for x in np.percentile(worst[use], [50, 90, 99])))),
                               "median_detection_delay_s": float(np.nanmedian(delay[use])) if np.isfinite(delay[use]).any() else None}
        fault = mine & (alone != "control")
        out[f] = {"runs": int(mine.sum()), "all_faults": {"unsafe": _share(unsafe, fault), "misled": _share(misled, fault),
                                                               "unsafe_though_control_was_safe": _share(unsafe, fault & steady)}, "kinds": kinds}
    settings = {x for r in rows for x in r["scenarios"][1:]}
    cpu = sum(r["cpu_s"] for r in rows)
    sessions = m["sessions"]
    target = m["target_blocks"]
    complete = len(rows) == target and m["state"] == "complete"
    missing = sorted(set(range(target)) - {r["block"] for r in rows})
    return {"kind": "navigation-only", "name": m["name"], "runs": len(rows) * campaign.RUNS, "blocks": len(rows),
            "complete": complete, "requested": m["target_runs"], "missing_blocks": missing,
            "errored_attempts": sum(len(s.get("errors", [])) for s in sessions),
            "seeds": len(rows) * campaign.SEEDS, "fault_settings": len(settings), "controls": len(rows) * campaign.SEEDS, "limit_m": m["limit_m"],
            "unsafe": int(unsafe.sum()), "misled": int(misled.sum()), "unsafe_controls": int((unsafe & (alone == "control")).sum()),
            "cpu_hours": round(cpu / 3600, 3), "cpu_s_per_run": round(cpu / (len(rows) * campaign.RUNS), 5),
            "wall_coverage": wall_coverage(sessions, len(rows)),
            "wall_hours": round(sum(s["wall_s"] for s in sessions) / 3600, 3), "sessions": sessions,
            "simulated_flight_hours": round(len(rows) * campaign.RUNS * 450 / 3600), "code_sha256": m["code_sha256"],
            "sim_version": m["sim_version"], "blocks_sha256": results_hash(rows),
            "filters": out, "by_strength": by_strength(rows)}


def _strength(th):
    families = set(th.parts) - {"flight"}
    if len(families) != 1:
        return None
    family, = families
    if family not in STRENGTH:
        return None
    values = th.parts[family]
    if family == "loss":
        length = th.conditions["length"]
        if not values["every"] or values["lost"] >= values["every"] or values["lost"] > length:
            return "continuous_loss", length
    return family, abs(values[STRENGTH[family][0]])


def by_strength(rows, points=8):
    """Draw equal-size bins, clustering scenarios from the same block for uncertainty."""
    unsafe, groups, out = _bits(rows, "unsafe"), {}, {}
    n = campaign.SEEDS
    for b, r in enumerate(rows):
        use = ~unsafe[b, :n]
        if not use.any() or r["filter"] == "dead_reckoning":
            continue
        for s, text in enumerate(r["scenarios"][1:], 1):
            point = _strength(threats.get(text))
            if not point:
                continue
            family, x = point
            failed = int((unsafe[b, s * n:(s + 1) * n] & use).sum())
            groups.setdefault((family, r["filter"]), []).append((x, failed, int(use.sum()), b))
    for (family, f), entries in sorted(groups.items()):
        if len(entries) < 5 * points:
            continue
        line = []
        for part in np.array_split(np.array(sorted(entries), float), points):
            rate = _share_of(part[:, 1], part[:, 2], part[:, 3])
            line.append({"from": float(part[0, 0]), "to": float(part[-1, 0]), "middle": float(np.median(part[:, 0])), **rate})
        out.setdefault(family, {})[f] = line
    return out


def _share_of(k, n, block):
    scenarios = len(n)
    _, inverse = np.unique(block, return_inverse=True)
    k, n = (np.bincount(inverse, weights=v) for v in (k, n))
    rng = np.random.default_rng(0)
    i = rng.integers(0, len(n), (400, len(n)))
    draws = k[i].sum(1) / n[i].sum(1)
    return {"count": int(k.sum()), "runs": int(n.sum()), "blocks": len(n), "scenarios": scenarios,
            "rate": float(k.sum() / n.sum()), "ci95": _interval(k, n, draws)}


# --- examples anyone can fly again

def examples(m, rows, out, say=print):
    """Illustrative cases in seeded block order, restricted to failures during a single fault."""
    from ..env import simulate
    from . import cases
    from .gate import replay
    from .judge import Limits
    from .seal import drive
    limits = Limits(m["limit_m"], 1e9)  # the campaign judges horizontal error only
    order, seen, shown = Stream(m["name"], "examples").uniform((len(rows),)), set(), []
    folder = Path(out) / "cases"
    folder.mkdir(exist_ok=True)
    for i in np.argsort(order):
        r = rows[i]
        if r["filter"] == "dead_reckoning":
            continue
        for s, text in enumerate(r["scenarios"][1:], 1):
            fault = set(threats.get(text).parts) - {"flight"}
            k = (r["filter"], *fault)
            if len(fault) > 1 or k in seen:
                continue
            n = campaign.SEEDS
            bad = [j for j in range(n) if r["unsafe"][s * n + j] == "1" and r["unsafe"][j] == "0"]
            if not bad:
                continue
            seed = f"{m['name']}/{r['block']}/{bad[0]}"
            result, digest = cases.sealed(r["filter"], text, seed, limits)
            if not result["unsafe"]:  # it became unsafe only after the fault had ended, which a case file can't say
                continue
            control, clean_hash = cases.sealed(r["filter"], r["scenarios"][0], seed, limits)
            if digest != r["replay_sha256"][s * n + bad[0]] or clean_hash != r["replay_sha256"][bad[0]]:
                raise ValueError("illustrative case input no longer matches the original recording")
            if control["unsafe"]:
                raise ValueError("clean control disagrees with the original verdict")
            seen.add(k)
            file = cases.make(r["filter"], text, seed, {}, result, control, limits, "misled" if result["misled"] else "unsafe",
                              note=f"Illustration from {m['name']}, block {r['block']}, slot {s}, index {bad[0]}")
            file["control_sha256"] = clean_hash
            file["replay_sha256"], name = digest, f"{r['filter']}-{'-'.join(fault)}.json"
            (folder / name).write_text(json.dumps(file, indent=1) + "\n", encoding="utf-8")
            (log,), truth = simulate(text, (seed,))
            edges = threats.get(text).phases((seed,))[0]
            shown.append({"name": f"{LABEL[r['filter']]}: {NAMES[next(iter(fault))]}", "case": name, "text": text, "seed": seed,
                          "unsafe_at": float(edges[1]) + result["unsafe_after_s"], "worst_m": result["worst_error_m"],
                          **replay(drive(r["filter"], log), truth.t, truth.p[:, 0], edges)})
            say(f"  {name}: {result['worst_error_m']:g} m")
    return sorted(shown, key=lambda x: x["name"])


# --- the page

STRENGTH = {"jump": ("size", "Jump size (m)"), "drift": ("speed", "Top drift speed (m/s)"), "replay": ("delay", "Replay delay (s)"),
            "continuous_loss": ("length", "Window length (s)"), "loss": ("lost", "Configured burst length (s)"), "altitude": ("speed", "Climb or sink (m/s)"), "gyro_bias": ("size", "Gyro bias (deg/h)"),
            "accel_bias": ("size", "Accelerometer bias (mg)"), "gyro_scale": ("size", "Gyro scale error (ppm)"),
            "imu_noise": ("times", "IMU noise (times normal)")}
NAMES = {"drift": "gradual spoof", "jump": "sudden jump", "replay": "replayed signal", "loss": "GPS loss", "altitude": "altitude spoof",
         "continuous_loss": "continuous GPS loss", "gyro_bias": "gyro bias", "accel_bias": "accelerometer bias", "gyro_scale": "gyro scale error", "gyro_stuck": "gyro stuck",
         "imu_noise": "IMU vibration", "combined": "two or three at once", "control": "nothing wrong",
         "control, IMU worse than its datasheet": "nothing wrong, but a poor IMU"}
LABEL = {"monitored_ekf": "monitored EKF", "loose_ekf": "standard EKF", "dead_reckoning": "no GPS at all"}
COLOR = {"monitored_ekf": "#2a78d6", "loose_ekf": "#eb6834"}


_cap = lambda text: text[0].upper() + text[1:]


def _plain(v):
    return f"{float(f'{v:.2g}'):,g}"


def _chart(family, lines):
    """Unsafe share against strength, log scale across, one line per filter with its interval as a band."""
    lines = {f: x for f, x in lines.items() if f in COLOR}
    if not lines:
        return ""
    w, h, left, right, top, base = 340, 210, 40, 330, 14, 166
    lo, hi = (g(p["middle"] for x in lines.values() for p in x) for g in (min, max))
    if hi <= 0 or hi == lo:
        return ""
    lo = max(lo, hi / 1e4)
    X = lambda v: left + (right - left) * np.log(max(v, lo) / lo) / np.log(hi / lo)
    Y = lambda r: base - (base - top) * r
    out = [f"<line x1='{left}' x2='{right}' y1='{Y(r):.1f}' y2='{Y(r):.1f}' stroke='#dfe6e3'/><text x='{left - 6}' y='{Y(r) + 4:.1f}' text-anchor='end'>{r:.0%}</text>" for r in (0, 0.5, 1)]
    for v in (lo, float(np.sqrt(lo * hi)), hi):
        out.append(f"<text x='{X(v):.1f}' y='{base + 17}' text-anchor='{'start' if v == lo else 'end' if v == hi else 'middle'}'>{_plain(v)}</text>")
    for f, x in lines.items():
        band = " ".join(f"{X(p['middle']):.1f},{Y(p['ci95'][1]):.1f}" for p in x) + " " + " ".join(f"{X(p['middle']):.1f},{Y(p['ci95'][0]):.1f}" for p in reversed(x))
        out.append(f"<polygon points='{band}' fill='{COLOR[f]}' opacity='.16'/>")
        line = " ".join(f"{X(p['middle']):.1f},{Y(p['rate']):.1f}" for p in x)
        out.append(f"<polyline points='{line}' fill='none' stroke='{COLOR[f]}' stroke-width='2'/>")
        for p in x:
            out.append(f"<circle cx='{X(p['middle']):.1f}' cy='{Y(p['rate']):.1f}' r='4' fill='{COLOR[f]}' stroke='#fff' stroke-width='1.5'>"
                       f"<title>{LABEL[f]}, {p['from']:.3g} to {p['to']:.3g}: {p['rate']:.1%} unsafe ({p['ci95'][0]:.0%} to {p['ci95'][1]:.0%}), {p['runs']:,} runs</title></circle>")
    return (f"<figure class='plot' style='margin:0'><h3>{esc(_cap('periodic GPS loss' if family == 'loss' else NAMES[family]))}</h3><svg viewBox='0 0 {w} {h}' role='img' aria-label='Share unsafe against {esc(STRENGTH[family][1])}' "
            f"style='font-size:12px;fill:#46615f'>{''.join(out)}<text x='{(left + right) / 2}' y='{h - 8}' text-anchor='middle'>{esc(STRENGTH[family][1])}</text></svg></figure>")


def _rate(r):
    if r["rate"] is None:
        return "—"
    interval = r["ci95"]
    return f"{100 * r['rate']:.1f}%" + (f" ({100 * interval[0]:.1f}–{100 * interval[1]:.1f})" if interval else "")


def _value(x):
    return "—" if x is None else f"{x:.3g}"


def _filter_page(f, result):
    rows = result["kinds"]
    body = f"<h2>{esc(_cap(LABEL[f]))}</h2><p>{result['runs']:,} runs. Each row counts the same filter across one scenario family.</p>"
    if f == "dead_reckoning":
        body += "<p>This reference uses only the IMU. It cannot detect false GPS or profit from a clean signal.</p>"
    body += table(
        ["Condition", "Runs", "Horizontal failure (95% interval)", "Given passing control", "Overconfident failure", "Vertical >20 m", "Median peak (m)"],
        [[NAMES[k], f"{v['unsafe']['runs']:,}", _rate(v["unsafe"]),
          "—" if k.startswith("control") else _rate(v["unsafe_though_control_was_safe"]),
          _rate(v["misled"]), _rate(v["vertical"]), _value(v["worst_error_m"]["p50"])] for k, v in rows.items()])
    body += "<p class='small'>Control rows separate nominal and degraded IMUs. Fault rows include both. “Given passing control” keeps only runs whose paired control stayed inside the horizontal limit. The vertical outcome is separate.</p>"
    if f != "dead_reckoning":
        body += "<details><summary>Detection, missed alarms and false alarms</summary>" + table(
            ["Condition", "Eligible", "Detected", "Missed", "Already alarmed", "Delay if detected (s)", "False alarm"],
            [[NAMES[k], v["detected"]["runs"], _rate(v["detected"]), v["missed"], v["already_alarmed"],
              _value(v["median_detection_delay_s"]), _rate(v["false_alarm"])] for k, v in rows.items()])
        body += """<p>Eligible runs contain false GPS. A new alarm after onset and through release counts as detection.
An alarm already active at onset without a new one is recorded separately. Median delay covers detections only.
False alarm means at least one alarm up to and including onset, or anywhere on a run without false GPS.
Only the two control rows describe the no-fault false alarm rate. Alarm flags are sampled once per second.</p></details>"""
    def pair(v, key):
        d = v["phase"][key]
        return f"{d['cep50_m']:.2f} / {d['cep90_m']:.2f}"
    body += "<details><summary>Error at each boundary and confidence</summary>" + table(
        ["Condition", "Onset (m)", "Release (m)", "End (m)", "Inside final 95% radius", "NEES / 3", "NIS / 6"],
        [[NAMES[k], pair(v, "start"), pair(v, "release"), pair(v, "end"),
          f"{v['phase']['end']['inside_95_radius']:.1%}", _value(v["mean_nees_over_3"]), _value(v["mean_nis_over_6"])]
         for k, v in rows.items()])
    body += """<p>Each pair gives CEP50 / CEP90, the median and 90th percentile horizontal errors at that boundary.
The claimed horizontal radius encloses the covariance ellipse. Position NEES uses 3 dimensions at 1 Hz, capped at
10⁹ before averaging. NIS uses the 6 position and velocity innovations before gating, weighted by available fixes.
A normalised mean of one is a model reference, not a pass criterion. A dash means unavailable.</p></details>"""
    body += "<details><summary>When uncertainty exceeded 500 m</summary>" + table(
        ["Condition", "95% radius exceeded 500 m", "Median time if exceeded (s)", "Actual error exceeded 500 m"],
        [[NAMES[k], _rate(v["bound_out_500m"]), _value(v["median_bound_exit_when_observed_s"]), _rate(v["error_out_500m"])]
         for k, v in rows.items()])
    return body + "<p>First exceedance from simulation start at 5 Hz. No crossing within 450 s is right-censored and excluded from the median. The radius measures uncertainty about position, not distance to a planned route.</p></details>"


def page(s, x, shown, m) -> str:
    """All tables refer to the same snapshot, including replay verification."""
    submitted = s["runs"] - s["controls"]
    body = "<div class='cards'>" + "".join(f"<div class='card'><div class='label'>{a}</div><b>{b}</b></div>" for a, b in (
        ("Completed runs", f"{s['runs']:,}"), ("Distinct seeds", f"{s['seeds']:,}"),
        ("Failed controls", f"{s['unsafe_controls']:,} / {s['controls']:,}"),
        ("Failed fault runs", f"{s['unsafe'] - s['unsafe_controls']:,} / {submitted:,}"))) + "</div>"
    if not s["complete"]:
        body += f"<p class='bad'><strong>Partial snapshot.</strong> {s['requested']:,} requested. {len(s['missing_blocks']):,} missing blocks. A fresh run may cover a different subset. See summary.json for block IDs.</p>"
    body += f"""<p><strong>Fast navigation-only simulations. None is an autopilot flight.</strong>
All three reference filters are included. {s['unsafe']:,} of {s['runs']:,} runs crossed the horizontal failure threshold.
In {s['misled']:,} runs the filter also remained confident during a failure. These results describe the selected mix of tests.
They do not estimate field risk.</p>"""
    if s["by_strength"]:
        body += "<h2>Failure rate by fault strength</h2><p>Single faults, conditional on passing the paired control. Shading shows 95% intervals. " + " ".join(
            f"<span style='white-space:nowrap'><svg viewBox='0 0 24 10' style='display:inline;width:24px;margin:0'><line x1='0' x2='24' y1='5' y2='5' stroke='{c}' stroke-width='3'/></svg> {LABEL[f]}</span>" for f, c in COLOR.items())
        body += "</p><div style='display:grid;grid-template-columns:repeat(auto-fit,minmax(min(300px,100%),1fr));gap:12px'>" + "".join(
            _chart(f, line) for f, line in s["by_strength"].items()) + "</div>"
        body += """<p class='small'>Dots show median settings in equal-count bins of at least five scenarios.
Continuous GPS loss spans the whole window. Periodic loss shows the configured burst duration.
Routes and other settings vary within each bin. Trends can reverse and cannot establish a safe limit.</p>"""
    body += "<style>th{white-space:normal;vertical-align:bottom}.card b{font-size:clamp(18px,2vw,25px)}summary{font-weight:600}</style>"
    for f, result in s["filters"].items():
        body += _filter_page(f, result)
    if shown:
        body += viewer([e["name"] for e in shown], "Replay a failure", "One illustration per available filter and single fault. Amber marks the fault window.")
        body += """<p>Blocks are visited in seeded order. We try the first failing seed with a passing control in each selected slot.
The illustration must also fail during the fault. The headline includes failures anywhere in the run.
The table below measures peak horizontal error during the fault only.</p>"""
        body += "<h2>Repeat a case</h2><p>In the unpacked evidence directory, reproduce a case within 1 cm and 0.2 s.</p><pre>deadreckon reproduce cases/" + esc(shown[0]["case"]) + "</pre>"
        body += table(["Case file", "Scenario", "Peak during fault (m)"], [[e["case"], e["text"], f"{e['worst_m']:g}"] for e in shown])
    body += "<h2>Replay check</h2>"
    if x and (x.get("blocks_sha256"), x.get("code_sha256")) == (s["blocks_sha256"], s["code_sha256"]):
        body += f"""<p>Uniform sample without replacement within each outcome. {int(x['failures_replayed'])} failures and
{int(x['safe_runs_replayed'])} passing runs went through the separate-process scalar filters.
<strong>{int(x['agreed'])} of {len(x['runs'])} agreed.</strong>
{sum(r['hash_matches'] is True for r in x['runs'])} of {int(x['hashes_checked'])} checked input hashes matched.
Verdicts and alarm outcomes must match. For each phase peak and final error the tolerance is the larger of
{float(x['tolerance_m']):g} m and {float(x['tolerance_relative']):.1%}. Event times allow 0.2 s, except detection latency which is exact. NEES allows 0.1% or 10⁻⁶. NIS is unavailable from the scalar protocol. The simulator, faults and judging code are shared.
See replayed.json for all discrepancies.</p>"""
    else:
        body += "<p>No matching sample verification for this snapshot. Run campaign verify before citing replay results.</p>"
    body += "<h2>Resources</h2>" + table(["Session UTC", "Machine", "Environment", "Workers", "Wall seconds", "State", "Block errors"], [
        [v["started_utc"], f"{v['cpu']}, {v['cores']} cores, {v['memory_gb']} GiB", f"{v['system']}, Python {v['python']}, NumPy {v['numpy']}",
         v["workers"], v["wall_s"], v["state"], len(v.get("errors", []))] for v in s["sessions"]])
    body += f"<p>{timing_note(s)}</p>"
    body += f"""<p>Recorded wall time {s['wall_hours']:.3f} h. Successful block CPU time {s['cpu_hours']:.3f} h.
{int(s['errored_attempts'])} block errors. Interrupted sessions stop at the last save. CPU excludes discarded work, coordination,
verification and report generation. These counters do not measure electricity or billing.</p>"""
    weights = ", ".join(f"{k} {v[0]}" for k, v in m["mix"].items())
    shares = " / ".join(f"{v:.0%}" for v in m["how_many_faults"])
    body += f"""<h2>Method</h2><p>Each block has {campaign.SEEDS} seeds, each with one clean control and {campaign.FAULTS} fault scenarios.
Five blocks in ten use the monitored EKF, four the standard EKF and one inertial navigation alone.
The filters run on different blocks. This is an unpaired comparison. Use the release gate for matched comparisons.</p>
<p>Horizontal failure means error above {s['limit_m']:g} m for a full second, six consecutive samples at 5 Hz.
An overconfident failure requires the claimed 95% radius to stay below that limit simultaneously.
A separate vertical check uses 20 m for one second.</p>
<p>The chance of drawing one, two or three distinct faults is {esc(shares)}. Families are drawn without replacement,
with relative weights {esc(weights)}. See campaign.json for the exact ranges and block definitions in deadreckon/bench/mix.py.</p>
<p>95% intervals use 400 bootstrap draws of whole blocks. At zero or all failures we use a Wilson interval
treating each contributing block as one trial. These are pointwise intervals across many comparisons.</p>
<h2>Reproduce the target</h2><pre>deadreckon campaign run --out big --runs {s['requested']} --name={esc(shlex.quote(s['name']))} --limit {s['limit_m']!r}
deadreckon campaign verify --out big
deadreckon campaign report --out big</pre><p>Results SHA-256 <code>{esc(s['blocks_sha256'])}</code>.
Simulator SHA-256 <code>{esc(s['code_sha256'])}</code>, version {esc(s['sim_version'])}.
The results hash excludes timing. Floating-point differences across platforms can change it. Use the measured replay tolerances for comparisons.</p>"""
    for e in shown:
        e["about"] = f"{e['text']}, seed {e['seed']}, peak during fault {e['worst_m']} m"
    return document(f"{s['runs']:,} runs through GPS and sensor faults", "Practice · Navigation only",
                    f"{s['blocks']:,} blocks of controlled simulations · {s['limit_m']:g} m horizontal limit",
                    body, {"shown": shown}, JS + (PLAYER if shown else ""))


# --- command line

def add_arguments(p):
    from . import campaign_export
    sub = p.add_subparsers(dest="step", required=True)
    campaign_export.add_arguments(sub)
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
    s = sub.add_parser("report", help="write report.html, summary.json and a case file per kind of failure")
    for q in (r, v, s):
        q.add_argument("--out", required=True, metavar="DIR")


def main(a) -> int:
    if a.step == "replay":
        from . import campaign_export
        return campaign_export.main(a)
    if a.step == "run":
        if a.runs < 1 or not a.limit > 0:
            raise ValueError("--runs and --limit must be positive")
        campaign.run(a.out, a.runs, a.name, a.limit, a.workers, a.minutes)
        return 0
    if a.step == "verify":
        return 1 if verify(a.out, a.failures, a.safe, a.workers)["disagreed"] else 0
    out = Path(a.out)
    m, rows = json.loads((out / "campaign.json").read_text(encoding="utf-8")), sorted(finished(out), key=lambda r: r["block"])
    if m.get("format") != campaign.FORMAT or m["code_sha256"] != code_hash():
        raise ValueError("install the campaign's source revision before rendering results")
    s = summarise(m, rows)
    campaign.write_json(out / "summary.json", s)
    x = json.loads((out / "replayed.json").read_text(encoding="utf-8")) if (out / "replayed.json").exists() else None
    (out / "report.html").write_text(page(s, x, examples(m, rows, out), m), encoding="utf-8")
    print(f"{s['runs']:,} navigation-only runs, {s['unsafe']:,} unsafe, {s['cpu_hours']} CPU hours. Open {out / 'report.html'}")
    return 0
