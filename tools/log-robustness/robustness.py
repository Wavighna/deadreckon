#!/usr/bin/env python3
"""Small-sample uncertainty in the published four-recording summary, offline, with the standard library only.

    python3 robustness.py [--data DIR] [--json FILE] [--html FILE]

Exit codes: 0 nothing is inconsistent, 1 something is, 2 the input cannot be used.

A recording is one flight log and is the sampling unit. A window is one 30 s stretch without GPS inside a recording.
METHOD.md explains every calculation. The estimator is never run and no raw log is opened.
"""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import math
import sys
from fractions import Fraction
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE.parents[1] / "docs" / "data"
COMMIT = "6586c0a63dbc9de1da2c0958c5058ec7946d4caa"
PINNED = {"flight-comparison.json": "cf386aa55017d20f8dcd8db298fdd7094ff9d48cc568d0409ef415cfc49604bd",
          "flight-sources.json": "6517cc6e2137aeb1368974b9fc4e2790b67b98b43bc5de033e0b86102f300347"}

SECONDS = ("5", "10", "20", "30")
FILTERS = {"default": ("as_shipped", "as shipped"), "retuned": ("retuned", "with PX4's noise settings")}
GROUPS = ("all", "accepted")
QUANTILES = ((0.5, "median_m"), (0.9, "p90_m"))
WARM_UP_S, WINDOW_S = 90.0, 30
MOST_WINDOWS = 200   # per recording, so that a damaged count cannot exhaust memory
HALF = 0.005 + 1e-9  # published distances are rounded to 0.01 m
SLACK = 1e-6         # allowed before a bound is rounded outwards

LIMITS = [
    "Offline archived summaries only. The estimator and the simulator were not run, and no raw recording was opened.",
    "Four recordings chosen for convenience. Independence between them is assumed, not shown.",
    "Windows inside one recording share a vehicle, sensors and filter state, so they are not independent samples.",
    "Resampling these four recordings describes sensitivity to which of them were drawn. It does not give a population confidence interval, "
    "and cannot show what an unseen recording would do.",
    "Pooled-window bounds are conditional on the published figures. They concern ranks by size, not observed distances or time order.",
    "The reference is the same receiver that feeds the filter, so distances are disagreement with it, not position error.",
    "Nothing here is evidence of safety in flight, of behaviour under real spoofing, or of true position.",
]


class InputError(Exception):
    """The input cannot be used."""


class Impossible(Exception):
    """No values fit the published figures."""


# --- reading

def load(folder):
    return read_snapshot(folder)[0]


def read_snapshot(folder):
    """Hash the exact bytes parsed, even when another process changes the input."""
    def unique(pairs):
        if len(dict(pairs)) != len(pairs):
            raise ValueError("duplicate JSON key")
        return dict(pairs)

    def refuse(token):
        raise ValueError(f"non-finite number {token}")

    out, pinned = [], True
    for name, digest in PINNED.items():
        try:
            raw = (Path(folder) / name).read_bytes()
            pinned &= hashlib.sha256(raw).hexdigest() == digest
            text = raw.decode("utf-8")
            out.append(json.loads(text, object_pairs_hook=unique, parse_constant=refuse))
        except (OSError, ValueError, RecursionError) as e:
            raise InputError(f"{name}: {type(e).__name__}: {e}") from e
    return tuple(out), pinned


def need(value, kind, where):
    if not isinstance(value, kind):
        raise InputError(f"{where}: expected {kind.__name__}, found {type(value).__name__}")
    return value


def count(value, where, most=10 ** 9):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= most:
        raise InputError(f"{where}: expected a whole number from 0 to {most}")
    return value


