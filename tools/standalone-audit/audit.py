#!/usr/bin/env python3
"""Check a saved release comparison from its samples alone, using nothing but the Python standard library.

    python3 audit.py BASELINE_DIR CANDIDATE_DIR [--sample PAGE.html] [--same-as AUDIT.json] [--json F] [--markdown F]

Each folder holds recording.json, replays.json and, for exact events, traces.json. Every verdict is worked out
again from the 5 Hz samples. What the files say about themselves is only ever a claim to be compared.

Exit codes, the first that applies:
    1  invalid       the files are malformed, or are not two versions flown on the same measurements
    5  contradicted  something the files or the page claim does not follow from the samples
    3  regression    the evidence holds together, and the candidate has at least one new failure
    4  unknown       no new failure was found, but the evidence cannot rule one out or leaves something unknown
    0  pass          everything asked could be worked out, and there is no new failure
    2  usage error   70  a bug in this program
See README.md for what a result does and does not establish.
"""
import argparse
import hashlib
import json
import math
import re
import sys
import traceback
from collections import Counter
from html.parser import HTMLParser
from itertools import groupby
from pathlib import Path

HZ = 5
HOLD = 6  # samples in a row, first to last spanning one second
AXES = {  # name in the samples: (words, verdict, time and overconfidence fields in the recording)
    "across": ("horizontal", "unsafe", "unsafe_at_s", "misled"),
    "up": ("vertical", "unsafe_vertical", "unsafe_vertical_at_s", "misled_vertical")}
EXIT = {"pass": 0, "invalid": 1, "regression": 3, "unknown": 4, "contradicted": 5}
MAX_BYTES = 200_000_000
NOT_CHECKED = [
    "Whether the samples are what the estimators really produced. No estimator or simulator was run.",
    "Whether the two versions really had the same measurements. Only the recorded hashes were compared; the measurements are not in the bundle.",
    "Sample times. A trace has no timestamps: sample k is taken to be at (k + 1) / 5 s. Swapped samples show up only where a replay, "
    "a recorded worst error or the page also covers them.",
    "Recorded nees, detection, latency_s and false_alarm, which need the full covariance or the estimator's flags.",
    "The claimed bounds themselves. The trace holds finished 95% bounds, not the covariance they came from.",
    "The page's script, and so how it draws the data. Its embedded data, table and counts were checked if a page was given.",
    "Edits made consistently to every file. Only --same-as, with an earlier result you trust, can show those.",
    "The definitions. This program shares no code with deadreckon, but it uses the same limits, one-second rule and bounds on purpose, and "
    "the same author wrote both.",
    "Anything about other seeds, other scenarios, autopilots or real flights."]


class Invalid(Exception):
    pass


# --- strict reading

def parse(raw, what):
    def constant(x):
        raise Invalid(f"{what}: {x} is not a finite number")

    def pairs(items):
        out = dict(items)
        if len(out) != len(items):
            raise Invalid(f"{what}: a key appears twice in one object")
        return out
    try:
        x = json.loads(raw, parse_constant=constant, object_pairs_hook=pairs)
    except (ValueError, RecursionError) as e:
        raise Invalid(f"{what} is not readable JSON: {e}") from None
    if not isinstance(x, dict):
        raise Invalid(f"{what} must hold a JSON object")
    return x


def read(path, inputs, role):
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_BYTES + 1)
    except OSError as e:
        raise Invalid(f"cannot read {path}: {e.strerror}") from None
    if len(raw) > MAX_BYTES:
        raise Invalid(f"{path} is larger than {MAX_BYTES} bytes")
    inputs[role] = hashlib.sha256(raw).hexdigest()
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise Invalid(f"{path} is not UTF-8 text") from None


def is_number(x, least=0.0):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and least <= x <= 1e300


def need(ok, message):
    if not ok:
        raise Invalid(message)


def load(folder, role, inputs):
    """One version: {"rec", "flights", "replays", "traces" or None}, with its structure checked and nothing believed."""
    folder = Path(folder)
    rec = parse(read(folder / "recording.json", inputs, role + "/recording.json"), f"{role} recording")
    replays = parse(read(folder / "replays.json", inputs, role + "/replays.json"), f"{role} replays")
    need(rec.get("format") == 1 and rec.get("kind") == "navigation-only", f"{role}: not a format 1 navigation-only recording")
    for k in ("label", "sim_version"):
        need(isinstance(rec.get(k), str), f"{role}: {k} is missing or is not text")
    for k in ("cases", "seeds", "flights"):
        need(isinstance(rec.get(k), list) and rec[k], f"{role}: {k} is missing or empty")
    for k in ("cases", "seeds"):
        need(all(isinstance(x, str) for x in rec[k]) and len(set(rec[k])) == len(rec[k]), f"{role}: {k} must be distinct text")
    flights = {}
    for r in rec["flights"]:
        need(isinstance(r, dict) and all(isinstance(r.get(k), str) for k in ("case", "seed", "replay_sha256", "status")),
             f"{role}: a flight lacks its scenario, seed, measurement hash or status")
        key = (r["case"], r["seed"])
        need(key not in flights, f"{role}: {name(key)} appears twice")
        need(r["status"] in ("flown", "crashed"), f"{role}: {name(key)}: unknown status")
        need(re.fullmatch("[0-9a-f]{64}", r["replay_sha256"]), f"{role}: {name(key)}: the measurement hash is not a SHA-256")
        flights[key] = r
    need(set(flights) == {(c, s) for c in rec["cases"] for s in rec["seeds"]}, f"{role}: the flights are not every scenario with every seed")
    names = {name(k): k for k in flights}
    need(len(names) == len(flights), f"{role}: two flights share a name")
    shown = {}
    for k, s in replays.items():
        need(k in names, f"{role}: a replay belongs to no flight")
        if s is not None:
            shown[names[k]] = check_replay(s, f"{role}: replay of {k}")
    traces, path = None, folder / "traces.json"
    if path.exists():
        traces = check_traces(parse(read(path, inputs, role + "/traces.json"), f"{role} traces"), names, flights, shown, role)
    return {"rec": rec, "flights": flights, "replays": shown, "traces": traces}


