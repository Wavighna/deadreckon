#!/usr/bin/env python3
"""Check the recorded-sensor evidence behind docs/reality-check.md, offline, with the standard library only.

    python3 realcheck.py verify  [--out results.json] [--strict]
    python3 realcheck.py report  [--out report.html]
    python3 realcheck.py preflight [--logs DIR]
    python3 realcheck.py compare FRESH.json

Exit codes: 0 everything checked agrees, 1 something disagrees, 2 the inputs are not the pinned ones or cannot be
read, 3 (preflight) this machine cannot rerun the estimator yet.

This never runs the estimator and never sees a raw log. It works from the summaries stored at the pinned commit.
"""
from __future__ import annotations

import argparse
import os
import hashlib
import importlib.util
import json
import math
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("DEADRECKON_LOG_TREE", HERE))
SNAPSHOT = DATA / "snapshot"
COMMIT = "6586c0a63dbc9de1da2c0958c5058ec7946d4caa"
TREE = "3de26d5edd7d8545bdf25f213ee00900be1b5610"
DOC, COMPARISON, SOURCES = "docs/reality-check.md", "docs/data/flight-comparison.json", "docs/data/flight-sources.json"
PILOT, CODE = "docs/data/reality-check.json", "deadreckon/bench/real.py"

SECONDS = ("5", "10", "20", "30")
SHIPPED, RETUNED, SIM_RETUNED = "as shipped", "with PX4's noise settings", "with PX4's noise settings, IMU x10"
PER_LOG = {SHIPPED: "as_shipped", RETUNED: "retuned"}
METRICS = {"error": "median_m", "uncut": "uncut_prediction_median_m", "radius": "median_claimed_95_m"}
ROWS = {"Recorded, default": ("real", SHIPPED), "Recorded, retuned": ("real", RETUNED),
        "Simulated, default IMU": ("simulated", "as shipped, IMU x1"),
        "Simulated, IMU ×10": ("simulated", "as shipped, IMU x10"),
        "Simulated, retuned, IMU ×10": ("simulated", SIM_RETUNED)}
HALF = 0.005 + 1e-9  # published distances are rounded to 0.01 m
CAP = 1e8            # stands for "no upper bound"
WORDS = dict(zip("one two three four five six seven eight nine ten twelve".split(), [*range(1, 11), 12]))


class Unusable(Exception):
    """The inputs are missing, altered or malformed."""


class Impossible(Exception):
    """No set of windows could have produced these published figures."""


# --- inputs

def git_id(kind, body):
    return hashlib.sha1(f"{kind} {len(body)}\0".encode() + body).hexdigest()


def tree_id(entries):
    """The Git tree ID for {path: (mode, blob ID)}, so the file list is tied to the commit and not just to itself."""
    here, below = {}, {}
    for path, item in entries.items():
        head, _, rest = path.partition("/")
        if rest:
            below.setdefault(head, {})[rest] = item
        else:
            here[head] = item
    here.update({name: ("40000", tree_id(sub)) for name, sub in below.items()})
    order = sorted(here, key=lambda n: (n + "/" if n in below else n).encode())
    return git_id("tree", b"".join(f"{here[n][0]} {n}\0".encode() + bytes.fromhex(here[n][1]) for n in order))


def check_inputs(root=SNAPSHOT, listing=DATA / "pinned-tree.txt"):
    entries = {}
    for line in listing.read_text(encoding="utf-8").splitlines():
        head, path = line.split("\t")
        mode, _, blob = head.split()
        entries[path] = (mode, blob)
    if tree_id(entries) != TREE:
        raise Unusable(f"{listing.name} does not describe commit {COMMIT[:7]}")
    for path, (_, blob) in entries.items():
        f = root / path
        if not f.is_file() or git_id("blob", f.read_bytes()) != blob:
            raise Unusable(f"{path} is missing or differs from commit {COMMIT[:7]}")
    return len(entries)


def strict_json(text):
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("duplicate JSON key")
        return dict(pairs)

    def refuse(token):
        raise ValueError(f"non-finite number {token}")
    return json.loads(text, object_pairs_hook=unique, parse_constant=refuse)


def load(root=SNAPSHOT):
    read = lambda name: (root / name).read_text(encoding="utf-8")
    return {"doc": read(DOC), "readme": read("README.md"), "status": read("docs/status.md"), "code": read(CODE),
            "ins": read("deadreckon/nav/ins.py"), "imu": read("deadreckon/sensors/imu.py"),
            "flight": read("deadreckon/truth/flight.py"), "env": read("deadreckon/env/env.py"),
            "rerun": read("examples/flight_check.py"), "comparison": strict_json(read(COMPARISON)),
            "sources": strict_json(read(SOURCES)), "pilot": strict_json(read(PILOT))}


# --- bounds on order statistics, from summaries

def quantile(values, fraction):
    """numpy.percentile's default: linear interpolation between order statistics."""
    v = sorted(values)
    at = fraction * (len(v) - 1)
    k = int(at + 1e-12)
    return v[k] if at - k < 1e-12 else v[k] + (at - k) * (v[k + 1] - v[k])


