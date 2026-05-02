"""Independent audit of a recorded before/after estimator comparison.

    python3 examples/audit_pair.py recorded            # evidence tables, then every check
    python3 examples/audit_pair.py recorded --check    # checks only, plus a test of the audit itself

The folder must hold before/ and after/ (recording.json, replays.json) and forward/ (comparison.json,
new-failures.json). Files are only read. Exit codes: 0 all checks pass, 1 a check failed, 2 unreadable input.

Python 3.9 standard library only, one process. It does not import deadreckon: every figure is worked out again
from the recorded flights. It cannot re-fly them; see docs/pair-audit.md for what that leaves unproven.
"""
import argparse
import copy
import hashlib
import json
import math
import random
import re
import sys
from collections import Counter
from pathlib import Path
from statistics import NormalDist, median

CLEAN = "open_sky"
PACKAGE_DRAWS = 2000   # resamples behind each interval in comparison.json
OWN_DRAWS = 4000       # ours, where no exact answer is computed
SIGMAS = 5             # sampling error allowed between the two
# Replay positions are rounded to 0.1 m, so a horizontal miss can be off by 0.1 m on each axis; summaries by 0.005 m.
ROUNDING = 0.1 * math.sqrt(2) + 0.005 + 1e-6
IDENT = ("label", "estimator", "source_sha256", "deadreckon", "python", "numpy", "platform")
FILES = {"before": "before/recording.json", "after": "after/recording.json",
         "before_replays": "before/replays.json", "after_replays": "after/replays.json",
         "comparison": "forward/comparison.json", "new_failures": "forward/new-failures.json"}


# --- reading

def _object(pairs):
    names = [k for k, _ in pairs]
    if len(set(names)) != len(names):  # json would silently keep only the last one
        raise ValueError("repeated JSON key: " + next(k for k, n in Counter(names).items() if n > 1))
    return dict(pairs)


def _constant(name):
    raise ValueError("non-finite number in JSON: " + name)


def load(folder):
    data, digests = {}, {}
    for name, where in FILES.items():
        raw = (Path(folder) / where).read_bytes()
        digests[where] = hashlib.sha256(raw).hexdigest()
        try:
            data[name] = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_constant)
        except ValueError as exc:
            raise ValueError("%s: %s" % (where, exc))
    return data, digests


def key(row):
    return "%s#%s" % (row["case"], row["seed"])


# --- statistics

def wilson(count, n):
    z = NormalDist().inv_cdf(0.975)
    p, d = count / n, 1 + z * z / n
    mid, half = (p + z * z / (2 * n)) / d, z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [max(0.0, mid - half), min(1.0, mid + half)]


def mcnemar(new, fixed):
    n = new + fixed
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(min(new, fixed) + 1)) / 2 ** n) if n else 1.0


def resampled_sum(per_seed):
    """Exact distribution of the total when len(per_seed) seeds are drawn with replacement: [(total, chance)]."""
    n, step, dist = len(per_seed), Counter(per_seed), {0: 1.0}
    for _ in range(n):
        out = {}
        for total, chance in dist.items():
            for value, times in step.items():
                out[total + value] = out.get(total + value, 0.0) + chance * times / n
        dist = out
    return sorted(dist.items())


def quantile(dist, q):
    seen = 0.0
    for value, chance in dist:
        seen += chance
        if seen >= q - 1e-12:
            return value
    return dist[-1][0]


def sign_flip(per_seed):
    """Exact two-sided p-value: each seed's net change is equally likely to have either sign."""
    dist = {0: 1}
    for value in per_seed:
        out = Counter()
        for total, ways in dist.items():
            out[total + value] += ways
            out[total - value] += ways
        dist = out
    seen = abs(sum(per_seed))
    return sum(w for total, w in dist.items() if abs(total) >= seen) / 2 ** len(per_seed)


def resampled_median(groups, draws):
    rng = random.Random(20261228)
    return sorted(median([x for g in rng.choices(groups, k=len(groups)) for x in g]) for _ in range(draws))


def within(stored, low_high):
    return low_high[0] - 6e-5 <= stored <= low_high[1] + 6e-5