def number(value, where):
    """A finite number, or None when the figure is absent."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not abs(value) <= 1e12:
        raise InputError(f"{where}: expected a finite number")
    return value


def read_group(part, where):
    after, rows = part.get("after"), {}
    after = {} if after is None else need(after, dict, f"{where} after")
    for s in SECONDS:
        row = after.get(s)
        row = {} if row is None else need(row, dict, f"{where} {s} s")
        rows[s] = {key: number(row.get(key), f"{where} {s} s {key}") for key in ("median_m", "p90_m", "inside_claim")}
    return {"windows": count(part.get("windows"), f"{where} windows", MOST_WINDOWS), "rows": rows}


def read_block(block, where):
    need(block, dict, where)
    fixes = count(block.get("fixes"), f"{where} fixes")
    if not fixes:
        raise InputError(f"{where}: no fixes were offered")
    return {"fixes": fixes, "refused": count(block.get("fixes_refused"), f"{where} fixes_refused"),
            "published_rate": number(block.get("good_fixes_refused"), f"{where} good_fixes_refused"),
            "rejecting": count(block.get("already_coasting"), f"{where} already_coasting"),
            "all": read_group(block, where),
            "accepted": read_group(need(block.get("accepted_at_start"), dict, f"{where} accepted_at_start"), f"{where} accepted")}


def read_pooled(comparison):
    real, out = need(comparison.get("real"), dict, "real"), {}
    for name, (_, key) in FILTERS.items():
        block = out[name] = read_block(real.get(key), f"pooled {name}")
        for group, part in (("all", real[key]), ("accepted", real[key]["accepted_at_start"])):
            listed = need(part.get("windows_per_log"), list, f"pooled {name} {group} windows_per_log")
            block[group]["per_log"] = [count(n, f"pooled {name} windows_per_log") for n in listed]
    return out


def read_recordings(comparison):
    logs = need(comparison.get("logs"), list, "logs")
    if not logs:
        raise InputError("logs: no recordings")
    if len(logs) > 6:
        raise InputError("logs: too many recordings for exhaustive resampling (maximum 6)")
    out = []
    for i, log in enumerate(logs, 1):
        where = f"log {i}"
        sha = need(need(log, dict, where).get("sha256"), str, f"{where} sha256")
        if len(sha) < 8:
            raise InputError(f"{where}: sha256 is too short to identify it")
        software = log.get("software")
        out.append({"sha256": sha, "software": software if software is None else need(software, str, f"{where} software"),
                    "seconds": number(log.get("seconds"), f"{where} seconds"),
                    **{name: read_block(log.get(key), f"{where} {name}") for name, (key, _) in FILTERS.items()}})
    return out


def read_sources(sources):
    out = []
    for i, entry in enumerate(need(sources.get("logs"), list, "source logs"), 1):
        where = f"source {i}"
        need(entry, dict, where)
        sha = entry.get("sha256")
        out.append({"id": need(entry.get("log_id"), str, f"{where} log_id")[:8], "log_id": entry["log_id"],
                    "status": need(entry.get("status"), str, f"{where} status"),
                    "sha256": sha if sha is None else need(sha, str, f"{where} sha256")})
    return out


# --- small-sample arithmetic

def quantile(values, fraction):
    """numpy.percentile's default: linear interpolation between order statistics."""
    v = sorted(values)
    at = fraction * (len(v) - 1)
    k = int(at + 1e-12)
    if at - k < 1e-12 or v[k] == v[k + 1]:
        return v[k]
    return v[k] + (at - k) * (v[k + 1] - v[k])


def resamples(n):
    """Every way to draw n from n with replacement, as (times each was drawn, number of orderings)."""
    out = []
    for draw in itertools.combinations_with_replacement(range(n), n):
        counts = tuple(draw.count(i) for i in range(n))
        ways = math.factorial(n)
        for c in counts:
            ways //= math.factorial(c)
        out.append((counts, ways))
    return out


def range_coverage(n):
    if n < 1:
        raise ValueError("coverage needs at least one unit")
    return 1 - Fraction(2, 2 ** n)


def sign_test(k, n):
    if not 0 <= k <= n:
        raise ValueError("k must lie between 0 and n")
    tail = sum(math.comb(n, i) for i in range(max(k, n - k), n + 1))
    return min(Fraction(1), Fraction(2 * tail, 2 ** n))


def all_inside_lower(k):
    if k < 1:
        raise ValueError("a lower limit needs at least one unit")
    return 0.025 ** (1 / k)


# --- conditional bounds on ranked window values