def reconstruct(sizes, facts):
    """Conditional bounds on ranked values (order statistics), from rounded quantiles of groups of windows.

    sizes: {log: windows}. facts: [(logs, fraction, published value)]. Returns {log: [[low, high], ...]}, where
    entry k bounds the k-th smallest value in that log. It is not the k-th window flown, and not an observed distance. A quantile never decreases when one value grows, so holding the others at the extreme that the
    order allows gives a bound that cannot exclude the truth. The bounds are safe but not always the tightest possible.
    """
    box = {log: [[0.0, CAP] for _ in range(n)] for log, n in sizes.items()}

    def at(cells, i, a, side):
        """The group's quantile with ranked value i at `a` and the rest as low (side 0) or high (side 1) as allowed."""
        log, rank, _ = cells[i]
        return quantile([a if j == i else (b[side] if other != log else max(b[0], a) if side == 0 and k > rank
                                           else min(b[1], a) if side == 1 and k < rank else b[side])
                         for j, (other, k, b) in enumerate(cells)], fraction)

    def edge(allowed, inside, outside):
        """The furthest point from `inside` towards `outside` that is still allowed."""
        for _ in range(90):
            mid = (inside + outside) / 2
            inside, outside = (mid, outside) if allowed(mid) else (inside, mid)
        return outside

    for _ in range(100):
        before = [tuple(b) for log in box for b in box[log]]
        for logs, fraction, value in facts:
            cells = [(log, rank, b) for log in logs for rank, b in enumerate(box[log])]
            for i, (_, _, b) in enumerate(cells):
                under, over = (lambda a: at(cells, i, a, 0) <= value + HALF), (lambda a: at(cells, i, a, 1) >= value - HALF)
                if not under(b[0]) or not over(b[1]):
                    raise Impossible(f"no set of values fits {value} at quantile {fraction} over {len(cells)} windows")
                if not under(b[1]):
                    b[1] = edge(under, b[0], b[1])
                if not over(b[0]):
                    b[0] = edge(over, b[1], b[0])
        for row in box.values():
            for a, b in zip(row, row[1:]):
                b[0] = max(a[0], b[0])
            for a, b in zip(row[::-1], row[-2::-1]):
                b[1] = min(a[1], b[1])
            if any(low > high + 1e-6 for low, high in row):
                raise Impossible("bounds crossed")
        if all(abs(x - y) < 1e-6 for old, new in zip(before, (b for log in box for b in box[log])) for x, y in zip(old, new)):
            break
    return box


def facts_for(comparison, name, second, metric, pooled=True):
    """The published quantiles that involve one filter, horizon and metric."""
    key, out = METRICS[metric], []

    def add(logs, row):
        out.append((logs, 0.5, row[key]))
        if metric == "error":
            out.append((logs, 0.9, row["p90_m"]))
    logs = comparison["logs"]
    for log in logs:
        add((log["sha256"],), log[PER_LOG[name]]["after"][second])
    if pooled:
        whole = comparison["real"][name]
        add(tuple(log["sha256"] for log in logs), whole["after"][second])
        kept = whole["accepted_at_start"]
        if kept["windows"]:
            add(tuple(log["sha256"] for log, n in zip(logs, kept["windows_per_log"]) if n), kept["after"][second])
    return out


def spread(box, logs, fraction):
    """Bounds on a quantile over some logs."""
    cells = [b for log in logs for b in box[log]]
    return [quantile([b[side] for b in cells], fraction) for side in (0, 1)]


def middle_pair(box, logs, median):
    """Bounds on the two values that an even-sized sample's median averages."""
    cells = [b for log in logs for b in box[log]]
    k = len(cells) // 2
    (a_low, b_low), (a_high, b_high) = (sorted(b[side] for b in cells)[k - 1:k + 1] for side in (0, 1))
    total = 2 * (median - HALF), 2 * (median + HALF)
    return ([max(a_low, total[0] - b_high), min(a_high, total[1] - b_low)],
            [max(b_low, total[0] - a_high), min(b_high, total[1] - a_low)])


def tidy(bounds):
    low, high = bounds
    return [round(low, 2), None if high >= CAP / 2 else round(high, 2)]


def tight(bounds):
    low, high = bounds
    return high is not None and high - low <= max(0.1, 1e-3 * high)


# --- the evidence, piece by piece