# --- the audit

class Checks:
    def __init__(self):
        self.rows = []

    def add(self, name, problems, detail):
        problems = list(problems)
        self.rows.append((name, not problems, detail if not problems else
                          "%d problem(s): %s" % (len(problems), "; ".join(map(str, problems[:3])))))
        return not problems

    @property
    def ok(self):
        return all(r[1] for r in self.rows)


def structure(d, c):
    """Is every declared flight present exactly once, well formed, and flown on the same inputs by both sides?"""
    a, b = d["before"], d["after"]
    bad = [k for k in ("format", "kind", "sim_version", "limit_m", "cases", "seeds") if a[k] != b[k]]
    c.add("same settings", bad, "simulator %s, %g m limit, %d scenarios, %d seeds" %
          (a["sim_version"], a["limit_m"], len(a["cases"]), len(a["seeds"])))
    bad = []
    for side in (a, b):
        want = Counter("%s#%s" % (x, s) for x in side["cases"] for s in side["seeds"])
        have = Counter(map(key, side["flights"]))
        bad += ["%s missing from %s" % (k, side["label"]) for k in want if k not in have]
        bad += ["%s undeclared in %s" % (k, side["label"]) for k in have if k not in want]
        bad += ["%s repeated in %s" % (k, side["label"]) for k, n in (want + have).items() if want[k] > 1 or have[k] > 1]
    c.add("no missing or repeated flights", bad, "%d + %d = %d trials, one per scenario, seed and version" %
          (len(a["flights"]), len(b["flights"]), len(a["flights"]) + len(b["flights"])))
    bad = []
    for side in (a, b):
        groups = {}
        for r in side["flights"]:
            groups.setdefault(r["seed"], []).append(r["case"])
        bad += ["seed %s in %s" % (s, side["label"]) for s in side["seeds"] if sorted(groups.get(s, [])) != sorted(side["cases"])]
    c.add("grouping by seed", bad, "each of %d seeds has all %d scenarios on both sides" % (len(a["seeds"]), len(a["cases"])))

    old, new = {key(r): r for r in a["flights"]}, {key(r): r for r in b["flights"]}
    same = [k for k in old if k in new and old[k]["replay_sha256"] == new[k]["replay_sha256"]]
    c.add("identical input hashes in each pair", [k for k in list(old) + [k for k in new if k not in old] if k not in same],
          "%d of %d pairs match" % (len(same), len(old)))
    bad = []
    for side in (a, b):
        times = Counter(r["replay_sha256"] for r in side["flights"])
        bad += ["%s in %s" % (h[:16], side["label"]) for h, n in times.items() if n > 1 or not re.fullmatch("[0-9a-f]{64}", h)]
    c.add("no input reused under another name", bad, "%d distinct SHA-256 values per side" % len(set(r["replay_sha256"] for r in a["flights"])))

    bad, limit = [], a["limit_m"]
    for side in (a, b):
        for r in side["flights"]:
            fail = (r["status"] != "flown"
                    or any(type(r[k]) is not bool for k in ("unsafe", "misled", "false_alarm"))
                    or abs(r["worst_m"] - max(r["worst_before_m"], r["worst_during_m"], r["worst_after_m"])) > 1e-9
                    or r["end_m"] > r["worst_m"] or r["misled"] and not r["unsafe"]
                    or r["unsafe"] != (r["unsafe_at_s"] is not None) or r["unsafe"] and r["worst_m"] < limit
                    or not r["unsafe"] and r["worst_m"] > limit
                    or (r["detection"] == "detected") != (r["latency_s"] is not None))
            if fail:
                bad.append("%s in %s" % (key(r), side["label"]))
    c.add("verdict agrees with recorded peak error", bad, "all flown; unsafe exactly when the peak passed %g m" % limit)
    return old, new


def misses(s):
    return [math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(s["p"], s["q"])]