def name(key):
    return f"{key[0]}#{key[1]}"


def check_replay(s, what):
    need(isinstance(s, dict) and isinstance(s.get("t"), list) and s["t"], f"{what}: no times")
    for k in ("p", "q", "scale"):
        need(isinstance(s.get(k), list) and len(s[k]) == len(s["t"]), f"{what}: {k} is missing or has a different length")
    for i, t in enumerate(s["t"]):
        need(is_number(t) and abs(t - (i + 1)) < 1e-6, f"{what}: sample {i + 1} is not at {i + 1} s, so samples are missing or out of order")
    for v in s["p"] + s["q"]:
        need(isinstance(v, list) and len(v) == 3 and all(is_number(x, -1e300) for x in v), f"{what}: a position is not three finite numbers")
    need(all(is_number(x) for x in s["scale"]), f"{what}: a claimed radius is not a finite number")
    need(is_number(s.get("on")) and is_number(s.get("off")) and s["on"] <= s["off"], f"{what}: the fault times are malformed")
    return s


def check_traces(x, names, flights, replays, role):
    need(x.get("format") == 1 and x.get("kind") == "estimator-traces", f"{role}: not a format 1 trace file")
    need(is_number(x.get("hz")) and x["hz"] == HZ, f"{role}: the samples are not at {HZ} Hz, so one-second events cannot be judged")
    n, got = x.get("samples"), x.get("flights")
    need(isinstance(n, int) and not isinstance(n, bool) and n >= HOLD, f"{role}: the sample count is malformed")
    need(isinstance(got, dict) and set(got) == set(names), f"{role}: the traces are not for exactly the recorded flights")
    out = {}
    for k, s in got.items():
        key, what = names[k], f"{role}: trace of {k}"
        if s is None:
            need(flights[key]["status"] == "crashed", f"{what}: a flown flight has no samples")
            out[key] = None
            continue
        need(isinstance(s, dict) and flights[key]["status"] == "flown", f"{what}: malformed, or present for a crashed flight")
        need(is_number(s.get("on")) and is_number(s.get("off")) and s["on"] <= s["off"], f"{what}: the fault times are malformed")
        s = dict(s)
        for a in AXES:
            s.setdefault(a + "_bound", None)
            if s[a + "_bound"] is None:  # the estimator's claim was not kept: unknown throughout, not a pass
                s[a + "_bound"] = [None] * n
            for y in (a, a + "_bound"):
                need(isinstance(s.get(y), list) and len(s[y]) == n, f"{what}: {y} does not hold {n} samples")
                need(all(v is None or is_number(v) for v in s[y]), f"{what}: {y} holds something other than a size in metres")
        if key in replays:
            need(n == HZ * len(replays[key]["t"]), f"{what}: it is not as long as the replay, so samples are missing")
        out[key] = s
    return {"claimed_recording": x.get("recording_sha256"), "samples": n, "flights": out}


# --- events. A sample is True, False or None for unknown.

def first_hold(mask, start, unknown_as):
    """Start of the first run of HOLD samples at or after `start`, reading unknown samples one way. None if there is none."""
    k = start
    for value, run in groupby(unknown_as if m is None else m for m in mask[start:]):
        n = sum(1 for _ in run)
        if value and n >= HOLD:
            return k
        k += n
    return None


def span(mask, start=0):
    """(earliest, latest) start. More True samples can only bring a run forward, so these two readings bracket every other."""
    return first_hold(mask, start, True), first_hold(mask, start, False)


def second(k):
    return None if k is None else round((k + 1) / HZ, 1)


def reconstruct(error, bound, limit):
    """One axis of one version of one flight.

    `unsafe` and `overconfident` are True, False or None for unknown. Each interval is {"breach", "recovery"}: a time in
    seconds, None for "not by the end", or {"unknown_between": [earliest, latest]}, where a null end means it may never happen.
    Reconstruction stops at the first unknown time, because everything after it would depend on it.
    """
    beyond = [None if e is None else e > limit for e in error]
    within = [None if b is None else not b for b in beyond]
    sure = [False if e is False or (b is not None and b >= limit) else None if e is None or b is None else True
            for e, b in zip(beyond, bound)]

    def verdict(mask):
        early, late = span(mask)
        return False if early is None else True if late is not None else None

    def told(early, late):
        return second(early) if early == late else {"unknown_between": [second(early), second(late)]}

    intervals, at = [], 0
    while True:
        early, late = span(beyond, at)
        if early is None:
            break
        if early != late:
            intervals.append({"breach": told(early, late), "recovery": {"unknown_between": [None, None]}})
            break
        back = span(within, early)
        intervals.append({"breach": second(early), "recovery": told(*back)})
        if back[0] != back[1] or back[0] is None:
            break
        at = back[0]
    known = [abs(e - limit) for e in error if e is not None]
    return {"unsafe": verdict(beyond), "overconfident": verdict(sure), "intervals": intervals,
            "timing_known": not any(isinstance(v, dict) for i in intervals for v in i.values()),
            "missing_errors": error.count(None), "missing_claims": bound.count(None),
            "closest_to_limit_m": min(known) if known else None}