def order_statistics(comparison, ids):
    """Conditional bounds on each log's ranked values, one filter, horizon and metric at a time."""
    logs = [log["sha256"] for log in comparison["logs"]]
    sizes = {log["sha256"]: log["retuned"]["windows"] for log in comparison["logs"]}
    boxes, checks = {}, []
    for name in PER_LOG:
        whole = comparison["real"][name]
        groups = [("all windows", logs, whole)]
        if whole["accepted_at_start"]["windows"]:
            kept = [s for s, n in zip(logs, whole["accepted_at_start"]["windows_per_log"]) if n]
            groups.append(("accepted at cutoff", kept, whole["accepted_at_start"]))
        for second in SECONDS:
            for metric, key in METRICS.items():
                alone = reconstruct(sizes, facts_for(comparison, name, second, metric, pooled=False))
                for label, members, block in groups:
                    for fraction, field in [(0.5, key)] + ([(0.9, "p90_m")] if metric == "error" else []):
                        low, high = spread(alone, members, fraction)
                        value = block["after"][second][field]
                        checks.append({"filter": PER_LOG[name], "group": label, "seconds": int(second), "field": field,
                                       "published": value, "per_log_bounds": tidy((low, high)),
                                       "agrees": low - HALF <= value <= high + HALF})
                try:
                    boxes[name, second, metric] = reconstruct(sizes, facts_for(comparison, name, second, metric))
                except Impossible as e:
                    checks.append({"filter": PER_LOG[name], "group": "all published figures together", "seconds": int(second),
                                   "field": key, "published": None, "per_log_bounds": None, "agrees": False, "why": str(e)})
    rows = [{"log": ids[log], "rank": i + 1, "of": sizes[log],
             **{PER_LOG[name]: {second: {metric + "_bounds_m": tidy(boxes[name, second, metric][log][i]) for metric in METRICS
                                         if (name, second, metric) in boxes} for second in SECONDS} for name in PER_LOG}}
            for log in logs for i in range(sizes[log])]
    return rows, checks, boxes


def headline(comparison, ids, boxes):
    """The 30 s median of ten: the mean of the 5th and 6th smallest values, each known only as a conditional bound."""
    box = boxes.get((RETUNED, "30", "error"))
    if box is None:
        return None
    whole, logs = comparison["real"][RETUNED], [log["sha256"] for log in comparison["logs"]]
    kept = [s for s, n in zip(logs, whole["accepted_at_start"]["windows_per_log"]) if n]
    value = whole["accepted_at_start"]["after"]["30"]["median_m"]
    below, above = middle_pair(box, kept, value)
    return {"published_median_m": value, "windows": whole["accepted_at_start"]["windows"],
            "fifth_smallest_bounds_m": tidy(below), "sixth_smallest_bounds_m": tidy(above),
            "note": "A median of ten averages its two middle values and can fall between them. That is not a contradiction.",
            "median_without_log_bounds_m": {ids[s]: tidy(spread(box, [k for k in kept if k != s], 0.5)) for s in kept},
            "per_log_medians_m": {ids[log["sha256"]]: log["retuned"]["after"]["30"]["median_m"] for log in comparison["logs"]},
            "all_windows": {"median_m": whole["after"]["30"]["median_m"], "p90_m": whole["after"]["30"]["p90_m"]},
            "accepted_p90_m": whole["accepted_at_start"]["after"]["30"]["p90_m"]}


def divergence(d, src, ids):
    """Recorded against simulated, from stored figures and constants in the pinned source."""
    for name, text in (("ins", "GYRO_BIAS, ACCEL_BIAS = 3.1 * DEG / 3600, 1.0e-3 * 9.80665"),
                       ("imu", "gyro_turn_on=3 * DEG / 3600"), ("flight", "DT = 0.02"),
                       ("flight", 'uniforms(seeds, "speed", (), 48, 60)'), ("env", "GNSS_EVERY = 50")):
        if text not in src[name]:
            raise Unusable(f"expected source constant not found: {text}")
    hour = math.pi / 180 / 3600
    prior, turn_on = math.sqrt(3) * 3.1 * hour, math.sqrt(3) * 10 * 3 * hour  # length of a 3-axis bias, 1 sigma per axis
    rejection, logs = [], []
    for log in d["logs"]:
        a, b = log["as_shipped"], log["retuned"]
        rejection.append({"source": ids[log["sha256"]], "default": a["fixes_refused"] / a["fixes"], "retuned": b["fixes_refused"] / b["fixes"]})
        gyro = log["px4_gyro_bias_estimate"]
        logs.append({"log": ids[log["sha256"]], "median_speed_m_s": log["median_speed_m_s"], "top_speed_m_s": log["top_speed_m_s"],
                     "fix_hz": round(log["fixes"] / log["seconds"], 1), "imu_hz": log["imu_hz"],
                     "imu_time_missing": log["imu_samples_dropped"] + 0.0, "gyro_bias_estimate_rad_s": gyro,
                     "gyro_bias_over_default_prior": round(gyro / prior, 1), "gyro_bias_over_simulated_x10": round(gyro / turn_on, 1)})
    sim = d["simulated"]
    rate = lambda s: s["fixes_refused"] / s["fixes"]
    rejection.append({"source": "simulated, IMU ×10", "default": rate(sim["as shipped, IMU x10"]), "retuned": rate(sim[SIM_RETUNED])})
    rejection.append({"source": "simulated, default IMU", "default": rate(sim["as shipped, IMU x1"]), "retuned": None})
    worst = max(d["logs"], key=lambda log: rate(log["retuned"]))
    rest = [log["retuned"] for log in d["logs"] if log is not worst]
    whole, lucky = d["real"][RETUNED], sim["as shipped, IMU x10"]["accepted_at_start"]
    curves = {"recorded, retuned, accepted at cutoff": whole["accepted_at_start"], "simulated, retuned, IMU ×10": sim[SIM_RETUNED],
              "simulated, default filter and IMU": sim["as shipped, IMU x1"]}
    growth = {}
    for name, block in curves.items():
        after = block["after"]
        e10, e30 = after["10"]["median_m"], after["30"]["median_m"]
        growth[name] = {"windows": block["windows"], "error_m": [after[s]["median_m"] for s in SECONDS],
                        "uncut_m": [after[s]["uncut_prediction_median_m"] for s in SECONDS],
                        "radius_m": [after[s]["median_claimed_95_m"] for s in SECONDS],
                        "inside_radius": [round(after[s]["inside_claim"] * block["windows"]) for s in SECONDS],
                        "growth_exponent_10_to_30_s": round(math.log(e30 / e10) / math.log(3), 2),
                        "radius_over_error_at_30_s": round(after["30"]["median_claimed_95_m"] / e30, 2)}
    return {"rejection": [{k: round(v, 4) if isinstance(v, float) else v for k, v in r.items()} for r in rejection],
            "retuned_rejections_from_one_log": {"log": ids[worst["sha256"]], "refused": worst["retuned"]["fixes_refused"],
                                                "of_all_refused": whole["fixes_refused"],
                                                "rate_without_it": round(sum(r["fixes_refused"] for r in rest) / sum(r["fixes"] for r in rest), 4)},
            "accepted_at_cutoff": {label: [d[g][n]["windows"] - d[g][n]["already_coasting"], d[g][n]["windows"]] for label, (g, n) in ROWS.items()},
            "simulated_x10_accepted_and_inside_at_30_s": round(lucky["after"]["30"]["inside_claim"] * lucky["windows"]),
            "growth": growth, "recordings": logs,
            "simulator": {"vehicle": "fixed wing", "commanded_speed_m_s": [48, 60], "fix_hz": 1.0, "imu_hz": 50.0}}