def replays(d, c, old, new):
    """Are the stored replays the failed flights, all of them and only them, and do they support the verdicts?"""
    limit, gap, count = d["before"]["limit_m"], 0.0, 0
    bad, unsupported = [], []
    for rows, shown, name in ((old, d["before_replays"], "before"), (new, d["after_replays"], "after")):
        failed = {k for k, r in rows.items() if r["unsafe"]}
        bad += ["%s: %s" % (name, k) for k in sorted(failed ^ set(shown))]
        for k in sorted(failed & set(shown)):
            r, s = rows[k], shown[k]
            n = len(s["t"])
            if not n or s["t"] != [float(i + 1) for i in range(n)] or any(len(s[f]) != n for f in ("p", "q", "scale")):
                unsupported.append("%s %s: broken time series" % (name, k))
                continue
            count += 1
            miss = misses(s)
            phase = {"worst_before_m": [m for t, m in zip(s["t"], miss) if t <= s["on"]],
                     "worst_during_m": [m for t, m in zip(s["t"], miss) if s["on"] < t <= s["off"]],
                     "worst_after_m": [m for t, m in zip(s["t"], miss) if t > s["off"]]}
            held = [m for t, m in zip(s["t"], miss) if r["unsafe_at_s"] - 1e-6 <= t <= r["unsafe_at_s"] + 1 + 1e-6]
            why = [f for f, m in phase.items() if m and max(m) > r[f] + ROUNDING]
            why += ["end_m"] if abs(miss[-1] - r["end_m"]) > ROUNDING else []
            why += ["unsafe"] if not held or min(held) <= limit - ROUNDING else []
            why += ["misled"] if r["misled"] and not any(m > limit - ROUNDING and e < limit + 0.05 + 1e-6
                                                         for m, e in zip(miss, s["scale"])) else []
            unsupported += ["%s %s: %s" % (name, k, ", ".join(why))] if why else []
            gap = max(gap, r["worst_m"] - max(miss))
    c.add("replays are exactly the failed flights", bad, "%d before, %d after" % (len(d["before_replays"]), len(d["after_replays"])))
    c.add("replays support their verdicts", unsupported,
          "%d replays at 1 Hz agree with failure time, phase peaks and final error; 5 Hz peak is at most %.2f m higher" % (count, gap))

    both = sorted(set(d["before_replays"]) & set(d["after_replays"]))
    bad = [k for k in both if any(d["before_replays"][k][f] != d["after_replays"][k][f] for f in ("t", "p", "on", "off"))]
    routes, clash = {}, []
    for shown in (d["before_replays"], d["after_replays"]):
        for k, s in shown.items():
            if routes.setdefault(k.rsplit("#", 1)[1], (s["t"], s["p"])) != (s["t"], s["p"]):
                clash.append(k)
    c.add("same true route and fault times on both sides", bad, "%d flights replayed by both versions" % len(both))
    c.add("one route per seed across scenarios", clash, "%d seeds with replays; supports resampling whole seeds" % len(routes))

    want = {k for k in new if new[k]["unsafe"] and not old[k]["unsafe"]}
    have = d["new_failures"]
    bad = sorted(want ^ set(have)) + [k for k in sorted(want & set(have)) if have[k] != d["after_replays"].get(k)]
    c.add("new-failures.json is the new failures", bad, "%d flights, each identical to its copy in after/replays.json" % len(have))


def proportion(count, n):
    return {"count": count, "flights": n, "rate": count / n, "ci95": wilson(count, n)} if n else \
        {"count": None, "flights": 0, "rate": None, "ci95": None}


def side(rows):
    scored = [r for r in rows if r["detection"] is not None]
    delay = [r["latency_s"] for r in scored if r["detection"] == "detected"]
    return {"unsafe": proportion(sum(r["unsafe"] for r in rows), len(rows)),
            "misled": proportion(sum(r["misled"] for r in rows), len(rows)),
            "crashed": sum(r["status"] == "crashed" for r in rows), "detected": proportion(len(delay), len(scored)),
            "median_latency_of_detected_s": median(delay) if delay else None,
            "false_alarms": proportion(sum(r["false_alarm"] for r in rows), len(rows)),
            "median_worst_m": median(r["worst_m"] for r in rows)}