def rank_bounds(sizes, facts):
    """Conditional bounds on ranked values, from rounded quantiles of groups of windows.

    Entry k of a recording bounds its k-th smallest value, which is not its k-th window in time. A quantile never
    decreases when one value grows, so holding the others at the extreme that the order allows gives a bound that
    cannot exclude the truth. The bounds are safe but not always the tightest possible.
    """
    cap = 1e8 + 1e4 * max([abs(value) for _, _, value in facts], default=0)  # stands for "no upper bound"
    box = {i: [[0.0, cap] for _ in range(n)] for i, n in sizes.items()}

    def at(cells, i, a, side, fraction):
        """The group's quantile with cell i at `a` and the rest as low (side 0) or high (side 1) as allowed."""
        owner, rank, _ = cells[i]
        values = []
        for j, (other, k, b) in enumerate(cells):
            if j == i:
                values.append(a)
            elif other == owner and side == 0 and k > rank:
                values.append(max(b[0], a))
            elif other == owner and side == 1 and k < rank:
                values.append(min(b[1], a))
            else:
                values.append(b[side])
        return quantile(values, fraction)

    def edge(allowed, inside, outside):
        """The furthest point from `inside` towards `outside` that is still allowed."""
        for _ in range(90):
            mid = (inside + outside) / 2
            inside, outside = (mid, outside) if allowed(mid) else (inside, mid)
        return outside

    def apply(ids, fraction, value):
        cells = [(i, rank, b) for i in ids for rank, b in enumerate(box[i])]
        for c, (_, _, b) in enumerate(cells):
            def under(a):
                return at(cells, c, a, 0, fraction) <= value + HALF

            def over(a):
                return at(cells, c, a, 1, fraction) >= value - HALF
            if not under(b[0]) or not over(b[1]):
                raise Impossible(f"nothing fits {value} at quantile {fraction} over {len(cells)} windows")
            if not under(b[1]):
                b[1] = edge(under, b[0], b[1])
            if not over(b[0]):
                b[0] = edge(over, b[1], b[0])

    def keep_order():
        for row in box.values():
            for a, b in zip(row, row[1:]):
                b[0] = max(a[0], b[0])
            for a, b in zip(row[::-1], row[-2::-1]):
                b[1] = min(a[1], b[1])
            if any(low > high + SLACK for low, high in row):
                raise Impossible("the bounds cross")

    for _ in range(100):
        before = [x for row in box.values() for b in row for x in b]
        for fact in facts:
            apply(*fact)
        keep_order()
        if all(abs(x - y) < SLACK for x, y in zip(before, (x for row in box.values() for b in row for x in b))):
            break
    return {i: [[low, math.inf if high >= cap / 2 else high] for low, high in row] for i, row in box.items()}


def outward(low, high):
    """Rounded outwards to 0.01 m. No upper bound becomes None."""
    return [round(math.floor((low + SLACK) * 100) / 100, 2),
            None if math.isinf(high) else round(math.ceil((high - SLACK) * 100) / 100, 2)]


# --- checks

def flag(flags, kind, where, detail):
    flags.append({"kind": kind, "where": where, "detail": detail})


def identify(recs, entries, flags):
    """Give each recording an ID and report whether the two files describe the same set."""
    names = {}
    for e in entries:
        if e["sha256"]:
            names.setdefault(e["sha256"], e["id"])
    used = set()
    for r in recs:
        base = label = names.get(r["sha256"], r["sha256"][:8])
        copy = 1
        while label in used:
            copy += 1
            label = f"{base}#{copy}"
        used.add(label)
        r["id"] = label

    here = [r["sha256"] for r in recs]
    kept = [e for e in entries if e["status"] == "included"]
    there = [e["sha256"] for e in kept]
    for r in recs:
        if r["sha256"] not in there:
            flag(flags, "inconsistent", r["id"], "This recording is not listed as included in flight-sources.json.")
    for e in kept:
        if e["sha256"] not in here:
            flag(flags, "inconsistent", e["id"], "Listed as included in flight-sources.json but not in flight-comparison.json.")
    for what, values in (("flight-comparison.json", here), ("flight-sources.json", there),
                         ("flight-sources.json", [e["log_id"] for e in entries])):
        if len(set(values)) != len(values):
            flag(flags, "inconsistent", what, "A recording appears twice.")
    if [s for s in here if s in there] != [s for s in there if s in here]:
        flag(flags, "caution", "recording order", "The two files list the recordings in different orders. Match them by SHA-256, not by position.")
    dropped = {}
    for e in entries:
        if e["status"] != "included":
            dropped.setdefault(e["status"], []).append(e["id"])
    if dropped:
        reasons = "; ".join(f"{why}: {', '.join(ids)}" for why, ids in dropped.items())
        flag(flags, "missing", "excluded candidates",
             f"{len(entries) - len(kept)} of {len(entries)} candidate recordings were excluded before analysis. {reasons}.")


def inside_count(row, windows):
    """Windows inside the reported radius, or None when the fraction is absent or not a whole count."""
    share = row["inside_claim"]
    if share is None:
        return None
    k = round(share * windows)
    return k if 0 <= k <= windows and abs(k / windows - share) <= 0.0005 + 1e-9 else None