NOTHING = {"unsafe": None, "overconfident": None, "intervals": None, "timing_known": False,
           "missing_errors": None, "missing_claims": None, "closest_to_limit_m": None}


# --- comparing claims with samples

class Claims:
    """Counts what was confirmed, and lists what was contradicted and what nothing here can settle."""

    def __init__(self):
        self.confirmed, self.contradicted, self.unverifiable = 0, [], []

    def check(self, ok, message):
        """ok is True, False or None for cannot be settled."""
        if ok:
            self.confirmed += 1
        elif ok is None:
            self.unverifiable.append(message)
        else:
            self.contradicted.append(message)


def settle(claimed, found):
    return None if found is None else claimed is found


def at_time(claimed, found):
    """Does a claimed time fit a reconstructed one, which may be a range?"""
    if not isinstance(found, dict):
        return claimed is None if found is None else is_number(claimed) and abs(claimed - found) < 0.05
    low, high = found["unknown_between"]
    if claimed is None:
        return None if high is None else False
    if low is None and high is None:
        return None
    return None if is_number(claimed) and low - 0.05 < claimed and (high is None or claimed < high + 0.05) else False


def check_recording(v, role, limits, claims, results):
    rec = v["rec"]
    for a, field in (("across", "limit_m"), ("up", "limit_vertical_m")):
        if field in rec:  # recordings older than the vertical verdict do not have the second
            claims.check(is_number(rec[field]) and rec[field] == limits[a], f"{role}: {field} is {rec[field]!r}, and this audit used {limits[a]:g}")
    witnessed = 0
    for key, r in v["flights"].items():
        what = f"{role} {name(key)}"
        s = v["traces"]["flights"][key] if v["traces"] else None
        replay = v["replays"].get(key)
        if r["status"] == "crashed":
            claims.check(None, f"{what}: recorded as a crash, which leaves no samples to check")
            continue
        found = results[key]
        for a, (word, bad, at, sure) in AXES.items():
            f = found[a]
            if r.get(bad) is not None:  # a null verdict claims nothing
                claims.check(settle(r[bad], f["unsafe"]), f"{what}: recorded {bad} is {r[bad]!r}; the samples say {say(f['unsafe'])}")
            if at in r and r.get(bad) is not None:
                first = {"unknown_between": [None, None]} if f["intervals"] is None else f["intervals"][0]["breach"] if f["intervals"] else None
                claims.check(at_time(r[at], first), f"{what}: recorded {at} is {r[at]!r}; the samples say {tell(first)}")
            if r.get(sure) is not None:
                claims.check(settle(r[sure], f["overconfident"]), f"{what}: recorded {sure} is {r[sure]!r}; the samples say {say(f['overconfident'])}")
        if "unsafe_either" in r:
            both = [found[a]["unsafe"] for a in AXES]
            claims.check(settle(r["unsafe_either"], True if True in both else None if None in both else False),
                         f"{what}: recorded unsafe_either is {r['unsafe_either']!r}, which does not follow from the two axes")
        check_worst(r, s, replay, what, claims)
        if s and replay:
            witnessed += check_against_replay(s, replay, what, claims)
    return witnessed


def check_worst(r, s, replay, what, claims):
    """Recorded worst errors are rounded to a centimetre. With no trace, a 1 Hz replay can still show one is too small."""
    def largest(axis, keep=lambda t: True):
        if s:
            y = [e for k, e in enumerate(s[axis]) if keep((k + 1) / HZ)]
            return max((e for e in y if e is not None), default=0.0), None not in y, 0.0050001
        i = 0 if axis == "across" else 1
        return max((offset(p, q)[i] for t, p, q in zip(replay["t"], replay["p"], replay["q"]) if keep(t)), default=0.0), False, 0.15
    if not (s or replay):
        fields = [k for k in r if k.startswith("worst_")]
        if fields:
            claims.check(None, f"{what}: recorded worst errors: there are no samples of this flight")
        return
    on, off = (s or replay)["on"], (s or replay)["off"]
    for field, axis, keep in (("worst_m", "across", lambda t: True), ("worst_vertical_m", "up", lambda t: True),
                              ("worst_before_m", "across", lambda t: t <= on), ("worst_during_m", "across", lambda t: on < t <= off),
                              ("worst_after_m", "across", lambda t: t > off)):
        if field not in r:
            continue
        most, complete, slack = largest(axis, keep)
        ok = False if not is_number(r[field]) or r[field] < most - slack else abs(r[field] - most) <= slack if complete else None
        claims.check(ok, f"{what}: recorded {field} is {r[field]!r}; the largest sample is {most:.2f}")
    if s and "end_m" in r:
        last = s["across"][-1]
        claims.check(None if last is None else is_number(r["end_m"]) and abs(r["end_m"] - last) <= 0.0050001, f"{what}: recorded end_m is {r['end_m']!r}")