def scope(pairs, seeds, draws):
    """One scenario, or all of them: recomputed figures, plus the range each stored interval end may fall in."""
    n, per = len(pairs), {s: [p for p in pairs if p[0]["seed"] == s] for s in seeds}
    net = [sum(b["unsafe"] - a["unsafe"] for a, b in per[s]) for s in seeds]
    new = [key(a) for a, b in pairs if b["unsafe"] and not a["unsafe"]]
    fixed = [key(a) for a, b in pairs if a["unsafe"] and not b["unsafe"]]
    change = [[b["worst_m"] - a["worst_m"] for a, b in per[s]] for s in seeds]
    dist, meds = resampled_sum(net), resampled_median(change, draws)
    spread = lambda *sizes: SIGMAS * math.sqrt(0.025 * 0.975 * sum(1 / x for x in sizes))
    e, m = spread(PACKAGE_DRAWS), spread(PACKAGE_DRAWS, draws)
    at = lambda q: meds[min(draws - 1, max(0, math.ceil(q * draws) - 1))]
    interval = lambda per_seed: [quantile(resampled_sum(per_seed), q) / n for q in (0.025, 0.975)]
    return {
        "figures": {"flights": n, "introduced": new, "fixed": fixed,
                    "still_unsafe": sum(a["unsafe"] and b["unsafe"] for a, b in pairs),
                    "baseline": side([a for a, _ in pairs]), "candidate": side([b for _, b in pairs]),
                    "unsafe_change": {"mean": sum(net) / n, "p_mcnemar": mcnemar(len(new), len(fixed))},
                    "worst_error_change_m": {"median": median(x for g in change for x in g)}},
        "net": net, "change_ci": [quantile(dist, 0.025) / n, quantile(dist, 0.975) / n],
        "seed_ci": [interval([sum(p[i]["unsafe"] for p in per[s]) for s in seeds]) for i in (0, 1)],
        "worst_ci": [at(0.025), at(0.975)], "p_seed": sign_flip(net),
        "allowed": {"unsafe_change": [[quantile(dist, q - e) / n, quantile(dist, q + e) / n] for q in (0.025, 0.975)],
                    "worst_error_change_m": [[at(q - m), at(q + m)] for q in (0.025, 0.975)]}}


def differences(want, have, path, seen):
    """Every leaf of `want` against `have`, and no leaf in `have` that `want` lacks."""
    if isinstance(want, dict) and isinstance(have, dict):
        out = ["%s.%s present on one side only" % (path, k) for k in sorted(set(want) ^ set(have))]
        for k in want:
            out += differences(want[k], have[k], path + "." + k, seen) if k in have else []
        return out
    seen.append(path)
    if isinstance(want, list) and want and isinstance(want[0], float):
        # Wilson bounds. The package rounds the normal quantile to 1.959964, which moves them by about 2e-9.
        ok = isinstance(have, list) and len(have) == len(want) and all(abs(x - y) <= 1e-8 for x, y in zip(want, have))
    elif isinstance(want, float) and isinstance(have, (int, float)) and not isinstance(have, bool):
        digits = {"unsafe_change.mean": 5.1e-5, "worst_error_change_m.median": 5.1e-3}
        ok = abs(want - have) <= digits.get(".".join(path.split(".")[-2:]), 1e-9)
    else:
        ok = want == have
    return [] if ok else ["%s: recomputed %s, stored %s" % (path, want, have)]