def missing(d, sources, rows):
    logs, entries = d["logs"], sources["logs"]
    kept = [e for e in entries if e["status"] == "included"]
    slots = {log["sha256"]: math.floor((log["seconds"] - d["warm_up_s"]) / 30) for log in logs}
    done = sum(log["retuned"]["windows"] for log in logs)
    values = [r[f][s]["error_bounds_m"] for r in rows for f in PER_LOG.values() for s in SECONDS if "error_bounds_m" in r[f][s]]
    total = sum(log["seconds"] for log in logs)
    return [
        {"what": "Raw recordings", "detail": f"{len(kept)} files, {sum(e['bytes'] for e in kept):,} bytes. Only IDs, sizes and SHA-256 are stored.",
         "effect": "No recorded distance, rejection or log fact can be re-derived offline."},
        {"what": "Window rows", "detail": f"{done} windows were measured, only quantiles were kept. {sum(map(tight, values))} of {len(values)} "
         "ranked cut-off distances have conditional bounds no wider than 0.1 m or 0.1%.",
         "effect": "No individual window can be checked. Bounds apply to ranks, and do not say which window or when."},
        {"what": "Windows started but not finished", "detail": f"{sum(slots.values())} whole 30 s slots follow the warm-up, {done} windows are reported. "
         "The code drops a window with a missing endpoint and does not count it.", "effect": "The number discarded, and why, is not published."},
        {"what": "Time never tested", "detail": f"The recordings span {total:.0f} s. Warm-up takes {4 * d['warm_up_s']:.0f} s and complete windows cover {30 * done} s.",
         "effect": "Behaviour in the first 90 s is outside this evidence."},
        {"what": "Excluded candidates", "detail": f"{len(entries) - len(kept)} of {len(entries)} candidates were dropped. "
         f"{sum('sha256' not in e for e in entries)} of them have no size or hash.", "effect": "Nothing shows how the filter behaves on the excluded flights."},
        {"what": "Selection record", "detail": "The hardware, flight mode, no-error and distinct-vehicle filters and the index order appear only in prose.",
         "effect": "The choice of these ten cannot be repeated from the repository."},
        {"what": "Simulated results by seed", "detail": "Only pooled figures are stored for 8 seeds of 12 windows.",
         "effect": "Simulated medians match the stored summary, with nothing finer to check them against."},
        {"what": "How the numbers were made", "detail": "The JSON records no code commit, date, or Python, NumPy or pyulog version. Git shows it was committed "
         "together with the current analysis code.", "effect": "A small rerun difference could not be traced to a cause."},
        {"what": "Independent position reference", "detail": "The comparison target is the same receiver that feeds the filter.",
         "effect": "Distances show disagreement with that receiver, not position error."}]


# --- published statements