def check_figures(who, name, block, flags):
    """The checks that need one recording's figures, or the pooled ones, and nothing else."""
    where, rate = f"{who}, {name}", block["refused"] / block["fixes"]
    if block["published_rate"] is None:
        flag(flags, "missing", where, "No published rejection rate to check.")
    elif block["refused"] > block["fixes"] or abs(block["published_rate"] - rate) > 0.00005 + 1e-9:
        flag(flags, "inconsistent", where, f"Published rejection rate {block['published_rate']}, but {block['refused']} of {block['fixes']} fixes were refused.")
    windows, accepted = block["all"]["windows"], block["accepted"]["windows"]
    if accepted != windows - block["rejecting"]:
        flag(flags, "inconsistent", where, f"{accepted} accepted windows, but {windows} windows less {block['rejecting']} already rejecting.")
    for group in GROUPS:
        part = block[group]
        if not part["windows"]:
            continue
        for s, row in part["rows"].items():
            at = f"{where}, {group}, {s} s"
            absent = [key for key, value in row.items() if value is None]
            if absent:
                flag(flags, "missing", at, f"No {', '.join(absent)}. Results that need it are null.")
            if None not in (row["median_m"], row["p90_m"]) and row["median_m"] > row["p90_m"]:
                flag(flags, "inconsistent", at, f"Median {row['median_m']} m exceeds the 90th percentile {row['p90_m']} m.")
            if row["inside_claim"] is not None and inside_count(row, part["windows"]) is None:
                flag(flags, "inconsistent", at, f"Inside fraction {row['inside_claim']} is not a whole count of {part['windows']} windows.")


def check_counts(recs, pooled, flags):
    for name, whole in pooled.items():
        blocks = [r[name] for r in recs]
        pairs = [("offered fixes", whole["fixes"], sum(b["fixes"] for b in blocks)),
                 ("refused fixes", whole["refused"], sum(b["refused"] for b in blocks)),
                 ("windows already rejecting", whole["rejecting"], sum(b["rejecting"] for b in blocks))]
        for group in GROUPS:
            each = [b[group]["windows"] for b in blocks]
            pairs += [(f"{group} windows", whole[group]["windows"], sum(each)),
                      (f"{group} windows_per_log", whole[group]["per_log"], each)]
        for what, said, found in pairs:
            if said != found:
                flag(flags, "inconsistent", f"pooled, {name}", f"Pooled {what} {said}, but the recordings give {found}.")
    for r in recs:
        for what, a, b in (("offered fixes", r["default"]["fixes"], r["retuned"]["fixes"]),
                           ("windows", r["default"]["all"]["windows"], r["retuned"]["all"]["windows"])):
            if a != b:
                flag(flags, "inconsistent", r["id"], f"The two filters report different {what}: {a} and {b}.")


def check_coverage(recs, warm_up, flags):
    """What the summary leaves out, and what makes the recordings unequal or alike."""
    for name in FILTERS:
        for group in GROUPS:
            empty = [r["id"] for r in recs if not r[name][group]["windows"]]
            if len(empty) == len(recs):
                flag(flags, "missing", f"{name}, {group}", "No recording has windows in this group, so it has no distance results.")
                continue
            for i in empty:
                flag(flags, "missing", f"{i}, {name}, {group}", "This recording has no windows in this group, so the group's distances leave it out.")
    flag(flags, "missing", "window rows", "No window rows are published. Pooled medians of a subset of recordings can only be bounded.")
    for r in recs:
        windows = r["retuned"]["all"]["windows"]
        if r["seconds"] is None:
            flag(flags, "missing", r["id"], "No recording length, so its possible windows cannot be counted.")
            continue
        slots = math.floor((r["seconds"] - warm_up) / WINDOW_S)
        if slots > windows:
            flag(flags, "missing", r["id"], f"{slots} whole {WINDOW_S} s slots follow the {warm_up:g} s warm-up, but {windows} windows are reported. The summary does not say why.")
    fixes = sum(r["retuned"]["fixes"] for r in recs)
    for r in recs:
        share = r["retuned"]["fixes"] / fixes
        if share > 0.4:
            flag(flags, "caution", r["id"], f"This recording supplies {share:.1%} of all offered fixes, so it dominates pooled rates.")
    firmware = {}
    for r in recs:
        if r["software"]:
            firmware.setdefault(r["software"], []).append(r["id"])
    for version, ids in firmware.items():
        if len(ids) > 1:
            flag(flags, "caution", ", ".join(ids), f"These recordings share firmware {version[:8]}, so they may be less independent.")