def aggregates(d, c, old, new, draws):
    a, b, stored = d["before"], d["after"], d["comparison"]
    pairs = [(old[k], new[k]) for k in old]
    found = {"overall": scope(pairs, a["seeds"], draws)}
    for case in a["cases"]:
        found[case] = scope([p for p in pairs if p[0]["case"] == case], a["seeds"], draws)

    top = {"format": a["format"], "kind": a["kind"], "sim_version": a["sim_version"], "limit_m": a["limit_m"], "seeds": a["seeds"],
           "baseline": {k: a[k] for k in IDENT}, "candidate": {k: b[k] for k in IDENT}}
    seen, bad, intervals, drift = [], [], 0, []
    stored = copy.deepcopy(stored)
    bad += ["scenario list"] if list(stored["cases"]) != a["cases"] else []
    for name, f in found.items():
        part = stored["overall"] if name == "overall" else stored["cases"].get(name)
        if part is None:
            continue
        for field, allowed in f["allowed"].items():
            ends = part[field].pop("ci95")
            intervals += 1
            if not (isinstance(ends, list) and len(ends) == 2 and all(within(x, r) for x, r in zip(ends, allowed))):
                drift.append("%s.%s: stored %s, allowed %s" % (name, field, ends, allowed))
        bad += differences(f["figures"], part, name, seen)
    bad += differences(top, {k: v for k, v in stored.items() if k not in ("overall", "cases")}, "header", seen)
    c.add("comparison.json matches recomputed figures", bad, "%d values, including every count, rate, Wilson interval, median and p-value" % len(seen))
    c.add("comparison.json resampled intervals", drift, "%d intervals within %d-sigma sampling error of this audit's own" % (intervals, SIGMAS))

    f = found["overall"]["figures"]
    back = scope([(y, x) for x, y in pairs], a["seeds"], draws)
    g = back["figures"]
    bad = [] if (g["introduced"], g["fixed"], back["net"]) == (f["fixed"], f["introduced"], [-x for x in found["overall"]["net"]]) \
        and g["unsafe_change"]["p_mcnemar"] == f["unsafe_change"]["p_mcnemar"] else ["reverse is not the mirror image"]
    n_old, n_new = f["baseline"]["unsafe"]["count"], f["candidate"]["unsafe"]["count"]
    bad += [] if n_old + len(f["introduced"]) - len(f["fixed"]) == n_new else ["counts do not reconcile"]
    c.add("both directions", bad, "before to after %d new, %d fixed; after to before %d new, %d fixed; %d + %d - %d = %d" %
          (len(f["introduced"]), len(f["fixed"]), len(g["introduced"]), len(g["fixed"]), n_old, len(f["introduced"]), len(f["fixed"]), n_new))
    found["back"] = back
    return found


def audit(d, draws=OWN_DRAWS):
    c = Checks()
    try:
        old, new = structure(d, c)
        if not c.ok:
            c.add("later checks", ["not run, because the pairing above is not sound"], "")
            return c, None, None, None
        control = [r for rows in (old, new) for r in rows.values() if r["case"] == CLEAN]
        c.add("clean controls", [key(r) for r in control if r["unsafe"] or r["misled"] or r["false_alarm"]] or ([] if control else ["none"]),
              "%d of %d safe with no alarm; largest error %.2f m" % (sum(not r["unsafe"] for r in control), len(control),
                                                                    max([r["worst_m"] for r in control] or [0])))
        replays(d, c, old, new)
        return c, aggregates(d, c, old, new, draws), old, new
    except (KeyError, TypeError, IndexError, AttributeError, ValueError, ZeroDivisionError) as exc:
        c.add("input shape", ["%s: %s" % (type(exc).__name__, exc)], "")
        return c, None, None, None


def damaged(d):
    """In-memory copies with one fault each, and the check that must notice."""
    def edit(name, change):
        out = dict(d)
        out[name] = change(copy.deepcopy(d[name]) if "replays" not in name else dict(d[name]))
        return out

    def flight(i, **values):
        def change(rec):
            rec["flights"][i].update(values)
            return rec
        return change

    def drop(x):
        x["flights"].pop()
        return x

    def repeat(x):
        x["flights"][-1] = copy.deepcopy(x["flights"][0])
        return x

    def lose(x):
        x.pop(next(iter(x)))
        return x

    def shift(x):
        k = next(iter(x))
        x[k] = dict(x[k], q=x[k]["p"])
        return x

    def tally(x):
        x["overall"]["candidate"]["unsafe"]["count"] += 1
        return x

    def widen(x):
        x["overall"]["unsafe_change"]["ci95"][0] -= 0.05
        return x

    first = next(i for i, r in enumerate(d["after"]["flights"]) if r["case"] == CLEAN)
    yield "changed input hash", edit("after", flight(0, replay_sha256="0" * 64)), "identical input hashes in each pair"
    yield "missing flight", edit("after", drop), "no missing or repeated flights"
    yield "repeated flight", edit("before", repeat), "no missing or repeated flights"
    yield "flipped verdict", edit("after", flight(first, unsafe=True)), "verdict agrees with recorded peak error"
    yield "false alarm in a control", edit("after", flight(first, false_alarm=True)), "clean controls"
    yield "missing replay", edit("after_replays", lose), "replays are exactly the failed flights"
    yield "replay without an error", edit("before_replays", shift), "replays support their verdicts"
    yield "missing new failure", edit("new_failures", lose), "new-failures.json is the new failures"
    yield "altered count", edit("comparison", tally), "comparison.json matches recomputed figures"
    yield "altered interval", edit("comparison", widen), "comparison.json resampled intervals"