def claims(src, checks):
    doc, d, sources = src["doc"], src["comparison"], src["sources"]
    logs, entries = d["logs"], sources["logs"]
    kept = [e for e in entries if e["status"] == "included"]
    real, sim = d["real"], d["simulated"]
    retuned, accepted = real[RETUNED], real[RETUNED]["accepted_at_start"]
    out = []

    def number(text):
        text = text.lower().replace(",", "")
        return WORDS[text] if text in WORDS else float(text)

    def close(text, value):
        places = len(text.partition(".")[2])
        return abs(number(text) - value) <= (1e-9 if isinstance(value, int) else 0.5 * 10 ** -places + HALF)

    def add(what, said, evidence, basis, status, where=DOC, line=None, note=""):
        out.append({"what": what, "where": where + (f":{line}" if line else ""), "published": said, "evidence": evidence,
                    "basis": basis, "status": status, "note": note})

    def stated(what, pattern, values, basis, where=DOC, text=None, note=""):
        """Each number captured by the pattern, against the evidence for it."""
        text = doc if text is None else text
        found = list(re.finditer(pattern, text))
        if len(found) != 1:
            return add(what, None, None, basis, "conflict", where, note=f"expected the sentence once, found {len(found)}")
        line = text[:found[0].start()].count("\n") + 1
        for said, value in zip(found[0].groups(), values):
            add(what, said, value, basis, "matches" if close(said, value) else "conflict", where, line, note)

    def bounds(filter_, group, second, field):
        c = next(c for c in checks if (c["filter"], c["group"], c["seconds"], c["field"]) == (filter_, group, second, field))
        return c["per_log_bounds"], c["agrees"]

    # The results table
    table = [(i, [c.strip() for c in line.strip("|").split("|")]) for i, line in enumerate(doc.splitlines(), 1) if line.startswith("| ")]
    if [r[0] for _, r in table[1:]] != list(ROWS):
        add("results table", None, None, "stored summary", "conflict", note="rows are not the expected five")
    for line, row in table[1:]:
        if row[0] not in ROWS:
            continue
        group, name = ROWS[row[0]]
        s, recorded = d[group][name], group == "real"
        parts = [log[PER_LOG[name]] for log in logs] if recorded else None
        basis = "recomputed from per-log counts" if recorded else "recomputed from pooled counts"
        n = sum(p["windows"] for p in parts) if recorded else sum(s["windows_per_log"])
        coasting = sum(p["already_coasting"] for p in parts) if recorded else n - sum(s["accepted_at_start"]["windows_per_log"])
        refused, fixes = (sum(p[k] for p in parts) if recorded else s[k] for k in ("fixes_refused", "fixes"))
        for what, said, value in (("windows", row[1], n), ("already rejecting GPS", row[2], coasting), ("fixes rejected", row[3], 100 * refused / fixes)):
            ok = close(said, value) if isinstance(value, int) else abs(float(said.rstrip("%")) - value) <= 0.05 + 1e-9
            add(f"{row[0]}: {what}", said, value if isinstance(value, int) else round(value, 2), basis, "matches" if ok else "conflict", line=line)
        for cell, second, field in zip(row[4:], (10, 20, 30, 30), ["median_m"] * 3 + ["uncut_prediction_median_m"]):
            value = s["after"][str(second)][field]
            text, _, unit = cell.partition(" ")
            ok, note, basis = unit == "m" and close(text, value), "", "stored pooled figure only"
            if recorded:
                span, inside = bounds(PER_LOG[name], "all windows", second, field)
                ok, note, basis = ok and inside, f"per-log figures allow {span[0]} to {span[1]} m", "bounded by per-log figures"
            add(f"{row[0]}: {'uncut, ' if 'uncut' in field else ''}{second} s", cell, value, basis, "matches" if ok else "conflict", line=line, note=note)

    # Prose backed by figures
    end = accepted["after"]["30"]
    spans = [bounds("retuned", "accepted at cutoff", 30, f) for f in ("median_m", "uncut_prediction_median_m", "median_claimed_95_m")]
    per_log = "bounded by per-log figures"
    counts, stored, manifest, code = "recomputed from per-log counts", "one stored field, reported by the log itself", "recomputed from the manifest", "constant in the pinned code"
    stated("headline: withheld against uncut at 30 s", r"a median \*\*([\d.]+) m\*\* from the withheld receiver fix, versus \*\*([\d.]+) m\*\*",
           (end["median_m"], end["uncut_prediction_median_m"]), per_log, note=f"per-log figures allow {spans[0][0]} and {spans[1][0]} m")
    stated("windows and recordings behind the headline", r"covers the (\w+) windows in which the filter accepted the fix at cutoff, from (\w+) recordings",
           (sum(log["retuned"]["windows"] - log["retuned"]["already_coasting"] for log in logs),
            sum(log["retuned"]["windows"] > log["retuned"]["already_coasting"] for log in logs)), counts)
    stated("windows left out of the headline", r"(\w+) additional windows from a fourth recording", (sum(log["retuned"]["already_coasting"] for log in logs),), counts)
    stated("median 95% radius", r"Even the \w+ accepted-start recorded windows had a median reported 95% radius of ([\d.]+) m", (end["median_claimed_95_m"],),
           per_log, note=f"per-log figures allow {spans[2][0]} m")
    inside = sum(round(log["retuned"]["accepted_at_start"]["after"]["30"]["inside_claim"] * log["retuned"]["windows"])
                 for log in logs if log["retuned"]["accepted_at_start"]["windows"])
    stated("accepted windows inside the radius", r"All (\w+) were inside it", (inside,), counts)
    bad = max(logs, key=lambda log: log["retuned"]["fixes_refused"] / log["retuned"]["fixes"])
    stated("unrecovered log: fixes rejected", r"fourth recording still rejected ([\d.]+)% of eligible fixes", (100 * bad["retuned"]["fixes_refused"] / bad["retuned"]["fixes"],), counts,
           note="fourth in the manifest, third in the comparison file")
    stated("unrecovered log: 30 s with GPS", r"Its median at 30 s was ([\d,]+) m even with continuing GPS", (bad["retuned"]["after"]["30"]["uncut_prediction_median_m"],), "one stored figure")
    for label, now, then in (("recordings", retuned, real[SHIPPED]), ("simulator", sim[SIM_RETUNED], sim["as shipped, IMU x10"])):
        add(f"retuning reduced rejections: {label}", "Changing the model reduced rejections in both", [then["fixes_refused"], now["fixes_refused"]], "stored counts",
            "matches" if now["fixes_refused"] < then["fixes_refused"] else "conflict")
    add("simulated tenfold error drifted less", "shorter 30 s distances", [sim[SIM_RETUNED]["after"]["30"]["median_m"], end["median_m"]], "stored pooled figures",
        "matches" if sim[SIM_RETUNED]["after"]["30"]["median_m"] < end["median_m"] else "conflict", note="true for the retuned filter only")
    # Prose about the recordings
    air = [log["reported_airborne_s"] for log in logs]
    gap = max(logs, key=lambda log: log["imu_samples_dropped"])
    stated("reported airborne time", r"(\d+)–(\d+) s reported airborne", (min(air), max(air)), stored)
    stated("missing IMU time and longest interval", r"estimated ([\d.]+)% of IMU integration time missing even though its longest sample interval was only ([\d.]+) ms",
           (100 * gap["imu_samples_dropped"], 1000 * gap["longest_imu_interval_s"]), stored)
    stated("vehicle type", r"All \w+ remaining recordings had MAV type (\d)", (2 if all(log["vehicle_type"] == 2 for log in logs) else -1,), stored)
    for what, said, ok in (("hardware-in-the-loop off", "hardware-in-the-loop disabled in the log", all(log["simulated_hardware"] is False and log["hil_status_logged"] for log in logs)),
                           ("IMU rate", "median IMU rates near 200 Hz", all(abs(log["imu_hz"] - 200) < 1 for log in logs))):
        add(what, said, ok, stored, "matches" if ok and said in doc else "conflict")
    # Selection
    count = lambda status: sum(e["status"] == status for e in entries)
    stated("candidates considered", r"took the first (\w+) distinct vehicle identifiers", (len(entries),), manifest)
    stated("dropped for size", r"(\w+) exceeded the \d+ MB per-file download limit", (count("exceeded 70000000 byte per-file limit"),), manifest)
    stated("dropped for no GPS topic", r"(\w+) more had no vehicle GPS position topic", (count("missing vehicle_gps_position"),), manifest)
    ok = all(165 <= e["duration_s"] <= 300 and e["ver_sw_release"].startswith("v1.16.") for e in entries)
    add("duration and release filter", "release v1.16.x, duration 165–300 s", ok, manifest, "matches" if ok else "conflict")
    ok = sorted(e["sha256"] for e in kept) == sorted(log["sha256"] for log in logs)
    add("recordings identified by checksum", "Source IDs, checksums and exclusions", ok, "both files agree", "matches" if ok else "conflict", note="ties the two files together, not either to a recording")
    # Method
    stated("warm-up", r"reference filter for (\d+) s\.", (int(d["warm_up_s"]),), code)
    stated("endpoint tolerance", r"Require a fix within ([\d.]+) s of", (d["max_offset_s"],), code)
    ok = "WARM_UP = 90.0" in src["code"] and "MAX_OFFSET_S = 0.5" in src["code"] and "if dt > 0.2:" in src["code"] and "AFTER = (5, 10, 20, 30)" in src["code"]
    add("method constants", "90 s, 0.5 s, 200 ms, 30 s", ok, code, "matches" if ok else "conflict")
    stated("simulated routes", r"on (\w+) simulated \d+ s routes", (len(d["simulated_seeds"]),), "stored seed list")
    # Wider than the evidence, or not checkable
    single = lambda x: hashlib.sha256(repr(sorted(x.items())).encode()).hexdigest()[:8]
    add("shared parameters", "All four recordings share the same parameters", f"six noise values, one stored set ({single(d['settings'])})", code, "narrower",
        note="the code compares six noise values and no others")
    add("rerun check", "Published summaries matched within tolerance", "pooled figures only", "pinned rerun script", "narrower", "examples/flight_check.py",
        note="historical, at 6586c0a: per-log figures and log facts are not compared, so 93.3%, 12,302 m, 7.1% and 161–251 s could change unnoticed")
    for what, said in (("retrieval date", "28 December 2026"), ("hardware, mode and no-error filters", "hardware PX4_FMU_V6X, quadrotor"),
                       ("order of the public index", "in index order"), ("licence", "under the CC BY licence")):
        add(what, said, None, "prose only", "not checkable" if said in doc else "conflict")
    # Elsewhere in the repository
    m = re.search(r"we checked against (\w+) real logs? so far", src["readme"])
    if m:
        n = len(logs) + len(src["pilot"]["logs"])
        add("README count of recordings", m.group(0), n, "stored summaries", "matches" if number(m.group(1)) == n else "conflict", "README.md",
            src["readme"][:m.start()].count("\n") + 1, "historical, at 6586c0a: four quadrotor recordings and the earlier surface vehicle" if n == 5 else "")
    stated("status page windows", r"(\w+) usable windows, (\w+) with an accepted fix", (retuned["windows"], accepted["windows"]), counts, "docs/status.md", src["status"])
    return out