# --- results

def facts(ids, row):
    return [(ids, fraction, row[key]) for fraction, key in QUANTILES if row[key] is not None]


def check_pooled_figures(recs, whole, name, group, s, flags):
    """Can each published pooled figure come from the recordings' own figures? False if those alone are impossible."""
    box, where = {}, f"{name}, {group}, {s} s"
    for r in recs:
        part = r[name][group]
        if part["windows"]:
            try:
                box.update(rank_bounds({r["id"]: part["windows"]}, facts((r["id"],), part["rows"][s])))
            except Impossible as e:
                flag(flags, "inconsistent", f"{r['id']}, {where}", f"No windows could give this median and 90th percentile: {e}.")
                return False
    cells = [b for row in box.values() for b in row]
    for _, fraction, value in facts((), whole[group]["rows"][s]) if cells else ():
        low, high = (quantile([b[side] for b in cells], fraction) for side in (0, 1))
        if not low - HALF <= value <= high + HALF:
            flag(flags, "inconsistent", f"pooled, {where}",
                 f"Published quantile {fraction} is {value} m, but the recordings allow {outward(low, high)} m.")
    return True


def window_boxes(recs, whole, name, s, flags):
    """Rank bounds from all published figures for one filter and horizon, as {group: bounds or None}."""
    sound = [check_pooled_figures(recs, whole, name, group, s, flags) for group in GROUPS]
    nothing = dict.fromkeys(GROUPS)
    if not all(sound):
        return nothing
    members = [r for r in recs if r[name]["all"]["windows"]]
    if not members:
        return nothing
    kept = [r for r in members if r[name]["accepted"]["windows"]]
    partial = any(r[name]["accepted"]["windows"] != r[name]["all"]["windows"] for r in kept)
    known = [f for r in members for f in facts((r["id"],), r[name]["all"]["rows"][s])]
    known += facts(tuple(r["id"] for r in members), whole["all"]["rows"][s])
    if partial:
        flag(flags, "missing", f"{name}, accepted, {s} s", "A recording was only partly accepted and the summary does not say which windows, so accepted bounds are null.")
    elif kept:
        known += [f for r in kept for f in facts((r["id"],), r[name]["accepted"]["rows"][s])]
        known += facts(tuple(r["id"] for r in kept), whole["accepted"]["rows"][s])
    try:
        box = rank_bounds({r["id"]: r[name]["all"]["windows"] for r in members}, list(dict.fromkeys(known)))
    except Impossible as e:
        flag(flags, "inconsistent", f"{name}, {s} s", f"The published figures cannot all hold together, so bounds are null: {e}.")
        return nothing
    return {"all": box, "accepted": None if partial else box}


def recording_median(rows, counts):
    """Median of the recording medians, each repeated as often as it was drawn."""
    values = [rows[i]["median_m"] for i, n in counts.items() for _ in range(n)]
    # The tiny addition makes an exact half centimetre round up, as by hand, whatever its binary form.
    return None if not values or None in values else round(quantile(values, 0.5) + 1e-9, 2)


def window_median_bounds(rows, box, counts):
    """Conditional bounds on the median over all windows of the drawn recordings."""
    drawn = [i for i, n in counts.items() for _ in range(n)]
    if box is None or not drawn or any(rows[i][key] is None for i in drawn for _, key in QUANTILES):
        return None
    cells = [b for i in drawn for b in box[i]]
    return outward(*(quantile([b[side] for b in cells], 0.5) for side in (0, 1)))


def subsets(ids):
    """{id: counts that leave it out}."""
    return {i: {j: int(j != i) for j in ids} for i in ids}


def leave_out_distance(rows, box, published):
    medians = [row["median_m"] for row in rows.values()]
    return {"recordings": list(rows), "published_pooled_median_m": published,
            "pooled_window_median_bounds_m": {i: window_median_bounds(rows, box, c) for i, c in subsets(rows).items()},
            "recording_median_m": {"all": recording_median(rows, dict.fromkeys(rows, 1)),
                                   "without": {i: recording_median(rows, c) for i, c in subsets(rows).items()}},
            "recording_range_m": None if None in medians else [min(medians), max(medians)]}


