"""Audit the published recorded-sensor summary for internal consistency. Standard library only, no deadreckon import.

    python3 examples/check_flight_summary.py          audit the published files
    python3 examples/check_flight_summary.py --check  also require altered in-memory copies to fail

This cannot confirm the measurements: that needs the raw logs and examples/flight_check.py. See docs/reality-check.md.
"""
from __future__ import annotations

import argparse
import ast
import copy
import json
import math
import re
import struct
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECONDS = ("5", "10", "20", "30")
METRES = ("median_m", "p90_m", "uncut_prediction_median_m", "median_claimed_95_m")
AFTER_KEYS = set(METRES) | {"max_time_offset_s", "inside_claim"}
HALF = 0.005 + 1e-9  # published distances are rounded to 0.01 m
SHIPPED, RETUNED = "as shipped", "with PX4's noise settings"
PER_LOG = {SHIPPED: "as_shipped", RETUNED: "retuned"}
ROWS = {"Recorded, default": ("real", SHIPPED),
        "Recorded, retuned": ("real", RETUNED),
        "Simulated, default IMU": ("simulated", "as shipped, IMU x1"),
        "Simulated, IMU ×10": ("simulated", "as shipped, IMU x10"),
        "Simulated, retuned, IMU ×10": ("simulated", "with PX4's noise settings, IMU x10")}
WORDS = dict(zip("one two three four five six seven eight nine ten".split(), range(1, 11)))


def number(text):
    text = text.lower()
    return WORDS[text] if text in WORDS else float(text.replace(",", ""))


def strict_json(text):
    def unique(pairs):
        if len({k for k, _ in pairs}) != len(pairs):
            raise ValueError("duplicate JSON key")
        return dict(pairs)

    def refuse(token):
        raise ValueError(f"non-finite JSON number {token}")
    return json.loads(text, object_pairs_hook=unique, parse_constant=refuse)


def load():
    def text(name):
        return (ROOT / name).read_text(encoding="utf-8")
    return {"comparison": strict_json(text("docs/data/flight-comparison.json")),
            "sources": strict_json(text("docs/data/flight-sources.json")),
            "report": text("docs/reality-check.md"),
            "real": text("deadreckon/bench/real.py"),
            "flight_check": text("examples/flight_check.py")}


def order_bounds(n, median, p90=None):
    """Bounds on the n sorted non-negative values behind a median and a linearly interpolated 90th percentile."""
    mid = (n - 1) / 2
    high = math.inf
    if p90 is not None:
        k = int(0.9 * (n - 1))
        part = 0.9 * (n - 1) - k
        if n == 2:
            half_gap = (p90 - median) / 0.8
            return [(max(0.0, median - half_gap - 0.02), median - half_gap + 0.02),
                    (median + half_gap - 0.02, median + half_gap + 0.02)]
        if part > 0 and k == n - 2:
            high = (p90 - (1 - part) * median) / part + 0.02
    out = []
    for i in range(n):
        if i < mid:
            low, top = 0.0, median + HALF
        elif i == mid:
            low, top = median - HALF, median + HALF
        else:
            low, top = median - HALF, high
            if n == 2:
                top = 2 * (median + HALF)
            if p90 is not None and i == n - 1:
                low = max(low, p90 - HALF)
            elif p90 is not None and i <= 0.9 * (n - 1):
                top = min(top, p90 + HALF)
        out.append((max(0.0, low), top))
    return out


def quantile(values, fraction):
    values = sorted(values)
    at = fraction * (len(values) - 1)
    k = int(at)
    above = values[min(k + 1, len(values) - 1)]
    return values[k] if at == k else values[k] + (at - k) * (above - values[k])


def constants(source):
    out = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            try:
                out[node.targets[0].id] = ast.literal_eval(node.value)
            except ValueError:
                pass
    return out


def is_count(x):
    return isinstance(x, int) and not isinstance(x, bool) and x >= 0