def pilot_check(pilot):
    """The older surface-vehicle file: are its rates possible for its window counts?"""
    bad = []
    for group in ("real", "simulated"):
        for name, s in pilot[group].items():
            for second, row in s["after"].items():
                k = round(row["inside_claim"] * s["windows"])
                if abs(k / s["windows"] - row["inside_claim"]) > 0.0005 + 1e-9 or row["median_m"] > row["p90_m"]:
                    bad.append(f"{group} {name} {second}s")
    return {"recordings": len(pilot["logs"]), "windows": pilot["real"][RETUNED]["windows"], "inconsistent": bad,
            "note": "A separate historical result on a surface vehicle. It is not part of the aircraft comparison."}


RANKS = ("Conditional bounds on order statistics. Each row bounds the k-th smallest value in one log, where k is its rank, for one filter, "
         "horizon and metric. The bounds assume the published quantiles and window counts are right, were rounded to 0.01 m, and used linear "
         "interpolation. They are not observed distances and carry no time order. The same rank at another horizon or metric may "
         "belong to a different window.")
LIMITS = ["These are checks on stored summaries. The estimator was not run and no raw recording was opened.",
          "Ranges worked out from the summaries are conditional bounds on ranked values, not distances observed in particular windows.",
          "The reference is the receiver's own fix. Nothing here is independently verified position truth.",
          "GPS was withheld in software. No recording is shown to contain spoofing or interference.",
          "Hardware origin rests on what each log says about itself.",
          "The sample is four recordings chosen for convenience. It supports no claim about a fleet, and none about safety in flight."]


