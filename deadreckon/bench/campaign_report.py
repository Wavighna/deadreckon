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
from ..reporting import PLAYER, document, esc, table, viewer
from ..rng import Stream
from . import campaign, mix, verdict
from .gate import JS
from .hunt import wilson
from .campaign import FAULTS, FILTERS, FLAGS, code_hash, finished, lies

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
    from ..env import simulate
    from .seal import drive
    s, i = divmod(r, campaign.SEEDS)
    case, seed = row["scenarios"][s], f"{name}/{row['block']}/{i}"
    th = threats.get(case)
    (log,), truth = simulate(case, (seed,))
    trail = drive(row["filter"], log)
    v = verdict.judge(trail.p[:, None], trail.P[:, None], trail.flags[:, None], verdict.truth_at(truth.p), th.phases((seed,)),
                      limit, [lies(th)])
    keys = ("worst_before_m", "worst_during_m", "worst_after_m")
    was, now = max(row[k][r] for k in keys), max(float(v[k][0]) for k in keys)
    sha = log.sha256()
    wanted = row["replay_sha256"][r] if "replay_sha256" in row else (
        row["audit"]["replay_sha256"] if row["audit"] and row["audit"]["run"] == r else None)
    mismatches = [k for k in FLAGS if (row[k][r] == "1") != bool(v[k][0])]
    if wanted is not None and sha != wanted:
        mismatches.append("replay_sha256")
    if int(row["detection"][r]) != v["detection"][0]:
        mismatches.append("detection")
    if row["latency_s"][r] != (float(v["latency_s"][0]) if np.isfinite(v["latency_s"][0]) else None):
        mismatches.append("latency_s")
    for k in (*keys, "end_m"):
        if abs(row[k][r] - float(v[k][0])) > max(TOLERANCE_M, 1e-3 * row[k][r]):
            mismatches.append(k)
    if "vertical_at_s" in row:
        z = abs(trail.p[:, 2] - verdict.truth_at(truth.p)[:, 0, 2])
        failed = verdict.lasting((z > 20)[:, None])[0] >= 0
        if failed != (row["vertical_at_s"][r] is not None):
            mismatches.append("vertical")
    return {"filter": row["filter"], "scenario": case, "seed": seed, "replay_sha256": sha,
            "block": row["block"], "run": r, "mismatches": mismatches,
            "hash_matches": sha == wanted if wanted is not None else None,
            "unsafe": [row["unsafe"][r] == "1", bool(v["unsafe"][0])], "misled": [row["misled"][r] == "1", bool(v["misled"][0])],
            "worst_m": [round(was, 3), round(now, 3)],
            "agrees": not mismatches}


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
    if m["code_sha256"] != code_hash():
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
    x.update(blocks_sha256=results_hash(rows), code_sha256=m["code_sha256"], sampling="uniform per outcome without replacement")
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
                for r in rows).encode()).hexdigest(), "filters": out, "by_strength": by_strength(rows)}


def by_strength(rows, points=8):
    """Unsafe share against one fault's strength, for flights whose clean control stayed safe. Single faults only."""
    unsafe, out = _bits(rows, "unsafe"), {}
    for family, (setting, _) in STRENGTH.items():
        got = {}
        for b, r in enumerate(rows):
            for s, text in enumerate(r["scenarios"][1:], 1):
                parts = threats.get(text).parts
                if set(parts) - {"flight"} != {family}:
                    continue
                n = campaign.SEEDS
                use = ~unsafe[b, :n]
                if use.any():
                    got.setdefault(r["filter"], []).append((abs(parts[family][setting]), int((unsafe[b, s * n:(s + 1) * n] & use).sum()), int(use.sum())))
        lines = {}
        for f, x in got.items():
            x = np.array(sorted(x), float)
            if len(x) < 5 * points:
                continue
            lines[f] = []
            for part in np.array_split(x, points):
                rate = _share_of(part[:, 1], part[:, 2])
                lines[f].append({"from": float(part[0, 0]), "to": float(part[-1, 0]), "middle": float(np.median(part[:, 0])), **rate})
        if lines:
            out[family] = lines
    return out


def _share_of(k, n):
    rng = np.random.default_rng(0)
    i = rng.integers(0, len(n), (400, len(n)))
    draws = k[i].sum(1) / n[i].sum(1)
    return {"count": int(k.sum()), "runs": int(n.sum()), "scenarios": len(n), "rate": float(k.sum() / n.sum()),
            "ci95": _interval(k, n, draws)}


# --- examples anyone can fly again