def resample_distance(rows, box):
    draws = []
    for drawn, ways in resamples(len(rows)):
        counts = dict(zip(rows, drawn))
        draws.append({"counts": counts, "ways": ways, "recording_median_m": recording_median(rows, counts),
                      "pooled_window_median_bounds_m": window_median_bounds(rows, box, counts)})
    totals = {}
    for d in draws:
        totals[d["recording_median_m"]] = totals.get(d["recording_median_m"], 0) + d["ways"]
    spread = None if None in totals else [{"value_m": v, "ways": totals[v]} for v in sorted(totals)]
    return {"outcomes": len(rows) ** len(rows), "draws": draws, "recording_median_distribution": spread}


def distances(recs, pooled, flags):
    """Leave-one-out and resampling results, each as {filter: {group: {seconds: result}}}."""
    left, drawn = {}, {}
    for name, whole in pooled.items():
        boxes = {s: window_boxes(recs, whole, name, s, flags) for s in SECONDS}
        left[name], drawn[name] = {}, {}
        for group in GROUPS:
            members = [r for r in recs if r[name][group]["windows"]]
            if not members:
                continue
            left[name][group], drawn[name][group] = {}, {}
            for s in SECONDS:
                rows, box = {r["id"]: r[name][group]["rows"][s] for r in members}, boxes[s][group]
                left[name][group][s] = leave_out_distance(rows, box, whole[group]["rows"][s]["median_m"])
                drawn[name][group][s] = resample_distance(rows, box)
                known = whole["accepted"]["rows"][s]["median_m"] if whole["accepted"]["windows"] else None
                for i in rows if group == "all" and known is not None else ():
                    if all(r[name]["accepted"]["windows"] == (0 if r["id"] == i else r[name]["all"]["windows"]) for r in recs):
                        # What is left is exactly the accepted windows, and their median is published.
                        left[name][group][s]["pooled_window_median_bounds_m"][i] = outward(known - HALF, known + HALF)
    return left, drawn


def rejection(recs, name, counts):
    drawn = [r[name] for r in recs for _ in range(counts[r["id"]])]
    if not drawn:
        return None
    refused, fixes = sum(b["refused"] for b in drawn), sum(b["fixes"] for b in drawn)
    return {"refused": refused, "fixes": fixes, "pooled_rate": round(refused / fixes, 6),
            "mean_rate": round(sum(b["refused"] / b["fixes"] for b in drawn) / len(drawn), 6)}


def leave_out_rejection(recs, name):
    ids = [r["id"] for r in recs]
    return {"all": rejection(recs, name, dict.fromkeys(ids, 1)),
            "without": {i: rejection(recs, name, c) for i, c in subsets(ids).items()}}


def resample_rejection(recs, name):
    draws = []
    for drawn, ways in resamples(len(recs)):
        counts = {r["id"]: n for r, n in zip(recs, drawn)}
        found = rejection(recs, name, counts)
        draws.append({"counts": counts, "ways": ways, "pooled_rate": found["pooled_rate"], "mean_rate": found["mean_rate"]})
    return {"outcomes": len(recs) ** len(recs), "draws": draws}


def describe(recs):
    fixes, windows = (sum(f(r["retuned"]) for r in recs) for f in (lambda b: b["fixes"], lambda b: b["all"]["windows"]))
    out = []
    for r in recs:
        b = r["retuned"]
        out.append({"id": r["id"], "windows": b["all"]["windows"], "accepted_windows": b["accepted"]["windows"], "fixes": b["fixes"],
                    "fix_share": round(b["fixes"] / fixes, 6), "window_share": round(b["all"]["windows"] / windows, 6) if windows else None,
                    "software": r["software"],
                    "rejection": {n: {"refused": r[n]["refused"], "rate": round(r[n]["refused"] / r[n]["fixes"], 6)} for n in FILTERS},
                    "distance": {n: {s: {key: r[n]["all"]["rows"][s][key] for _, key in QUANTILES} for s in SECONDS} for n in FILTERS}})
    return out


def sizes_of(recs):
    out = {}
    for group in GROUPS:
        windows = [r["retuned"][group]["windows"] for r in recs]
        out[group] = {"recordings": sum(n > 0 for n in windows), "windows": sum(windows)}
    return out