def evaluate(src):
    d = src["comparison"]
    ids = {e["sha256"]: e["log_id"][:8] for e in src["sources"]["logs"] if "sha256" in e}
    rows, checks, boxes = order_statistics(d, ids)
    found = claims(src, checks)
    tally = {s: sum(c["status"] == s for c in found) for s in ("matches", "conflict", "narrower", "not checkable")}
    return {"commit": COMMIT, "claims": found, "claim_counts": tally,
            "pooled_figures": {"checked": len(checks), "disagree": sum(not c["agrees"] for c in checks), "checks": checks},
            "headline": headline(d, ids, boxes), "order_statistics": {"meaning": RANKS, "rows": rows}, "divergence": divergence(d, src, ids),
            "missing": missing(d, src["sources"], rows), "pilot": pilot_check(src["pilot"]), "limits": LIMITS}


def numeric_conflicts(r):
    """Conflicts in the evidence itself. A stale count in the README is reported but is not one of these."""
    return ([c for c in r["claims"] if c["status"] == "conflict" and c["where"].split(":")[0] != "README.md"]
            + [c for c in r["pooled_figures"]["checks"] if not c["agrees"]] + r["pilot"]["inconsistent"])


def judge(src):
    try:
        return evaluate(src)
    except (Impossible, ArithmeticError, LookupError, StopIteration, TypeError, ValueError, AttributeError) as e:
        raise Unusable(f"the evidence does not hold together ({type(e).__name__}: {e})") from e


def gather():
    try:
        files, src = check_inputs(), load()
    except (OSError, ValueError) as e:
        raise Unusable(f"{type(e).__name__}: {e}") from e
    return {"inputs": {"files": files, "tree": TREE, "match_commit": True}, **judge(src)}


# --- rerunning elsewhere