def audit(files, results):
    """Append (check name, passed, detail) to results for every check."""
    data, sources, report = files["comparison"], files["sources"], files["report"]

    def check(name, ok, detail=""):
        results.append((name, bool(ok), detail))

    def same(name, got, wanted):
        check(name, got == wanted, f"got {got!r}, expected {wanted!r}")

    def stated(name, pattern, *wanted):
        """Every number a sentence of the report states, compared at its printed precision."""
        found = re.findall(pattern, report)
        if len(found) != 1:
            return check(name, False, f"expected the statement once, found {len(found)}")
        groups = found[0] if isinstance(found[0], tuple) else (found[0],)
        for text, value in zip(groups, wanted):
            places = len(text.partition(".")[2])
            slack = 0 if isinstance(value, int) else 0.5 * 10 ** -places + HALF
            check(name, abs(number(text) - value) <= slack + 1e-9, f"report says {text}, evidence gives {value}")

    # --- every summary block
    def block(where, s, logs):
        for key in ("windows", "fixes", "fixes_refused", "already_coasting"):
            check("counts", is_count(s[key]), f"{where} {key}={s[key]!r}")
        accepted = s["accepted_at_start"]
        for name, part in (("all", s), ("accepted", accepted)):
            per = part["windows_per_log"]
            check("window totals", len(per) == logs and all(map(is_count, per)) and sum(per) == part["windows"],
                  f"{where} {name}: {per} against {part['windows']}")
            same("horizons", tuple(part["after"]), SECONDS if part["windows"] else ())
            for second, row in part["after"].items():
                at = f"{where} {name} {second}s"
                same("units", set(row), AFTER_KEYS)
                check("ranges", all(math.isfinite(v) and v >= 0 for v in row.values()), at)
                check("ranges", row["median_m"] <= row["p90_m"], f"{at}: median above p90")
                check("time offsets", row["max_time_offset_s"] <= data["max_offset_s"], at)
                inside = round(row["inside_claim"] * part["windows"])
                check("inside fraction", inside <= part["windows"]
                      and abs(inside / part["windows"] - row["inside_claim"]) <= 0.0005 + 1e-9,
                      f"{at}: {row['inside_claim']} is not a count over {part['windows']}")
        same("accepted subset", accepted["windows"], s["windows"] - s["already_coasting"])
        check("accepted subset", all(a <= b for a, b in zip(accepted["windows_per_log"], s["windows_per_log"])), where)
        if accepted["windows"] == s["windows"]:
            same("accepted subset", accepted["after"], s["after"])
        elif accepted["windows"]:
            for second in SECONDS:
                n = [round(p["after"][second]["inside_claim"] * p["windows"]) for p in (s, accepted)]
                check("accepted subset", 0 <= n[0] - n[1] <= s["already_coasting"], f"{where} {second}s inside counts {n}")
                check("accepted subset", accepted["after"][second]["max_time_offset_s"]
                      <= s["after"][second]["max_time_offset_s"], f"{where} {second}s offset")
        check("rejection rate", 0 < s["fixes"] and s["fixes_refused"] <= s["fixes"]
              and abs(s["fixes_refused"] / s["fixes"] - s["good_fixes_refused"]) <= 0.00005 + 1e-9,
              f"{where}: {s['fixes_refused']}/{s['fixes']} against {s['good_fixes_refused']}")

    logs = data["logs"]
    same("groups", {(g, n) for g in ("real", "simulated") for n in data[g]}, set(ROWS.values()))
    for name, s in data["real"].items():
        block(f"real {name}", s, len(logs))
    for name, s in data["simulated"].items():
        block(f"simulated {name}", s, len(data["simulated_seeds"]))
    for log in logs:
        for key in PER_LOG.values():
            block(f"{log['sha256'][:8]} {key}", log[key], 1)

    # --- pooled recorded figures against the per-log figures
    for name, key in PER_LOG.items():
        pooled, parts = data["real"][name], [log[key] for log in logs]
        for field in ("windows", "fixes", "fixes_refused", "already_coasting"):
            same("pooled counts", pooled[field], sum(p[field] for p in parts))
        for get in (lambda s: s, lambda s: s["accepted_at_start"]):
            whole, each = get(pooled), [get(p) for p in parts]
            same("pooled counts", whole["windows_per_log"], [p["windows"] for p in each])
            each = [p for p in each if p["windows"]]
            for second, row in whole["after"].items():
                rows = [(p["windows"], p["after"][second]) for p in each]
                at = f"{name} {whole['windows']} windows {second}s"
                same("pooled offsets", row["max_time_offset_s"], max(r["max_time_offset_s"] for _, r in rows))
                same("pooled inside", round(row["inside_claim"] * whole["windows"]),
                     sum(round(r["inside_claim"] * n) for n, r in rows))
                for metric in ("median_m", "uncut_prediction_median_m", "median_claimed_95_m"):
                    has_p90 = metric == "median_m"
                    pairs = [b for n, r in rows for b in order_bounds(n, r[metric], r["p90_m"] if has_p90 else None)]
                    targets = [(0.5, metric)] + ([(0.9, "p90_m")] if has_p90 else [])
                    for fraction, target in targets:
                        low, high = (quantile([b[i] for b in pairs], fraction) for i in (0, 1))
                        check("pooled quantile bounds", low - HALF <= row[target] <= high + HALF,
                              f"{at} {target}={row[target]} outside [{low:.2f}, {high:.2f}]")

    # --- sources
    entries = sources["logs"]
    included = [e for e in entries if e["status"] == "included"]
    missing = [e for e in entries if e["status"] == "missing vehicle_gps_position"]
    large = [e for e in entries if e["status"] == "exceeded 70000000 byte per-file limit"]
    same("source identity", len(included) + len(missing) + len(large), len(entries))
    same("source identity", len({e["log_id"] for e in entries}), len(entries))
    same("source identity", len({e.get("sha256", e["log_id"]) for e in entries}), len(entries))
    same("source identity", sorted(log["sha256"] for log in logs), sorted(e["sha256"] for e in included))
    for e in entries:
        same("source identity", str(uuid.UUID(e["log_id"])), e["log_id"])
        check("source selection", 165 <= e["duration_s"] <= 300 and e["ver_sw_release"].startswith("v1.16."), e["log_id"])
        check("source selection", e["log_date"] <= "2026-12-28", e["log_id"])
        if e in large:
            check("source sizes", "sha256" not in e and "bytes" not in e, e["log_id"])
        else:
            check("source identity", re.fullmatch("[0-9a-f]{64}", e["sha256"]), e["log_id"])
            check("source sizes", is_count(e["bytes"]) and 0 < e["bytes"] <= 70_000_000, e["log_id"])
    dates = [e["log_date"] for e in entries]
    same("source selection", dates, sorted(dates, reverse=True))
    by_hash = {e["sha256"]: e for e in included}
    pairs = {(by_hash[log["sha256"]]["ver_sw_release"], log["software"]) for log in logs if log["sha256"] in by_hash}
    check("source software", len(pairs) == len({a for a, _ in pairs}) == len({b for _, b in pairs}),
          "release and firmware commit do not map one to one")

    code = constants(files["real"])
    for log in logs:
        at, entry = log["sha256"][:8], by_hash.get(log["sha256"])
        check("log facts", log["vehicle_type"] == 2 and log["hardware"] == "PX4_FMU_V6X"
              and log["simulated_hardware"] is False and log["hil_status_logged"] is True, at)
        # The index duration and the replayed span have different start points, so this is only a plausibility check.
        check("log durations", entry and abs(entry["duration_s"] - log["seconds"]) <= 1.05, at)
        check("log durations", 0 < log["reported_airborne_s"] <= log["seconds"], at)
        check("log facts", log["longest_imu_interval_s"] <= 0.2 and 1 / log["imu_hz"] <= code["SLOWEST"], at)
        check("log facts", log["median_speed_m_s"] <= log["top_speed_m_s"] and 0 < log["median_reported_eph_m"] < 5, at)
        most = math.floor((log["seconds"] + 0.05 - data["warm_up_s"] - 30 + data["max_offset_s"]) / 30) + 1
        for key in PER_LOG.values():
            # The first fix initialises the filter, so at most fixes - 1 are offered to it.
            check("fix denominator", log[key]["fixes"] <= log["fixes"] - 1, f"{at} {key}")
            check("window capacity", log[key]["windows"] <= most, f"{at} {key}: more than {most}")
        same("fix denominator", log["as_shipped"]["fixes"], log["retuned"]["fixes"])
        same("pooled counts", log["as_shipped"]["windows"], log["retuned"]["windows"])

    # --- constants in the analysis code, the evidence and the method text
    same("method constants", code["AFTER"], tuple(map(int, SECONDS)))
    same("method constants", code["WARM_UP"], data["warm_up_s"])
    same("method constants", code["MAX_OFFSET_S"], data["max_offset_s"])
    check("method constants", abs(code["CHI2_95"] + 2 * math.log(0.05)) < 0.001, "two-dimensional 95% quantile")
    stated("method constants", r"reference filter for (\d+) s\.", int(data["warm_up_s"]))
    stated("method constants", r"only IMU readings for (\d+) s\.", code["AFTER"][-1])
    stated("method constants", r"Require a fix within ([\d.]+) s of", data["max_offset_s"])
    check("method constants", "if dt > 0.2:" in files["real"] and "Reject IMU gaps over 200 ms" in report, "IMU gap")
    check("method constants", "max(0.05, abs(value) * 1e-3)" in files["flight_check"]
          and "larger of 5 cm and 0.1%" in report, "reproduction tolerance")
    f32 = {k: struct.unpack("f", struct.pack("f", v))[0] for k, v in
           {"ARW": 0.015, "VRW": 0.35, "GYRO_BIAS": 0.1, "ACCEL_BIAS": 0.2, "GYRO_INRUN": 1e-3, "ACCEL_INRUN": 3e-3}.items()}
    used = data["settings"]
    same("noise settings", set(used), set(f32))
    for key, scale in (("ARW", 0.1), ("VRW", 0.1), ("GYRO_BIAS", 1), ("ACCEL_BIAS", 1)):
        check("noise settings", math.isclose(used[key], f32[key] * scale, rel_tol=1e-9), key)
    check("noise settings", math.isclose(used["GYRO_INRUN"] / f32["GYRO_INRUN"], used["ACCEL_INRUN"] / f32["ACCEL_INRUN"],
                                         rel_tol=1e-9), "in-run terms imply different time constants")

    # --- the report table
    lines = [[c.strip() for c in line.strip("|").split("|")] for line in report.splitlines() if line.startswith("| ")]
    same("table", lines[0][1:], ["Windows", "Already rejecting GPS", "Fixes rejected", "10 s", "20 s", "30 s",
                                 "Uncut at 30 s"] if lines else None)
    same("table", [r[0] for r in lines[1:]], list(ROWS))
    for row in lines[1:]:
        if row[0] not in ROWS:
            continue
        group, name = ROWS[row[0]]
        s = data[group][name]
        same("table", [int(row[1]), int(row[2])], [s["windows"], s["already_coasting"]])
        check("table", row[3].endswith("%") and abs(float(row[3][:-1]) - 100 * s["fixes_refused"] / s["fixes"])
              <= 0.05 + 1e-9, f"{row[0]} rejection {row[3]}")
        values = [s["after"][k]["median_m"] for k in ("10", "20", "30")] + [s["after"]["30"]["uncut_prediction_median_m"]]
        for cell, value in zip(row[4:], values):
            text, unit = cell.split(" ")
            slack = 0.5 * 10 ** -len(text.partition(".")[2]) + HALF
            check("table", unit == "m" and abs(number(text) - value) <= slack, f"{row[0]}: {cell} against {value} m")

    # --- the report prose
    retuned = data["real"][RETUNED]
    accepted, end = retuned["accepted_at_start"], retuned["accepted_at_start"]["after"]["30"]
    rejecting = [log for log in logs if log["retuned"]["already_coasting"]]
    stated("headline", r"a median \*\*([\d.]+) m\*\* from the withheld receiver fix, versus \*\*([\d.]+) m\*\*",
           end["median_m"], end["uncut_prediction_median_m"])
    stated("headline", r"covers the (\w+) windows in which the filter accepted the fix at cutoff, from (\w+) recordings",
           accepted["windows"], sum(n > 0 for n in accepted["windows_per_log"]))
    stated("headline", r"(\w+) additional windows from a fourth recording started with a rejected fix",
           retuned["already_coasting"])
    same("fourth recording", len(rejecting), 1)
    if len(rejecting) == 1:
        bad = rejecting[0]
        same("fourth recording", [e["sha256"] for e in included].index(bad["sha256"]) + 1
             if bad["sha256"] in by_hash else None, 4)
        stated("fourth recording", r"fourth recording still rejected ([\d.]+)% of eligible fixes",
               100 * bad["retuned"]["fixes_refused"] / bad["retuned"]["fixes"])
        stated("fourth recording", r"Its median at 30 s was ([\d,]+) m even with continuing GPS",
               bad["retuned"]["after"]["30"]["uncut_prediction_median_m"])
    stated("claimed radius", r"Even the (\w+) accepted-start recorded windows had a median reported 95% radius of ([\d.]+) m",
           accepted["windows"], end["median_claimed_95_m"])
    check("claimed radius", "All ten were inside it" in report and end["inside_claim"] == 1, "all ten inside")
    stated("selection prose", r"took the first (\w+) distinct vehicle identifiers", len(entries))
    stated("selection prose", r"(\w+) exceeded the (\d+) MB per-file download limit", len(large), 70)
    stated("selection prose", r"(\w+) more had no vehicle GPS position topic", len(missing))
    stated("selection prose", r"All (\w+) remaining recordings had MAV type (\d)", len(included), 2)
    airborne = [log["reported_airborne_s"] for log in logs]
    stated("selection prose", r"(\d+)–(\d+) s reported airborne", min(airborne), max(airborne))
    check("selection prose", "median IMU rates near 200 Hz" in report and all(abs(x["imu_hz"] - 200) < 1 for x in logs), "IMU")
    gaps = max(logs, key=lambda x: x["imu_samples_dropped"])
    stated("selection prose", r"estimated ([\d.]+)% of IMU integration time missing even though its longest sample "
           r"interval was only ([\d.]+) ms", 100 * gaps["imu_samples_dropped"], 1000 * gaps["longest_imu_interval_s"])
    same("simulation prose", data["simulated_seeds"], list(range(1, 9)))
    stated("simulation prose", r"on (\w+) simulated (\d+) s routes, seeds (\d)–(\d)", len(data["simulated_seeds"]), 450,
           data["simulated_seeds"][0], data["simulated_seeds"][-1])
    for name, s in data["simulated"].items():
        same("simulation prose", s["windows_per_log"], [int((450 - data["warm_up_s"]) // 30)] * len(data["simulated_seeds"]))
    for group, before, after in (("real", SHIPPED, RETUNED), ("simulated", "as shipped, IMU x10", ROWS["Simulated, retuned, IMU ×10"][1])):
        check("agreement prose", data[group][after]["fixes_refused"] < data[group][before]["fixes_refused"], group)
    check("agreement prose", data["simulated"][ROWS["Simulated, retuned, IMU ×10"][1]]["after"]["30"]["median_m"]
          < end["median_m"], "simulated tenfold error should be shorter than recorded")


def failures(files):
    """Failed checks, keeping those found before any missing field stops the audit."""
    results = []
    try:
        audit(files, results)
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as error:
        results.append(("structure", False, f"{type(error).__name__}: {error}"))
    return [(name, detail) for name, ok, detail in results if not ok]


def altered(files):
    """(description, check that must notice, altered deep copy). Nothing is written to disk."""
    def change(what, expected, edit):
        fresh = copy.deepcopy(files)
        edit(fresh)
        if fresh == files:
            raise ValueError(f"alteration had no effect: {what}")
        return what, expected, fresh

    def replace(old, new):
        def edit(f):
            f["report"] = f["report"].replace(old, new)
        return edit

    def retuned(f):
        return f["comparison"]["real"][RETUNED]

    yield change("one extra pooled rejection", "pooled counts", lambda f: retuned(f).update(fixes_refused=871))
    yield change("fix denominator including the initial fix", "fix denominator",
                 lambda f: f["comparison"]["logs"][0]["retuned"].update(fixes=2577))
    yield change("rejection rate over the wrong denominator", "rejection rate",
                 lambda f: retuned(f).update(good_fixes_refused=0.0725))
    yield change("accepted subset that keeps a rejected start", "accepted subset",
                 lambda f: retuned(f)["accepted_at_start"].update(windows=11, windows_per_log=[5, 3, 1, 2]))
    yield change("source checksum swapped with an excluded log", "source identity",
                 lambda f: f["sources"]["logs"][2].update(sha256=f["sources"]["logs"][0]["sha256"]))
    yield change("pooled median in centimetres", "pooled quantile bounds",
                 lambda f: retuned(f)["accepted_at_start"]["after"]["30"].update(median_m=2011.0))
    yield change("field renamed to kilometres", "units",
                 lambda f: retuned(f)["after"]["30"].update(median_km=retuned(f)["after"]["30"].pop("median_claimed_95_m")))
    yield change("headline median in the report", "headline", replace("**20.11 m**", "**20.21 m**"))
    yield change("table unit in the report", "table", replace("| 25.3 m |", "| 25.3 km |"))
    yield change("table median in the report", "table", replace("| 13.1 m |", "| 13.2 m |"))


def notes(files):
    """Observations that are not contradictions."""
    logs = files["comparison"]["logs"]
    included = [e["sha256"] for e in files["sources"]["logs"] if e["status"] == "included"]
    for place, log in enumerate(logs, 1):
        if included.index(log["sha256"]) + 1 != place:
            yield (f"{log['sha256'][:8]} is included source {included.index(log['sha256']) + 1} in the manifest "
                   f"but entry {place} in the comparison")
    if "horizontal" not in files["report"].lower() and "[:2]" in files["real"]:
        yield "distances are horizontal only in the code, which the report does not say"


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--check", action="store_true", help="also require altered in-memory copies to fail")
    a = p.parse_args()
    files = load()
    found = failures(files)
    for name, detail in found:
        print(f"FAIL {name}: {detail}")
    if found:
        return 1
    results = []
    audit(files, results)
    print(f"{len(results)} assertions in {len({r[0] for r in results})} groups passed on the published evidence.")
    for note in notes(files):
        print(f"NOTE {note}")
    missed = 0
    if a.check:
        for what, expected, fresh in altered(files):
            caught = expected in {name for name, _ in failures(fresh)}
            missed += not caught
            print(f"{'caught' if caught else 'MISSED'}: {what} ({expected})")
    return int(bool(missed))


if __name__ == "__main__":
    raise SystemExit(main())