def inside_radius(recs):
    parts = [r["retuned"]["accepted"] for r in recs if r["retuned"]["accepted"]["windows"]]
    counts = [inside_count(p["rows"]["30"], p["windows"]) for p in parts]

    def limit(inside, of):
        return {"inside": inside, "of": of, "lower": round(all_inside_lower(of), 6) if of and inside == of else None}
    known = None not in counts
    return {"seconds": 30, "windows": limit(sum(counts) if known else None, sum(p["windows"] for p in parts)),
            "recordings": limit(sum(k == p["windows"] for k, p in zip(counts, parts)) if known else None, len(parts))}


def small_sample(recs):
    def coverage(n):
        return round(float(range_coverage(n)), 6) if n else None
    out = {group: {**size, "coverage_by_recordings": coverage(size["recordings"]),
                   "coverage_if_windows_were_independent": coverage(size["windows"])} for group, size in sizes_of(recs).items()}
    out["recordings_needed_for_95_percent"] = next(n for n in itertools.count(1) if range_coverage(n) >= Fraction(95, 100))
    out["all_inside_radius"] = inside_radius(recs)
    return out


def paired(recs):
    def compare(pairs):
        if any(None in p for p in pairs):
            return {"lower_after_retuning": None, "of": None, "p_two_sided": None}
        lower, of = sum(b < a for a, b in pairs), sum(a != b for a, b in pairs)
        return {"lower_after_retuning": lower, "of": of, "p_two_sided": round(float(sign_test(lower, of)), 6)}

    rates = [tuple(Fraction(r[n]["refused"], r[n]["fixes"]) for n in FILTERS) for r in recs]
    out = {"rejection": compare(rates), "distance": {}}
    for s in SECONDS:
        pairs = {r["id"]: tuple(r[n]["all"]["rows"][s]["median_m"] for n in FILTERS) for r in recs if r["retuned"]["all"]["windows"]}
        found = compare(pairs.values())
        found["higher"] = None if found["of"] is None else [i for i, (a, b) in pairs.items() if b > a]
        out["distance"][s] = found
    return out


def analyse(comparison, sources, pinned=True):
    need(comparison, dict, "flight-comparison.json")
    need(sources, dict, "flight-sources.json")
    recs, pooled, entries = read_recordings(comparison), read_pooled(comparison), read_sources(sources)
    warm_up = number(comparison.get("warm_up_s"), "warm_up_s")
    flags = []
    if not pinned:
        flag(flags, "inconsistent", "input files", f"These are not the archived files from commit {COMMIT[:7]}.")
    identify(recs, entries, flags)
    for name in FILTERS:
        for who, block in [(r["id"], r[name]) for r in recs] + [("pooled", pooled[name])]:
            check_figures(who, name, block, flags)
    check_counts(recs, pooled, flags)
    check_coverage(recs, WARM_UP_S if warm_up is None else warm_up, flags)
    left, drawn = distances(recs, pooled, flags)
    return {"source": {"commit": COMMIT, "pinned": bool(pinned)}, "units": sizes_of(recs), "recordings": describe(recs),
            "leave_one_out": {"rejection": {n: leave_out_rejection(recs, n) for n in FILTERS}, "distance": left},
            "resampling": {"rejection": {n: resample_rejection(recs, n) for n in FILTERS}, "distance": drawn},
            "small_sample": small_sample(recs), "paired": paired(recs), "flags": flags, "limits": list(LIMITS)}


# --- command

def metres(value):
    if isinstance(value, list):
        low, high = value
        return f"{low:,.2f} m or more" if high is None else f"{low:,.2f} to {high:,.2f} m"
    return "not available" if value is None else f"{value:,.2f} m"


def summary_rejection(result):
    found = result["leave_one_out"]["rejection"]["retuned"]
    whole = found["all"]
    lines = [f"Fixes refused, retuned filter: {whole['pooled_rate']:.1%} with every fix equal, {whole['mean_rate']:.1%} with every recording equal."]
    parts = [f"{i} {x['pooled_rate']:.1%}" for i, x in found["without"].items() if x]
    if parts:
        lines.append("  Every fix equal, leaving out one recording: " + ", ".join(parts) + ".")
    return lines