def compare(fresh, pinned_):
    """Every difference between a new flight_check.py output and the pinned one, per-log figures included."""
    def walk(at, new, old):
        if isinstance(old, dict):
            if not isinstance(new, dict) or set(new) != set(old):
                yield f"{at}: fields differ"
                return
            for k in old:
                yield from walk(f"{at} / {k}" if at else k, new[k], old[k])
        elif isinstance(old, list):
            if not isinstance(new, list) or len(new) != len(old):
                yield f"{at}: length differs"
                return
            for i, (a, b) in enumerate(zip(new, old)):
                yield from walk(f"{at}[{i}]", a, b)
        elif isinstance(old, float) and isinstance(new, (int, float)) and not isinstance(new, bool):
            slack = max(0.05, abs(old) * 1e-3) if at.endswith("_m") else 0.001
            if not abs(new - old) <= slack + 1e-12:
                yield f"{at}: {new} against {old}"
        elif new != old or type(new) is not type(old):
            yield f"{at}: {new!r} against {old!r}"

    def keyed(x):
        return {**x, "logs": {log["sha256"]: log for log in x["logs"]}}
    return list(walk("", keyed(fresh), keyed(pinned_)))


def preflight(sources, folder=None):
    """What a rerun needs. Opens only files named after the four published log IDs."""
    have = lambda name: importlib.util.find_spec(name) is not None
    out = [("Python 3.9 or later", sys.version_info >= (3, 9)), ("numpy", have("numpy")), ("pyyaml", have("yaml")), ("pyulog", have("pyulog"))]
    for e in sources["logs"]:
        if e["status"] == "included":
            f = folder / f"{e['log_id']}.ulg" if folder else None
            ok = bool(f and f.is_file() and f.stat().st_size == e["bytes"] and hashlib.sha256(f.read_bytes()).hexdigest() == e["sha256"])
            out.append((f"{e['log_id']}.ulg", ok))
    return out


# --- commands

def show(r):
    c, h = r["claim_counts"], r["headline"]
    lines = [f"Inputs: {r['inputs']['files']} files match commit {r['commit'][:7]}.",
             f"Published statements: {c['matches']} match, {c['conflict']} conflict, {c['narrower']} wider than their evidence, {c['not checkable']} not checkable offline.",
             f"Pooled recorded figures: {r['pooled_figures']['checked'] - r['pooled_figures']['disagree']} of {r['pooled_figures']['checked']} fit the per-log figures."]
    for x in r["claims"]:
        if x["status"] != "matches":
            lines.append(f"  {x['status']}: {x['what']} ({x['where']})" + (f". {x['note']}" if x["note"] else ""))
    for x in r["pooled_figures"]["checks"]:
        if not x["agrees"]:
            lines.append(f"  conflict: {x['filter']} {x['group']} {x['seconds']} s {x['field']}={x['published']}, bounds {x['per_log_bounds']} {x.get('why', '')}")
    if h:
        span = lambda b: f"{b[0]} to {b[1]} m"
        lines += [f"Headline {h['published_median_m']} m is a median of {h['windows']}: the mean of its 5th and 6th smallest values.",
                  "Conditional bounds from the published summaries, not observed distances:",
                  f"  5th smallest: {span(h['fifth_smallest_bounds_m'])}", f"  6th smallest: {span(h['sixth_smallest_bounds_m'])}"]
        lines += [f"  median without {log}: {span(b)}" for log, b in h["median_without_log_bounds_m"].items()]
    lines += ["Not in the evidence:"] + [f"  {m['what']}. {m['detail']}" for m in r["missing"]]
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    v = sub.add_parser("verify", help="check the published figures")
    v.add_argument("--out", type=Path, help="write the full result as JSON")
    v.add_argument("--strict", action="store_true", help="also fail on the stale README count")
    sub.add_parser("report", help="write the visual report").add_argument("--out", type=Path, default=HERE / "report.html")
    sub.add_parser("preflight", help="see whether this machine can rerun the estimator").add_argument("--logs", type=Path)
    sub.add_parser("compare", help="check a fresh flight_check.py output").add_argument("fresh", type=Path)
    a = p.parse_args(argv)
    try:
        if a.command in ("verify", "report"):
            r = gather()
            if a.command == "report":
                if numeric_conflicts(r):
                    print("No report written: the evidence conflicts. Run verify for details.", file=sys.stderr)
                    return 1
                import page
                a.out.write_text(page.render(r), encoding="utf-8")
                print(f"Wrote {a.out}")
            else:
                print(show(r))
                if a.out:
                    a.out.write_text(json.dumps(r, indent=1, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
            return int(bool(numeric_conflicts(r)) or (a.command == "verify" and a.strict and r["claim_counts"]["conflict"] > 0))
        try:
            check_inputs()
            src = load()
        except (OSError, ValueError) as e:
            raise Unusable(f"{type(e).__name__}: {e}") from e
        if a.command == "preflight":
            found = preflight(src["sources"], a.logs)
            print("\n".join(f"{'ready  ' if ok else 'missing'} {what}" for what, ok in found))
            return 0 if all(ok for _, ok in found) else 3
        try:
            found = compare(strict_json(a.fresh.read_text(encoding="utf-8")), src["comparison"])
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise Unusable(f"{a.fresh}: {type(e).__name__}: {e}") from e
        print("\n".join(found) if found else "The fresh result matches the pinned one, per-log figures included.")
        return int(bool(found))
    except Unusable as e:
        print(f"Cannot check: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