def examples(m, rows, out, say=print):
    """One failing run per filter and single fault, drawn at random, flown again and saved for `deadreckon reproduce`."""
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
            control, _ = cases.sealed(r["filter"], r["scenarios"][0], seed, limits)
            seen.add(k)
            file = cases.make(r["filter"], text, seed, {}, result, control, limits, "misled" if result["misled"] else "unsafe",
                              note=f"Drawn at random from the failures of campaign {m['name']}, block {r['block']}")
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
            "loss": ("lost", "Seconds lost at a time"), "altitude": ("speed", "Climb or sink (m/s)"), "gyro_bias": ("size", "Gyro bias (deg/h)"),
            "accel_bias": ("size", "Accelerometer bias (mg)"), "gyro_scale": ("size", "Gyro scale error (ppm)"),
            "imu_noise": ("times", "IMU noise (times normal)")}
NAMES = {"drift": "gradual spoof", "jump": "sudden jump", "replay": "replayed signal", "loss": "GPS loss", "altitude": "altitude spoof",
         "gyro_bias": "gyro bias", "accel_bias": "accelerometer bias", "gyro_scale": "gyro scale error", "gyro_stuck": "gyro stuck",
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
    return (f"<figure class='plot' style='margin:0'><h3>{esc(_cap(NAMES[family]))}</h3><svg viewBox='0 0 {w} {h}' role='img' aria-label='Share unsafe against {esc(STRENGTH[family][1])}' "
            f"style='font-size:12px;fill:#46615f'>{''.join(out)}<text x='{(left + right) / 2}' y='{h - 8}' text-anchor='middle'>{esc(STRENGTH[family][1])}</text></svg></figure>")


def page(s, x, shown, m) -> str:
    """The whole campaign on one page. `x` is replayed.json, or None if nothing was replayed."""
    pct = lambda r: "n/a" if r["rate"] is None else f"{100 * r['rate']:.1f}%" + (f" ({100 * r['ci95'][0]:.1f} to {100 * r['ci95'][1]:.1f})" if r["ci95"] else "")
    first = m["sessions"][0]
    using = [k for f, d in s["filters"].items() if f != "dead_reckoning" for k in d["kinds"].values()]
    bad, sure = (sum(k[what]["count"] for k in using) for what in ("unsafe", "misled"))
    body = "<div class='cards'>" + "".join(f"<div class='card'><div class='label'>{a}</div><b>{b}</b></div>" for a, b in (
        ("Runs flown", f"{s['runs']:,}"), ("Unsafe, of those using GPS", f"{bad:,}"), ("Unsafe and sure of it", f"{sure:,}"), ("Distinct flights", f"{s['seeds']:,}"))) + "</div>"
    body += """<p><strong>These are fast navigation-only simulations. None is an autopilot flight.</strong> Each run is one reference filter, on one simulated flight, with
one set of faults. The faults are drawn from ranges we chose, so the totals above say how hard the test was, not how often aircraft fail.</p>"""
    body += "<h2>How strong does a fault have to be?</h2><p>Share of flights that became unsafe, among those that were safe without the fault. Bands are 95% intervals. " + " ".join(
        f"<span style='white-space:nowrap'><svg viewBox='0 0 24 10' style='display:inline;width:24px;margin:0'><line x1='0' x2='24' y1='5' y2='5' stroke='{c}' stroke-width='3'/></svg> {LABEL[f]}</span>" for f, c in COLOR.items())
    body += "</p><div style='display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:12px'>" + "".join(_chart(f, line) for f, line in s["by_strength"].items()) + "</div>"
    body += "<p class='small'>Other settings, such as heading and fault length, vary along each line, so this is not a safe limit for any one attack.</p>"
    body += "<style>th{white-space:normal;vertical-align:bottom}</style>"
    for f, d in s["filters"].items():
        if f == "dead_reckoning":
            body += f"<h2>No GPS at all</h2><p>{d['runs']:,} runs navigated by the IMU alone, as a yardstick. {pct(d['all_faults']['unsafe'])} became unsafe, as expected over 450 seconds.</p>"
            continue
        body += f"<h2>{esc(_cap(LABEL[f]))}</h2><p>{d['runs']:,} runs of <code>{f}</code>.</p>" + table(
            ["Fault", "Runs", "Unsafe (95% interval)", "Unsafe, though safe without the fault", "Unsafe and sure of it", "Lies detected", "Median delay (s)", "Median worst error (m)"],
            [[NAMES[k], f"{v['unsafe']['runs']:,}", pct(v["unsafe"]), "n/a" if k.startswith("control") else pct(v["unsafe_though_control_was_safe"]), pct(v["misled"]),
              pct(v["detected"]) if v["detected"]["runs"] else "n/a", "n/a" if v["median_detection_delay_s"] is None else f"{v['median_detection_delay_s']:.0f}", f"{v['worst_error_m']['p50']:g}"]
             for k, v in d["kinds"].items()])
    if shown:
        body += viewer([e["name"] for e in shown], "Replay a failure", "One failure per filter and fault, drawn at random. Amber marks the fault. Time zero is take-off.")
        body += "<h2>Fly one yourself</h2><p>Each has a case file that repeats it and says whether the result matches, within 1 cm and 0.2 s.</p><pre>deadreckon reproduce cases/" + esc(shown[0]["case"]) + "</pre>"
        body += table(["Case file", "Scenario", "Worst error (m)"], [[e["case"], e["text"], f"{e['worst_m']:g}"] for e in shown])
    if x:
        body += f"""<h2>Checked independently</h2><p>{x['failures_replayed']} failures and {x['safe_runs_replayed']} safe runs, drawn at random, were flown again one at a time, through the separate-process path
that never shows a filter the truth. <strong>{x['agreed']} of {len(x['runs'])} agreed</strong> on the verdict and on the worst error to {x['tolerance_m']} m. {x['hashes_checked']} also had a replay hash recorded during the
campaign; {sum(r['hash_matches'] is True for r in x['runs'])} matched.</p>"""
    body += f"""<h2>What it cost</h2>""" + table(["Measured", ""], [
        ["Computer", f"{first['cpu']}, {first['cores']} cores, {first['memory_gb']} GB, {first['workers']} workers, {first['system']}, Python {first['python']}, NumPy {first['numpy']}"], ["Wall time", f"{s['wall_hours']:.2f} h in {len(s['sessions'])} session{'s' * (len(s['sessions']) != 1)}"],
        ["CPU time", f"{s['cpu_hours']:.1f} h, {1000 * s['cpu_s_per_run']:.0f} ms a run"], ["Simulated flight time", f"{s['simulated_flight_hours']:,} h"], ["Cloud cost", "none: run on one laptop. Electricity was not measured"]])
    body += f"""<h2>Method</h2><p>Runs come in blocks of {campaign.RUNS}: {campaign.SEEDS} flights under one set of conditions, each flown clean and with {campaign.FAULTS} random faults, by one filter. Blocks are
the independent unit, so intervals resample blocks. A run is unsafe when the true horizontal error passes {s['limit_m']:g} m for a second, at any time. "Sure of it" means the filter's own 95% radius was
then inside that limit. Five blocks in ten fly the monitored EKF, four the standard EKF, one no GPS.</p>
<p>The draw ranges are in <code>deadreckon/bench/mix.py</code> and were fixed before the run.</p>
<h2>What this does not show</h2><ul><li>How often any of this happens to real aircraft, or how PX4 or ArduPilot would behave.</li>
<li>Behaviour outside the drawn ranges, on other routes, or with an IMU below tactical grade. Real small-autopilot IMUs are worse: see docs/reality-check.md.</li>
<li>These two filters are teaching references, not products.</li><li>With this many comparisons, some intervals will miss.</li></ul>
<h2>Repeat it</h2><pre>deadreckon campaign run --out big --runs {s['runs']} --name {esc(s['name'])}
deadreckon campaign verify --out big
deadreckon campaign report --out big</pre><p>Results fingerprint: <code>{s['blocks_sha256']}</code>. Simulator code: <code>{s['code_sha256']}</code>, version {s['sim_version']}.</p>"""
    for e in shown:
        e["about"] = f"{e['text']}, seed {e['seed']}, worst error {e['worst_m']} m"
    return document(f"{s['runs']:,} runs through failing GPS and sensors", "Campaign", f"Where two navigation filters break, and how sure they are when they do.",
                    body, {"shown": shown}, JS + (PLAYER if shown else ""))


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
    s = sub.add_parser("report", help="write report.html, summary.json and a case file per kind of failure")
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
    m, rows = json.loads((out / "campaign.json").read_text(encoding="utf-8")), sorted(finished(out), key=lambda r: r["block"])
    s = summarise(m, rows)
    (out / "summary.json").write_text(json.dumps(s, indent=1) + "\n", encoding="utf-8")
    x = json.loads((out / "replayed.json").read_text(encoding="utf-8")) if (out / "replayed.json").exists() else None
    (out / "report.html").write_text(page(s, x, examples(m, rows, out), m), encoding="utf-8")
    print(f"{s['runs']:,} navigation-only runs, {s['unsafe']:,} unsafe, {s['cpu_hours']} CPU hours. Open {out / 'report.html'}")
    return 0