def summary_distance(result):
    left = result["leave_one_out"]["distance"]["retuned"].get("accepted")
    if not left:
        return ["No accepted windows with the retuned filter, so no accepted distances."]
    cell, drawn = left["30"], result["resampling"]["distance"]["retuned"]["accepted"]["30"]
    size = result["units"]["accepted"]
    lines = [f"Distance from the withheld fix after 30 s, retuned filter, {size['windows']} accepted windows from {size['recordings']} recordings:",
             f"  Published median over windows: {metres(cell['published_pooled_median_m'])}. Recording medians: {metres(cell['recording_range_m'])}.",
             "  Median over windows without one recording (conditional bounds, not observed distances):"]
    lines += [f"    without {i}: {metres(b)}" for i, b in cell["pooled_window_median_bounds_m"].items()]
    spread = cell["recording_range_m"] and drawn["recording_median_distribution"]
    if spread:
        lines.append(f"  Redrawing recordings, all {drawn['outcomes']} equally likely draws: the median recording runs from "
                     f"{spread[0]['value_m']} m ({spread[0]['ways']} draws) to {spread[-1]['value_m']} m ({spread[-1]['ways']} draws).")
        lines.append("  That is sensitivity to which of these recordings were drawn. It does not give a population confidence interval.")
    return lines


def summary(result):
    units, small, pair = result["units"], result["small_sample"], result["paired"]
    lines = [f"Input: {'the archived files' if result['source']['pinned'] else 'NOT the archived files'} from commit {COMMIT[:7]}.",
             f"Sample: {units['all']['recordings']} recordings holding {units['all']['windows']} windows. The recording is the sampling unit."]
    lines += summary_rejection(result) + summary_distance(result)
    cover = small["all"]["coverage_by_recordings"]
    if cover is not None:
        lines.append(f"If recordings were independent draws from one population, the range of {units['all']['recordings']} recording medians would hold its median with probability {cover:.1%}. "
                     f"Reaching 95% takes {small['recordings_needed_for_95_percent']} recordings.")
    lines.append(f"Retuning lowered the refusal rate in {pair['rejection']['lower_after_retuning']} of {pair['rejection']['of']} recordings "
                 f"(two-sided p = {pair['rejection']['p_two_sided']}).")
    end = pair["distance"]["30"]
    if end["of"]:
        lines.append(f"It lowered the 30 s recording median in {end['lower_after_retuning']} of {end['of']} (p = {end['p_two_sided']}). Higher in: {', '.join(end['higher']) or 'none'}.")
    radius = small["all_inside_radius"]
    for unit in ("windows", "recordings"):
        x = radius[unit]
        if x["lower"] is not None:
            lines.append(f"All {x['of']} accepted {unit} stayed inside the reported radius at 30 s. Lower limit if {unit} were independent: {x['lower']:.1%}.")
    bad = [f for f in result["flags"] if f["kind"] == "inconsistent"]
    tally = ", ".join(f"{sum(f['kind'] == k for f in result['flags'])} {k}" for k in ("inconsistent", "missing", "caution"))
    lines.append(f"Flags: {tally}.")
    lines += [f"  inconsistent: {f['where']}. {f['detail']}" for f in bad[:5]]
    if len(bad) > 5:
        lines.append(f"  and {len(bad) - 5} more inconsistent flags, listed by --json.")
    lines.append("This is arithmetic on archived summaries. It is not evidence of safety in flight.")
    return "\n".join(lines)


def validate_targets(folder, outputs):
    """Disallow output collisions, including symlinks and hard links."""
    reserved = [root / name for root in (DATA, folder) for name in PINNED]
    for path in outputs:
        if path is None:
            continue
        for other in reserved:
            if path.resolve() == other.resolve() or (path.exists() and other.exists() and path.samefile(other)):
                raise InputError("input and output paths must be distinct")
        reserved.append(path)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data", type=Path, default=DATA, help="folder with the two archived JSON files")
    p.add_argument("--json", type=Path, help="write the full result as JSON")
    p.add_argument("--html", type=Path, help="write the dashboard, if nothing is inconsistent")
    a = p.parse_args(argv)
    try:
        validate_targets(a.data, (a.json, a.html))
        (comparison, sources), pinned = read_snapshot(a.data)
        result = analyse(comparison, sources, pinned)
        code = int(any(f["kind"] == "inconsistent" for f in result["flags"]))
        if a.json:
            a.json.write_text(json.dumps(result, indent=1, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
        print(summary(result))
        if a.html and code:
            print("No HTML written, because the input is inconsistent.", file=sys.stderr)
        elif a.html:
            import dashboard
            a.html.write_text(dashboard.render(result), encoding="utf-8")
    except (InputError, OSError, ImportError) as e:
        print(f"Cannot continue: {' '.join(str(e).split())}", file=sys.stderr)
        return 2
    return code


if __name__ == "__main__":
    raise SystemExit(main())