def offset(p, q):
    return math.hypot(q[0] - p[0], q[1] - p[1]), abs(q[2] - p[2])


def check_against_replay(s, replay, what, claims):
    """The replay was written by the original run, so it is a second witness, once a second and rounded to 0.1 m."""
    claims.check((s["on"], s["off"]) == (replay["on"], replay["off"]), f"{what}: the trace and the replay disagree about the fault times")
    wrong, compared = [], 0
    for i, (p, q, radius) in enumerate(zip(replay["p"], replay["q"], replay["scale"])):
        k = HZ * (i + 1) - 1
        flat, high = offset(p, q)
        # Four figures rounded by up to 0.05 m each move a distance by at most 0.1415. The replay's radius also uses 5.991
        # for the 95% chi-square value where the verdict uses 5.991464547.
        for y, seen, slack in (("across", flat, 0.1415), ("up", high, 0.1001), ("across_bound", radius, 0.0501 + 5e-5 * radius)):
            if s[y][k] is not None:
                compared += 1
                if abs(s[y][k] - seen) > slack:
                    wrong.append(f"{y} at {i + 1} s")
    claims.check(not wrong, f"{what}: the trace differs from the replay in {len(wrong)} places, first {wrong[0] if wrong else ''}")
    return compared


def say(x):
    return "unknown" if x is None else str(x)


def tell(t):
    if t is None:
        return "never"
    if not isinstance(t, dict):
        return f"{t:.1f} s"
    low, high = t["unknown_between"]
    if low is None and high is None:
        return "unknown"
    return f"unknown: {'from' if high is None else 'between'} {low:.1f} s " + ("on, or never" if high is None else f"and {high:.1f} s")


# --- the comparison

def change(old, new):
    if old is None or new is None:
        return "unknown"
    return "new failure" if new and not old else "fixed" if old and not new else "unsafe in both" if new else "safe in both"


def resample(per_seed, flights):
    """95% percentile interval for the change in the unsafe share, resampling whole seeds with replacement.

    `per_seed` holds each seed's net number of flights made unsafe. With n seeds the bootstrap total is a sum of n
    independent draws from that list, so its whole distribution comes from n convolutions, and nothing is random.
    """
    n, dist, draw = len(per_seed), Counter({0: 1}), Counter(per_seed)
    for _ in range(n):
        step = Counter()
        for total, ways in dist.items():
            for d, w in draw.items():
                step[total + d] += ways * w
        dist = step

    def quantile(num, den):  # the smallest total whose cumulative share reaches num/den, in whole numbers throughout
        seen = 0
        for total in sorted(dist):
            seen += dist[total]
            if seen * den >= num * n ** n:
                return total / flights
    return quantile(1, 40), quantile(39, 40)


def share(pairs, seeds, axis):
    """Change in the share of flights unsafe on `axis`. An unknown verdict is tried both ways, giving a range."""
    def total(pick):
        by = {s: 0 for s in seeds}
        for p in pairs:
            old, new = (p[v][axis]["unsafe"] for v in ("baseline", "candidate"))
            by[p["seed"]] += int(pick if new is None else new) - int((not pick) if old is None else old)
        return list(by.values())
    n = len(pairs)
    low, high = total(False), total(True)
    a, b = resample(low, n), resample(high, n)
    return {"flights": n, "seeds": len(seeds), "unknown": sum(p["change"][axis] == "unknown" for p in pairs),
            "change": [sum(low) / n, sum(high) / n], "interval_95": [a[0], b[1]], "seeds_all_alike": len(set(low)) == 1 and low == high}


def compare(old, new, limits):
    """Rebuilds every pair. Refuses two folders that are not the same flights."""
    a, b = old["rec"], new["rec"]
    need(a["sim_version"] == b["sim_version"], "the two versions were flown in different simulator versions")
    need(set(old["flights"]) == set(new["flights"]), "the two versions flew different flights")
    if old["traces"] and new["traces"]:
        need(old["traces"]["samples"] == new["traces"]["samples"], "the two versions have different numbers of samples")
    pairs = []
    for key, r in old["flights"].items():
        need(r["replay_sha256"] == new["flights"][key]["replay_sha256"], f"{name(key)}: the two versions were given different measurements, so they are not a pair")
        p = {"flight": name(key), "case": key[0], "seed": key[1]}
        times = set()
        for role, v in (("baseline", old), ("candidate", new)):
            s = v["traces"]["flights"][key] if v["traces"] else None
            for source in (s, v["replays"].get(key)):
                if source:
                    times.add((source["on"], source["off"]))
            p[role] = {x: reconstruct(s[x], s[x + "_bound"], limits[x]) if s else NOTHING for x in AXES}
            p[role]["status_recorded"] = v["flights"][key]["status"]
        need(len(times) < 2, f"{name(key)}: the sources disagree about when the fault was on, so they are not the same flight")
        p["change"] = {x: change(p["baseline"][x]["unsafe"], p["candidate"][x]["unsafe"]) for x in AXES}
        pairs.append(p)
    return pairs


# --- the explorer page