# --- output

def table(head, rows):
    return "\n".join(["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] +
                     ["| " + " | ".join(map(str, r)) + " |" for r in rows])


def points(x):
    return "%+.1f" % (100 * x + 0.0)


def share(x):
    return "%.1f%%" % (100 * x)


def evidence(d, found, old, new):
    a, b, f = d["before"], d["after"], found["overall"]
    A, B, total = a["label"], b["label"], f["figures"]
    n, seeds = total["flights"], a["seeds"]
    of = lambda case, rows: [rows["%s#%s" % (case, s)] for s in seeds]
    med = lambda rows, field: "%.1f" % median(r[field] for r in rows)
    out = ["Before: %s (%s). After: %s (%s)." % (A, a["estimator"], B, b["estimator"]), "", "## Overall", ""]
    out.append(table(["Version", "Unsafe", "Wilson 95%, flights independent", "Whole seeds resampled 95%", "Wrong and sure of it"], [
        [label, "%d/%d (%s)" % (s["unsafe"]["count"], n, share(s["unsafe"]["rate"])), " to ".join(map(share, s["unsafe"]["ci95"])),
         " to ".join(map(share, ci)), "%d/%d" % (s["misled"]["count"], n)]
        for label, s, ci in ((A, total["baseline"], f["seed_ci"][0]), (B, total["candidate"], f["seed_ci"][1]))]))
    u = total["unsafe_change"]
    out += ["", "Change %s points; whole-seed 95%% interval %s to %s; McNemar p = %.4f; seed-level sign-flip p = %.4f." %
            (points(u["mean"]), points(f["change_ci"][0]), points(f["change_ci"][1]), u["p_mcnemar"], f["p_seed"]),
            "New %d, fixed %d, unsafe in both %d, safe in both %d." %
            (len(total["introduced"]), len(total["fixed"]), total["still_unsafe"],
             n - total["still_unsafe"] - len(total["introduced"]) - len(total["fixed"])), "", "## By scenario", ""]
    rows, errors = [], []
    for case in a["cases"]:
        g, x, y = found[case], of(case, old), of(case, new)
        q = g["figures"]
        rows.append([case, "%d/%d" % (q["baseline"]["unsafe"]["count"], len(seeds)), "%d/%d" % (q["candidate"]["unsafe"]["count"], len(seeds)),
                     len(q["introduced"]), len(q["fixed"]),
                     "%s (%s to %s)" % (points(q["unsafe_change"]["mean"]), points(g["change_ci"][0]), points(g["change_ci"][1])),
                     "%.2g" % q["unsafe_change"]["p_mcnemar"],
                     "%d to %d" % (q["baseline"]["misled"]["count"], q["candidate"]["misled"]["count"])])
        errors.append([case, med(x, "worst_m"), med(y, "worst_m"), "%+.1f (%+.1f to %+.1f)" %
                       ((q["worst_error_change_m"]["median"],) + tuple(g["worst_ci"])), med(x, "end_m"), med(y, "end_m"),
                       "%d to %d" % tuple(sum(r["end_m"] > a["limit_m"] for r in z) for z in (x, y))])
    out += [table(["Scenario", "Unsafe before", "Unsafe after", "New", "Fixed", "Change, points (95%)", "McNemar p", "Wrong and sure, before to after"], rows),
            "", table(["Scenario", "Median peak before, m", "Median peak after, m", "Median paired change, m (95%)", "Median final before, m", "Median final after, m",
                       "Flights ending over the limit, before to after"], errors),
            "", "## By seed", "",
            "Net change in unsafe flights per seed: " + ", ".join("%+d for %d seed%s" % (v, k, "s" * (k > 1)) for v, k in sorted(Counter(f["net"]).items())) + ".",
            "Fixed flights by seed: " + ", ".join("%s: %d" % x for x in sorted(Counter(k.rsplit("#", 1)[1] for k in total["fixed"]).items())) + "."]

    skip = ("case", "replay_sha256", "detection")
    outcome = lambda r: {k: v for k, v in r.items() if k not in skip}
    out += ["", "## Coincident results", ""]
    out.append("Controls with identical results in both versions: %d of %d." %
               (sum(outcome(x) == outcome(y) for x, y in zip(of(CLEAN, old), of(CLEAN, new))), len(seeds)))
    for rows, label in ((old, A), (new, B)):
        for i, one in enumerate(a["cases"]):
            for two in a["cases"][i + 1:]:
                same = sum(all(x[f] == y[f] for f in ("unsafe", "unsafe_at_s", "worst_m")) for x, y in zip(of(one, rows), of(two, rows)))
                if same:
                    out.append("%s: %s and %s have the same peak error and failure time on %d of %d seeds, from different inputs." % (label, one, two, same, len(seeds)))

    out += ["", "## Other limits", "", "Flights whose peak error passed each limit. Peak only, not held for one second.", ""]
    rows = []
    for limit in (25, 40, 50, 60, 75, 100, 200, 500):
        over = lambda r: r["worst_m"] > limit
        x, y = sum(map(over, old.values())), sum(map(over, new.values()))
        rows.append([limit, x, y, sum(over(new[k]) and not over(old[k]) for k in old), sum(over(old[k]) and not over(new[k]) for k in old), points((y - x) / n)])
    out.append(table(["Limit, m", "Before", "After", "New", "Fixed", "Change, points"], rows))

    out += ["", "## New failures", ""]
    rows = []
    for k in total["introduced"]:
        s, r = d["after_replays"][k], new[k]
        rows.append([r["seed"], "%g" % s["on"], "%g" % s["off"], r["unsafe_at_s"], "%.2f" % old[k]["worst_m"], "%.0f" % r["worst_m"], "%.0f" % r["end_m"], "%.0f" % s["scale"][-1]])
    out.append(table(["Seed", "Fault on, s", "Fault off, s", "Unsafe at, s", "Peak before, m", "Peak after, m", "Final after, m", "Claimed 95% radius at end, m"], rows))
    lied = total["candidate"]["detected"]
    out += ["", "Lies detected: %s/%d before, %s/%d after." % (total["baseline"]["detected"]["count"], total["baseline"]["detected"]["flights"], lied["count"], lied["flights"])]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Audit a recorded before/after comparison using only the standard library.")
    ap.add_argument("recorded", help="folder holding before/, after/ and forward/")
    ap.add_argument("--check", action="store_true", help="print the checks only, and test the audit on damaged copies held in memory")
    args = ap.parse_args(argv)
    try:
        d, digests = load(args.recorded)
    except (OSError, ValueError) as exc:
        print("cannot read the recording: %s" % exc, file=sys.stderr)
        return 2
    c, found, old, new = audit(d)
    if args.check and c.ok:
        cases = list(damaged(d))
        missed = [name for name, bad, expect in cases if expect not in [r[0] for r in audit(bad, 400)[0].rows if not r[1]]]
        c.add("audit notices damaged data", missed, "%d of %d kinds of damage caught by the intended check" % (len(cases) - len(missed), len(cases)))
    if not args.check:
        if found:
            print(evidence(d, found, old, new) + "\n")
        print("## Files read\n")
        print("\n".join("%s  %s" % (h, name) for name, h in digests.items()) + "\n\n## Checks\n")
    for name, ok, detail in c.rows:
        print("%s  %s: %s" % ("PASS" if ok else "FAIL", name, detail))
    print("\n%d of %d checks passed." % (sum(r[1] for r in c.rows), len(c.rows)))
    return 0 if c.ok else 1


if __name__ == "__main__":
    sys.exit(main())