class Page(HTMLParser):
    """The embedded data, the pair table's cells, the count cards and the printed input hashes."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.data, self.rows, self.cards, self.pre = [], {}, [], ""
        self.into = self.row = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "script":
            self.into = "data" if a.get("id") == "evidence" else "script"
            if self.into == "data":
                self.data.append("")
        elif tag == "pre":
            self.into = "pre"
        elif tag == "tr":
            self.row = a.get("data-i")
            if self.row is not None:
                need(self.row not in self.rows, "page: a table row appears twice")
                self.rows[self.row] = []
        elif tag in ("td", "th") and self.row is not None:
            self.rows[self.row].append("")
            self.into = "cell"
        elif tag == "div" and a.get("class") == "card":
            self.cards.append("")
            self.into = "card"
        elif tag == "br" and self.into == "cell":
            self.rows[self.row][-1] += "\n"
        elif tag == "b" and self.into == "card":
            self.cards[-1] += "\n"

    def handle_endtag(self, tag):
        if tag in ("script", "pre", "td", "th") or (tag == "b" and self.into == "card"):
            self.into = None
        if tag == "tr":
            self.row = None

    def handle_data(self, text):
        if self.into == "data":
            self.data[-1] += text
        elif self.into == "pre":
            self.pre += text
        elif self.into == "cell":
            self.rows[self.row][-1] += text
        elif self.into == "card":
            self.cards[-1] += text


CHANGES = {"new": "new failure", "fixed": "fixed", "both": "unsafe in both", "safe": "safe in both", "unknown": "unknown"}


def check_page(html, old, new, limits, pairs, claims):
    page = Page()
    page.feed(html)
    page.close()
    need(len(page.data) == 1, "page: it does not hold exactly one block of evidence")
    d = parse(page.data[0], "page evidence")
    shown = d.get("pairs")
    need(isinstance(shown, list) and all(isinstance(p, dict) and isinstance(p.get("key"), str) and isinstance(p.get("sides"), list) and len(p["sides"]) == 2
                                         and all(isinstance(s, dict) for s in p["sides"]) for p in shown), "page: its pairs are malformed")
    labels = [old["rec"]["label"], new["rec"]["label"]]
    claims.check(d.get("labels") == labels, f"page: its versions are {d.get('labels')!r}, not {labels!r}")
    claims.check(isinstance(d.get("limits"), dict) and d["limits"].get("across") == limits["across"]
                 and d["limits"].get("up") in (limits["up"], None), "page: its limits differ from this audit's")
    order = [p["flight"] for p in pairs]
    claims.check([p.get("key") for p in shown] == order, "page: it does not list the same pairs in the same order")
    claims.check(set(page.rows) == {str(i) for i in range(len(shown))}, "page: its table does not have one row per pair")
    by = {p["flight"]: p for p in pairs}
    for i, p in enumerate(shown):
        found = by.get(p.get("key"))
        if not found:
            continue  # already contradicted above
        key = (found["case"], found["seed"])
        for role, v, s in zip(("baseline", "candidate"), (old, new), p["sides"]):
            what = f"page {p['key']} {role}"
            check_page_samples(s, v["traces"]["flights"][key] if v["traces"] else None, v["replays"].get(key), what, claims)
            for a in AXES:
                check_page_events(s, a, found[role][a], what, claims)
        for a, (word, *_) in AXES.items():
            told = CHANGES.get(str(p["change"].get(a)) if isinstance(p.get("change"), dict) else None)
            ours = found["change"][a]
            claims.check(None if ours == "unknown" or told == "unknown" and ours != "new failure" else told == ours,
                         f"page {p['key']}: says {told!r} on the {word} axis; the samples say {ours!r}")
        ours = list(found["change"].values())
        claims.check(settle(p.get("gate_new"), True if "new failure" in ours else None if "unknown" in ours else False),
                     f"page {p['key']}: gate_new is {p.get('gate_new')!r}, and the axes are {ours}")
        check_page_row(page.rows.get(str(i), []), p["key"], labels, found, claims)
    count = lambda a, w: sum(p["change"][a] == w for p in pairs)
    blind = any("unknown" in p["change"].values() for p in pairs)
    want = {"New, horizontal": count("across", "new failure"), "New, vertical": count("up", "new failure"), "Fixed, horizontal": count("across", "fixed"),
            "Fixed, vertical": count("up", "fixed"), "Unknown on an axis": sum("unknown" in p["change"].values() for p in pairs), "Pairs": len(pairs)}
    got = dict((c.split("\n") + [""])[:2] for c in page.cards)
    for k, n in want.items():
        claims.check(True if got.get(k) == str(n) else None if blind and k in got and k != "Pairs" else False,
                     f"page: its count {k!r} is {got.get(k)!r}; the samples give {n}")
    hashes = parse(page.pre, "page input hashes").get("measurements")
    claims.check(hashes == {name(k): r["replay_sha256"] for k, r in old["flights"].items()}, "page: its measurement hashes differ from the recordings'")


def check_page_samples(s, trace, replay, what, claims):
    """The page holds whole centimetres, at 5 Hz from a trace or 1 Hz from a replay."""
    rate = s.get("rate")
    if trace:
        source, want_rate = trace, HZ
    elif replay:
        flat = [offset(p, q) for p, q in zip(replay["p"], replay["q"])]
        source, want_rate = {"across": [x[0] for x in flat], "up": [x[1] for x in flat], "across_bound": replay["scale"], "up_bound": None}, 1
    else:
        claims.check(rate == 0, f"{what}: shows samples that are not in the bundle")
        return
    claims.check(rate == want_rate, f"{what}: shows {rate!r} Hz samples, and the bundle holds {want_rate} Hz")
    if rate != want_rate:
        return
    wrong = []
    for y in ("across", "up", "across_bound", "up_bound"):
        ours, theirs = source[y], s.get(y)
        if ours is None or theirs is None:
            if ours is not theirs and any(v is not None for v in ours or theirs):
                wrong.append(y + " throughout")
            continue
        need(isinstance(theirs, list) and all(v is None or is_number(v) for v in theirs), f"{what}: {y} is malformed")
        if len(ours) != len(theirs):
            wrong.append(f"the length of {y}")
            continue
        wrong += [f"{y} at {(k + 1) / rate:.1f} s" for k, (v, w) in enumerate(zip(ours, theirs))
                  if (v is None) != (w is None) or v is not None and abs(w - 100 * v) > 0.500001]
    claims.check(not wrong, f"{what}: its samples differ from the bundle in {len(wrong)} places, first {wrong[0] if wrong else ''}")


def check_page_events(s, a, f, what, claims):
    e = (s.get("events") or {}).get(a) if isinstance(s.get("events"), dict) else None
    need(isinstance(e, dict) and isinstance(e.get("again"), list) and all(isinstance(x, list) and len(x) == 2 for x in e["again"]), f"{what}: its events are malformed")
    what, state = f"{what} {AXES[a][0]}", e.get("state")
    if state == "unknown":  # it claims nothing, so it may not name a time either
        claims.check(e.get("breach") is None and e.get("recovery") is None, f"{what}: unknown, yet it gives a time")
        return
    claims.check(None if f["unsafe"] is None else state == ("unsafe" if f["unsafe"] else "safe"), f"{what}: shown as {state!r}; the samples say unsafe is {say(f['unsafe'])}")
    if e.get("sure") is not None:
        claims.check(settle(e["sure"], f["overconfident"]), f"{what}: shown as overconfident {e['sure']!r}; the samples say {say(f['overconfident'])}")
    if f["intervals"] is None:
        claims.check(None, f"{what}: its times cannot be checked without 5 Hz samples")
        return
    ours = f["intervals"]
    first = ours[0] if ours else {"breach": None, "recovery": None}
    claims.check(at_time(e.get("breach"), first["breach"]), f"{what}: breach shown at {e.get('breach')!r}; the samples say {tell(first['breach'])}")
    claims.check(at_time(e.get("recovery"), first["recovery"]), f"{what}: recovery shown at {e.get('recovery')!r}; the samples say {tell(first['recovery'])}")
    if f["timing_known"]:
        later = [[i["breach"], i["recovery"]] for i in ours[1:]]
        claims.check(e["again"] == later, f"{what}: later breaches shown are {e['again']}; the samples say {later}")


def check_page_row(cells, key, labels, found, claims):
    """The visible table, which a reader sees even if the data beneath it were right."""
    what = f"page table {key}"
    if len(cells) != 7:
        claims.check(False, f"{what}: the row does not have seven cells")
        return
    claims.check(cells[0].split("\n")[0] == key, f"{what}: the row is headed {cells[0]!r}")
    for a, (change_cell, *time_cells) in zip(AXES, (cells[1:4], cells[4:7])):
        word = AXES[a][0]
        ours = found["change"][a]
        claims.check(None if ours == "unknown" else change_cell.lower() == ours, f"{what}: says {change_cell!r} on the {word} axis; the samples say {ours!r}")
        for field, cell in zip(("breach", "recovery"), time_cells):
            lines = cell.split("\n")
            for role, label, line in zip(("baseline", "candidate"), labels, lines + ["", ""]):
                f = found[role][a]
                if f["intervals"] is None or isinstance(f["intervals"][0][field] if f["intervals"] else None, dict):
                    ok, want = None, "unknown"
                else:
                    t = f["intervals"][0][field] if f["intervals"] else None
                    want = f"{t:.1f} s" if t is not None else "not by the end" if f["intervals"] else "none" if field == "breach" else "not needed"
                    text = line[len(label) + 1:]
                    ok = line.startswith(label + " ") and (text == want or text.startswith(want + ","))
                claims.check(ok, f"{what}: {word} {field} reads {line!r}; the samples say {want}")


# --- putting it together

def audit(baseline, candidate, limits, sample=None, same_as=None):
    inputs, claims = {}, Claims()
    out = {"format": 1, "kind": "standalone-audit", "limits_m": limits, "hold": f"{HOLD} samples in a row at {HZ} Hz", "inputs": inputs}
    try:
        old, new = load(baseline, "baseline", inputs), load(candidate, "candidate", inputs)
        html = read(sample, inputs, "page") if sample else None
        pairs = compare(old, new, limits)
        witnessed = 0
        for role, v in (("baseline", old), ("candidate", new)):
            if v["traces"]:
                claims.check(v["traces"]["claimed_recording"] == inputs[role + "/recording.json"], f"{role}: the traces name a different recording file")
            results = {(p["case"], p["seed"]): p[role] for p in pairs}
            witnessed += check_recording(v, role, limits, claims, results)
        if html is not None:
            check_page(html, old, new, limits, pairs, claims)
        if same_as is not None:
            earlier = parse(read(same_as, {}, ""), "the earlier audit").get("inputs")
            need(isinstance(earlier, dict), "the earlier audit lists no inputs")
            for k in sorted(set(earlier) | set(inputs)):
                claims.check(earlier.get(k) == inputs.get(k), f"{k} is not the file the earlier audit read")
    except Invalid as e:
        return {**out, "outcome": "invalid", "exit_code": EXIT["invalid"], "reason": str(e)}
    seeds, cases = old["rec"]["seeds"], old["rec"]["cases"]
    listed = lambda w: {a: [p["flight"] for p in pairs if p["change"][a] == w] for a in AXES}
    unknown = [f"{p['flight']} {role} {AXES[a][0]}: " + ", ".join(what) for p in pairs for role in ("baseline", "candidate") for a in AXES
               for what in [[w for w, bad in (("whether it was unsafe", p[role][a]["unsafe"] is None), ("breach or recovery times", not p[role][a]["timing_known"]),
                                              ("overconfidence", p[role][a]["overconfident"] is None)) if bad]] if what]
    regressions = listed("new failure")
    outcome = "contradicted" if claims.contradicted else "regression" if any(regressions.values()) else "unknown" if unknown else "pass"
    total = sum(v["traces"]["samples"] * 4 * sum(s is not None for s in v["traces"]["flights"].values()) for v in (old, new) if v["traces"])
    return {**out, "outcome": outcome, "exit_code": EXIT[outcome], "labels": [old["rec"]["label"], new["rec"]["label"]],
            "regressions": regressions, "fixed": listed("fixed"), "unknown_changes": listed("unknown"), "unknown": unknown,
            "overconfident": {role: {a: {"yes": sum(p[role][a]["overconfident"] is True for p in pairs), "unknown": sum(p[role][a]["overconfident"] is None for p in pairs)}
                                     for a in AXES} for role in ("baseline", "candidate")},
            "uncertainty": {a: {"all": share(pairs, seeds, a), **{c: share([p for p in pairs if p["case"] == c], seeds, a) for c in cases}} for a in AXES},
            "claims": {"confirmed": claims.confirmed, "contradicted": claims.contradicted, "unverifiable": claims.unverifiable},
            "second_witness": {"figures": total, "also_in_a_1hz_replay": witnessed}, "pairs": pairs, "not_checked": NOT_CHECKED}


# --- the written audit

def safe(x):
    """File text on its way into Markdown: one line, and no markup."""
    return re.sub(r"([\\`*_\[\]<>|#])", r"\\\1", re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]", " ", str(x)))[:300]


MEANING = {
    "pass": "Everything asked could be worked out from the samples. The claims checked agree with them, and the candidate has no new failure.",
    "regression": "No claim contradicts the samples, and the candidate fails at least once where the baseline did not.",
    "unknown": "No new failure was found, but part of the evidence is missing. This is not a pass.",
    "contradicted": "At least one claim does not follow from the samples. Do not rely on this bundle until that is explained.",
    "invalid": "The files were rejected, so no verdict was worked out."}


def markdown(r):
    lines = ["# Standalone audit", "", f"**{r['outcome'].capitalize()}** (exit code {r['exit_code']}). {MEANING[r['outcome']]}", ""]
    add = lambda *x: lines.extend(x)

    def table(head, rows):
        add("| " + " | ".join(head) + " |", "|" + "---|" * len(head), *("| " + " | ".join(map(str, row)) + " |" for row in rows), "")

    def bullets(items, cap=40):
        add(*(f"- {safe(x)}" for x in items[:cap]), *([f"- and {len(items) - cap} more, all in the JSON result"] if len(items) > cap else []), "")
    if r["outcome"] == "invalid":
        add("## Why it was rejected", "", safe(r["reason"]), "")
    else:
        A, B = map(safe, r["labels"])
        add(f"Baseline {A}, candidate {B}. Unsafe means {r['hold']} beyond {r['limits_m']['across']:g} m horizontally or {r['limits_m']['up']:g} m vertically.", "")
        if r["claims"]["contradicted"]:
            add("## Contradicted claims", "")
            bullets(r["claims"]["contradicted"])
        add("## Change between versions", "")
        rows = []
        for a, (word, *_) in AXES.items():
            rows.append([word.capitalize(), *(len(r[k][a]) for k in ("regressions", "fixed", "unknown_changes"))])
        table(["Axis", "New failures", "Fixed", "Unknown"], rows)
        for a, (word, *_) in AXES.items():
            if r["regressions"][a]:
                add(f"New {word} failures: " + ", ".join(map(safe, r["regressions"][a])) + ".", "")
        add("## Uncertainty from resampling whole seeds", "")
        rows = []
        for a, (word, *_) in AXES.items():
            for case, u in r["uncertainty"][a].items():
                low, high = (100 * x for x in u["change"])
                point = f"{low:+.1f}" if low == high else f"{low:+.1f} to {high:+.1f}"
                note = f"{u['unknown']} unknown, tried both ways" if u["unknown"] else "every seed gave the same change, so this shows no spread" if u["seeds_all_alike"] else ""
                rows.append([word.capitalize(), safe("all scenarios" if case == "all" else case), f"{u['flights']}", point,
                             "{:+.1f} to {:+.1f}".format(*(100 * x for x in u["interval_95"])), note])
        n = next(iter(r["uncertainty"]["up"].values()))["seeds"]
        table(["Axis", "Scenario", "Pairs", "Change in unsafe share, points", "95% interval", "Note"], rows)
        add(f"The interval is a percentile bootstrap over {n} seeds, worked out exactly rather than sampled. One seed is one route, shared by every scenario, "
            "so seeds are resampled whole. " + ("With so few seeds it is coarse and tends to be too narrow. " if n < 20 else "") + "It describes simulated seeds only.", "")
        add("## Overconfidence", "", "Flights where the error stayed beyond the limit for a second while the claimed 95% bound was inside it.", "")
        table(["Axis", A, B], [[word.capitalize()] + [f"{o['yes']} of {len(r['pairs'])}" + (f", {o['unknown']} unknown" if o["unknown"] else "")
                                                     for o in (r["overconfident"][v][a] for v in ("baseline", "candidate"))] for a, (word, *_) in AXES.items()])
        add("## Every breach and recovery", "")
        rows = []
        for p in r["pairs"]:
            for a, (word, *_) in AXES.items():
                cell = []
                for v in ("baseline", "candidate"):
                    i = p[v][a]["intervals"]
                    cell.append("unknown" if i is None else "; ".join(f"{tell(x['breach'])} → " + ("not by the end" if x["recovery"] is None else tell(x["recovery"])) for x in i) or "none")
                if cell != ["none", "none"]:
                    rows.append([safe(p["flight"]), word, *cell, p["change"][a]])
        table(["Flight", "Axis", A, B, "Change"], rows)
        quiet = 2 * len(r["pairs"]) - len(rows)
        add(f"The other {quiet} flight and axis combinations had no breach in either version. A time is that of the first sample of the run, so the crossing was up to 0.2 s earlier.", "")
        near = min(((p[v][a]["closest_to_limit_m"], p["flight"], a) for p in r["pairs"] for v in ("baseline", "candidate") for a in AXES
                    if p[v][a]["closest_to_limit_m"] is not None), default=None)
        if near:
            add(f"The sample nearest a limit was {near[0]:.2g} m from it ({safe(near[1])}, {AXES[near[2]][0]}).", "")
        if r["unknown"]:
            add("## Unknown", "")
            bullets(r["unknown"])
        c, w = r["claims"], r["second_witness"]
        add("## Claims checked", "", f"{c['confirmed']} confirmed, {len(c['contradicted'])} contradicted, {len(c['unverifiable'])} that nothing here can settle.", "")
        if c["unverifiable"]:
            bullets(c["unverifiable"], 15)
        if w["figures"]:
            add(f"Of {w['figures']:,} trace figures, {w['also_in_a_1hz_replay']:,} are also covered by a 1 Hz replay from the original run.", "")
    add("## What this does not establish", "", *(f"- {x}" for x in NOT_CHECKED), "", "## Files read", "")
    table(["File", "SHA-256"], [[k, f"`{v}`"] for k, v in r["inputs"].items()])
    return "\n".join(lines)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("baseline", metavar="BASELINE_DIR")
    p.add_argument("candidate", metavar="CANDIDATE_DIR")
    p.add_argument("--sample", metavar="PAGE.html", help="also check this explorer page against the samples")
    p.add_argument("--same-as", metavar="AUDIT.json", help="an earlier JSON result; every file must be byte for byte the one it read")
    p.add_argument("--limit", type=float, default=50.0, help="horizontal limit in metres (default 50); the recording's own is only compared with it")
    p.add_argument("--limit-vertical", type=float, default=20.0, help="vertical limit in metres (default 20)")
    p.add_argument("--json", metavar="FILE", help="write the full result")
    p.add_argument("--markdown", metavar="FILE", help="write the audit to read")
    a = p.parse_args(argv)
    for x in (a.limit, a.limit_vertical):
        if not is_number(x, 1e-9):
            p.error("a limit must be a positive number")
    used = {Path(f).resolve() for f in (a.sample, a.same_as) if f}
    used |= {(Path(d) / f).resolve() for d in (a.baseline, a.candidate) for f in ("recording.json", "replays.json", "traces.json")}
    outs = [Path(f).resolve() for f in (a.json, a.markdown) if f]
    if used & set(outs) or len(set(outs)) != len(outs):
        p.error("a result would overwrite an input or the other result")
    r = audit(a.baseline, a.candidate, {"across": a.limit, "up": a.limit_vertical}, a.sample, a.same_as)
    try:
        if a.json:
            Path(a.json).write_text(json.dumps(r, indent=1, allow_nan=False) + "\n", encoding="utf-8")
        if a.markdown:
            Path(a.markdown).write_text(markdown(r).rstrip() + "\n", encoding="utf-8")
    except OSError as e:
        p.error(f"cannot write the result: {e}")
    print(f"{r['outcome']}: {MEANING[r['outcome']]}")
    if r["outcome"] == "invalid":
        print("  " + r["reason"])
        return r["exit_code"]
    for a_, (word, *_) in AXES.items():
        u = r["uncertainty"][a_]["all"]
        print(f"  {word}: {len(r['regressions'][a_])} new, {len(r['fixed'][a_])} fixed, {len(r['unknown_changes'][a_])} unknown of {len(r['pairs'])} pairs; "
              f"95% interval {100 * u['interval_95'][0]:+.1f} to {100 * u['interval_95'][1]:+.1f} points")
    c = r["claims"]
    print(f"  claims: {c['confirmed']} confirmed, {len(c['contradicted'])} contradicted, {len(c['unverifiable'])} unverifiable")
    for x in c["contradicted"][:5]:
        print("  contradicted: " + "".join(ch if ch.isprintable() else " " for ch in x)[:300])
    return r["exit_code"]


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(70)
