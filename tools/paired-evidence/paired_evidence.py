#!/usr/bin/env python3
"""Check which archived deadreckon release pairs can be compared, and what stops the rest.

Offline and read only. The rules are in RULES.md. The archive is untrusted input.
"""
import argparse
import base64
import hashlib
import html
import io
import json
import math
import os
import re
import statistics
import sys
import zipfile
from collections import Counter
from pathlib import Path

PINNED = "81b2bc6a034eaf46268cac769430bc3af374a4bdcabfe0f3e9821e8e19f444f1"
VARIABLE = "DEADRECKON_SITL_ARCHIVE"
USUAL = "docs/data/sitl-releases.zip"
MAX_ARCHIVE, MAX_MEMBER, MAX_INFLATED = 32 << 20, 16 << 20, 256 << 20
LIMITS = {"fault_window_s": 150, "start_s": 1, "window_s": 1, "across_m": 50, "height_m": 20, "peak_slack_m": 0.15}
MEDIAN_SLACK = 0.0051
EPS = 1e-6  # absorbs binary rounding, so that exactly 50 m apart still counts as 50 m

QUESTIONS = [
    ("verdict", "route", "Did the breach verdict change?"),
    ("peak", "route", "Did the largest error across change?"),
    ("notice", "route", "Did it notice the fault sooner?"),
    ("track", "route", "Do the two archived flights differ second by second?"),
    ("cause", "pair", "Is a difference due to the flight code?"),
]
ASKED = [q for q, scope, _ in QUESTIONS if scope == "route"]
EVERY = " ".join(ASKED)

# id, group, scope, meaning, effect if it differs, effect if it is missing, what is wrong in plain words.
# "verdict?" means the effect on the verdict is dropped when every repeat breached on both sides.
CHECKS = [
    ("recorder", "provenance", "pair", "Both were recorded with the same deadreckon version.",
     "blocks " + EVERY, "", "the recorder versions differ"),
    ("environment", "provenance", "pair", "Same Python, numpy and platform.",
     "limits " + EVERY, "", "Python, numpy or the platform differs"),
    ("simulator", "provenance", "pair", "Same simulator, with a version number.",
     "blocks cause " + EVERY, "blocks cause", "the simulator is not shown to be the same"),
    ("target", "provenance", "pair", "Same kind of vehicle and estimator.",
     "blocks " + EVERY, "", "the vehicles or estimators differ"),
    ("defaults", "provenance", "pair", "The default settings of each release.",
     "", "blocks cause", "the archive does not hold default settings"),
    ("dates", "provenance", "pair", "When the flights were made. Noted only.",
     "", "", "the archive does not hold flight dates"),
    ("overrides", "settings", "pair", "Same settings changed from their defaults.",
     "blocks cause " + EVERY, "", "the changed settings differ"),
    ("limits", "settings", "pair", "Same breach limits across and in height.",
     "blocks verdict", "", "the breach limits differ"),
    ("repeats", "settings", "pair", "Same number of flights for every route.",
     "blocks verdict; limits peak", "", "the number of repeats differs"),
    ("speedup", "settings", "pair", "Same simulation speed.",
     "limits " + EVERY, "", "the simulation speeds differ"),
    ("matched", "settings", "route", "Both releases have this scenario and route.",
     "", "blocks " + EVERY, "only one release has the route"),
    ("mission", "settings", "route", "Both flew the same mission file.",
     "blocks " + EVERY, "", "the mission files differ"),
    ("flown", "settings", "route", "Every repeat was flown on both sides.",
     "", "blocks " + EVERY, "some repeats were not flown"),
    ("fault_start", "timeline", "route", "The fault starts at most 1 s apart.",
     "blocks " + EVERY, "limits " + EVERY, "the fault does not start at the same time"),
    ("place", "timeline", "route",
     "When the fault starts, the aircraft are at most 50 m apart across and 20 m in height.",
     "blocks " + EVERY, "limits " + EVERY, "the two aircraft were not in the same place when the fault started"),
    ("window", "timeline", "route", "The fault lasts equally long, to 1 s.",
     "blocks peak verdict?; limits track", "limits peak verdict?", "the fault does not last equally long"),
    ("clock", "timeline", "route", "Both tracks are sampled at the same times.",
     "blocks track", "", "the tracks are sampled at different times"),
    ("tracks", "channels", "route", "Both have a second-by-second track.",
     "", "blocks track", "at least one side has no track"),
    ("position", "channels", "route", "Neither lost its position within 150 s of the fault's start.",
     "", "blocks peak verdict?; limits track", "a position was lost within 150 s of the fault's start"),
    ("notice", "channels", "route", "Both have a time at which the fault was noticed.",
     "", "blocks notice", "at least one side has no notice time"),
    ("other_flights", "channels", "route", "There are no further repeats without a track.",
     "", "limits peak notice", "most repeats have no track or notice time"),
    ("agreement", "channels", "route", "On each side all repeats breached, or none did.",
     "blocks verdict", "", "repeats of one route disagree"),
]
ORDER = [c[0] for c in CHECKS]
ROUTE_CHECKS = [c[0] for c in CHECKS if c[2] == "route"]
WRONG = {c[0]: c[6] for c in CHECKS}


def effects(text):
    """"blocks peak verdict?; limits track" as {question: (effect, dropped when all breached)}."""
    return {q.rstrip("?"): (part.split()[0], q.endswith("?")) for part in text.split(";") for q in part.split()[1:]}


EFFECTS = {(c[0], status): effects(text) for c in CHECKS for status, text in (("ok", ""), ("differs", c[4]), ("missing", c[5]))}


class Rejected(Exception):
    def __init__(self, code, reason):
        super().__init__(reason)
        self.code = code


def no(code, reason):
    raise Rejected(code, reason)


def show(value):
    """Untrusted value as one short ASCII line."""
    try:
        text = json.dumps(value)
    except RecursionError:
        return "a deeply nested value"
    return text if len(text) <= 90 else text[:87] + "..."


# --- reading

def parse(raw, name):
    def unique(pairs):
        for key, n in Counter(k for k, _ in pairs).items():
            if n > 1:
                no("ambiguous-key", f"{name} gives the key {show(key)} {n} times")
        return dict(pairs)

    def number(text):
        if len(text) > 40 or not math.isfinite(float(text)):
            no("archive", f"{name} holds {show(text)}, which is not a finite number of sensible length")
        return float(text) if re.search("[.eE]", text) else int(text)

    def constant(text):
        no("archive", f"{name} holds {text}, which is not a finite number")

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique, parse_float=number, parse_int=number,
                          parse_constant=constant)
    except (ValueError, RecursionError) as error:
        no("archive", f"{name} is not UTF-8 JSON ({type(error).__name__})")


def members(data):
    """{folder: {file: content}}, read in memory with sizes checked before anything is inflated."""
    if len(data) > MAX_ARCHIVE:
        no("archive", f"the archive is {len(data)} bytes, over the limit of {MAX_ARCHIVE}")
    found = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = z.infolist()
            seen = {}
            for info in infos:
                plain = info.filename.casefold()
                if plain in seen:
                    no("ambiguous-key", f"two zip members are named {show(seen[plain])} and {show(info.filename)}")
                seen[plain] = info.filename
            for info in infos:
                name = info.filename
                if not re.fullmatch(r"[a-z0-9.-]+/(recording|replays|comparison)\.json", name) or name != info.orig_filename:
                    no("archive", f"unexpected member {show(info.orig_filename)}")
                if info.flag_bits & 1:
                    no("archive", f"{name} is encrypted")
                if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    no("archive", f"{name} uses compression method {info.compress_type}, expected 0 or 8")
                if info.file_size > MAX_MEMBER:
                    no("archive", f"{name} is {info.file_size} bytes, over the limit of {MAX_MEMBER}")
            if sum(i.file_size for i in infos) > MAX_INFLATED:
                no("archive", f"the members add up to more than {MAX_INFLATED} bytes")
            for info in infos:
                with z.open(info) as member:
                    raw = member.read(MAX_MEMBER + 1)
                if len(raw) != info.file_size:
                    no("archive", f"{info.filename} has {len(raw)} bytes, expected {info.file_size}")
                folder, file = info.filename.split("/")
                found.setdefault(folder, {})[file] = parse(raw, info.filename)
    except Rejected:
        raise
    except Exception as error:  # zipfile raises many types on damaged input
        no("archive", f"not a readable zip, or damaged ({type(error).__name__})")
    return found


# --- keys and identity

RELEASE = re.compile(r"([a-z0-9]+(?:-[a-z0-9]+)*)-((?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*))*)")
WORD = r"[a-z][a-z0-9_]*"
VALUE = r"(?:-?(?:0|[1-9][0-9]*)(?:\.[0-9]*[1-9])?|" + WORD + ")"
SCENARIO = re.compile(f"{WORD}(?::{WORD}={VALUE}(?:,{WORD}={VALUE})*)?")


def check_scenario(text, where):
    if type(text) is not str:
        no("format", f"{where}: a scenario is {show(text)}, expected text")
    plain = len(text) <= 200 and SCENARIO.fullmatch(text)
    settings = [part.split("=") for part in text.partition(":")[2].split(",")] if plain and ":" in text else []
    keys = [s[0] for s in settings]
    if not plain or keys != sorted(set(keys)) or any(s[1] in ("-0", "nan", "inf", "infinity") for s in settings):
        no("ambiguous-key", f"{where}: scenario {show(text)} is not in plain form, such as \"drift:accel=0.1,speed=3\"")


def check_route(text, where):
    if type(text) in (int, float):
        no("ambiguous-key", f"{where}: route {show(text)} is written as a number, expected text such as \"1\"")
    if type(text) is not str:
        no("format", f"{where}: a route is {show(text)}, expected a string of digits")
    if not re.fullmatch("[1-9][0-9]{0,17}", text):
        no("ambiguous-key", f"{where}: route {show(text)} is not in plain form, such as \"1\"")


def version(folder):
    numbers = [int(n) for n in RELEASE.fullmatch(folder)[2].split(".")]
    while numbers and numbers[-1] == 0:  # 1.2 and 1.2.0 are the same number
        numbers.pop()
    return numbers


def resolve_pairs(files):
    """[(pair folder, older folder, newer folder)], or a rejection if any folder can be read in two ways."""
    recorded = [f for f in sorted(files) if set(files[f]) - {"comparison.json"}]
    for folder in recorded:
        if not RELEASE.fullmatch(folder) or len(folder) > 200:
            no("archive", f"unexpected folder {show(folder)}, expected product-version")
        for file in ("recording.json", "replays.json"):
            if file not in files[folder]:
                no("identity", f"recording {folder} has no {file}")
    pairs, uses = [], Counter()
    for name in sorted(f for f in files if "comparison.json" in files[f]):
        splits = [(name[:m.start()], name[m.start() + 4:]) for m in re.finditer("(?=-to-)", name)]
        both = [s for s in splits if s[0] in recorded and s[1] in recorded]
        if len(both) > 1:
            no("ambiguous-key", f"pair {show(name)} can be read as " + " and as ".join(f"{a} to {b}" for a, b in both))
        if not both:
            no("identity", f"pair {show(name)} does not name two recorded releases. Recorded: {show(recorded)}")
        pairs.append((name, *both[0]))
        uses.update(set(both[0]))
    for folder in recorded:
        if uses[folder] > 1:
            no("ambiguous-key", f"recording {folder} is in {uses[folder]} pairs, expected 1")
        if not uses[folder]:
            no("identity", f"recording {folder} is in no pair, so it has no comparison.json")
    if not pairs:
        no("identity", "the archive holds no pair")
    for name, older, newer in pairs:
        a, b = RELEASE.fullmatch(older)[1], RELEASE.fullmatch(newer)[1]
        if a != b:
            no("identity", f"pair {name} is of two products, {a} and {b}")
        if older != newer and version(older) == version(newer):
            no("ambiguous-key", f"pair {name}: {older} and {newer} carry the same version, so neither is older")
        if version(older) > version(newer):
            no("swapped", f"pair {name} runs from newer to older: {older} comes after {newer}")
    return pairs


def scenario(key):
    return key.rpartition("#")[0]


# --- typed fields

def is_number(v):
    return type(v) in (int, float) and abs(v) <= 1e9


def is_text(v):
    return type(v) is str and 0 < len(v) <= 200 and v.isprintable()


KINDS = {
    "any": ("a value", lambda v: True),
    "text": ("a short line of text", is_text),
    "hash": ("64 lower-case hex digits", lambda v: type(v) is str and re.fullmatch("[0-9a-f]{64}", v)),
    "flag": ("true or false", lambda v: type(v) is bool),
    "count": ("a whole number, 0 or more", lambda v: type(v) is int and 0 <= v <= 1e9),
    "repeats": ("a whole number, 1 or more", lambda v: type(v) is int and 1 <= v <= 1e9),
    "positive": ("a number above 0", lambda v: is_number(v) and v > 0),
    "size": ("a number, 0 or more", lambda v: is_number(v) and v >= 0),
    "sizes": ("a list of numbers, 0 or more", lambda v: type(v) is list and all(is_number(x) and x >= 0 for x in v)),
    "points": ("a list of [north, east, down]", lambda v: type(v) is list and all(
        type(p) is list and len(p) == 3 and all(map(is_number, p)) for p in v)),
    "names": ("a list of text", lambda v: type(v) is list and all(type(x) is str for x in v)),
    "list": ("a list", lambda v: type(v) is list and v),
    "object": ("an object", lambda v: type(v) is dict),
    "settings": ("an object of plain values", lambda v: type(v) is dict and all(
        is_text(k) and (x is None or type(x) is bool or is_number(x) or is_text(x)) for k, x in v.items())),
}


def field(box, name, where, kind, null=False):
    if type(box) is not dict:
        no("format", f"{where} is {show(box)}, expected an object")
    if name not in box:
        why = ". Recordings made before the GPS-loss correction do not have it" if name == "position_lost_after_s" else ""
        no("format", f"{where} has no {name}{why}")
    value = box[name]
    if not (value is None and null) and not KINDS[kind][1](value):
        no("format", f"{where}: {name} is {show(value)}, expected {KINDS[kind][0]}{' or null' if null else ''}")
    return value


def check_kind(box, where):
    for name, kind, wanted in (("format", "count", 1), ("kind", "text", "autopilot")):
        got = field(box, name, where, kind)
        if got != wanted:
            no("format", f"{where}: {name} is {show(got)}, expected {show(wanted)}")


# --- recordings

HEADER = {"deadreckon": "text", "sim_version": "text", "python": "text", "numpy": "text", "platform": "text",
          "estimator": "text", "source_sha256": "hash", "params": "settings", "limit_m": "positive",
          "limit_vertical_m": "positive", "repeats": "repeats", "speedup": "positive"}


def slug(label):
    return label.lower().replace(" ", "-") if label.isascii() else label


def read_header(folder, box, other):
    where = f"{folder}/recording.json"
    check_kind(box, where)
    label = field(box, "label", where, "text")
    if slug(label) != folder:
        if slug(label) == other:
            no("swapped", f"{where}: label {show(label)} names the other release of the pair, expected {folder}")
        no("identity", f"{where}: label {show(label)} does not name its folder {folder}")
    release = {name: field(box, name, where, kind) for name, kind in HEADER.items()}
    release.update(folder=folder, label=label, version=RELEASE.fullmatch(folder)[2])
    for name, check in (("cases", check_scenario), ("seeds", check_route)):
        release[name] = field(box, name, where, "list")
        for value in release[name]:
            check(value, where)
        for value, n in Counter(release[name]).items():
            if n > 1:
                no("ambiguous-key", f"{where}: {name} lists {show(value)} {n} times")
    return release


def read_rows(release, box):
    where = f"{release['folder']}/recording.json"
    rows = {}
    for i, raw in enumerate(field(box, "flights", where, "list")):
        at = f"{where} row {i + 1}"
        case, seed = field(raw, "case", at, "any"), field(raw, "seed", at, "any")
        check_scenario(case, at)
        check_route(seed, at)
        key = f"{case}#{seed}"
        if key in rows:
            no("ambiguous-key", f"{where} has two rows for {key}")
        at = f"{where} {key}"
        row = {"status": field(raw, "status", at, "text"), "mission": field(raw, "replay_sha256", at, "hash"),
               "repeats": 0, "breaches": None, "breached": False, "worst": None, "each": [], "breach_at": None,
               "noticed": None, "lost": None}
        row["flew"] = row["status"] == "flown"
        if row["flew"]:  # a row that never flew may leave the rest blank
            row.update(repeats=field(raw, "repeats", at, "repeats"), breaches=field(raw, "repeats_unsafe", at, "count"),
                       breached=field(raw, "unsafe", at, "flag"), worst=field(raw, "worst_m", at, "size"),
                       each=field(raw, "worst_m_of_each", at, "sizes"), breach_at=field(raw, "unsafe_at_s", at, "size", True),
                       noticed=field(raw, "noticed_after_s", at, "size", True),
                       lost=field(raw, "position_lost_after_s", at, "size", True))
            if row["breaches"] > row["repeats"]:
                no("format", f"{at}: repeats_unsafe is {row['breaches']}, more than its {row['repeats']} repeats")
            if row["breached"] != (2 * row["breaches"] > row["repeats"]):
                no("inconsistent", f"{at}: unsafe is {show(row['breached'])}, but {row['breaches']} of {row['repeats']} repeats breached")
        rows[key] = row
    wanted = {f"{c}#{s}" for c in release["cases"] for s in release["seeds"]}
    if set(rows) != wanted:
        key = sorted(set(rows) ^ wanted)[0]
        no("inconsistent", f"{where}: {key} is " + ("a row but not in the header" if key in rows else "in the header but has no row"))
    release["rows"] = rows


def read_tracks(release, box):
    where = f"{release['folder']}/replays.json"
    release["tracks"] = {}
    if type(box) is not dict:
        no("format", f"{where} is {show(box)}, expected an object")
    for key, raw in box.items():
        at = f"{where} {show(key)}"
        check_scenario(scenario(key), at)
        check_route(key.rpartition("#")[2], at)
        t, p, q = field(raw, "t", at, "sizes"), field(raw, "p", at, "points"), field(raw, "q", at, "points")
        scale = field(raw, "scale", at, "sizes")
        on, off = field(raw, "on", at, "size"), field(raw, "off", at, "size")
        if not t or not len(t) == len(p) == len(q) == len(scale):
            no("format", f"{at}: t, p, q and scale have {len(t)}, {len(p)}, {len(q)} and {len(scale)} samples, expected equal and not 0")
        if any(b <= a for a, b in zip(t, t[1:])):
            no("format", f"{at}: the sample times do not increase")
        if off < on:
            no("format", f"{at}: the fault ends at {off} s, before it starts at {on} s")
        before = [point for x, point in zip(t, p) if x <= on]
        release["tracks"][key] = {"t": t, "on": on, "off": off, "start": [on], "place": before[-1] if before else None,
                                  "error": [math.hypot(a[0] - b[0], a[1] - b[1]) for a, b in zip(p, q)]}


# --- do the three files of a pair agree

def track_fault(tracks, rows):
    """Why a set of tracks does not fit a set of rows, or None."""
    for key, track in tracks.items():
        row = rows.get(key)
        if not row or not row["breached"]:
            return f"{key} has a track, but its row did not breach"
        end = track["off"] if row["lost"] is None else min(track["off"], track["on"] + row["lost"])
        peak = max([e for x, e in zip(track["t"], track["error"]) if track["on"] <= x <= end], default=0)
        if peak > row["worst"] + LIMITS["peak_slack_m"] + EPS:
            return f"the track of {key} reaches {peak:.2f} m across, but its row allows {row['worst']} m"
    return None


def check_tracks(name, old, new):
    for one in (old, new):
        fault = track_fault(one["tracks"], one["rows"])
        if fault:
            crossed = not track_fault(old["tracks"], new["rows"]) and not track_fault(new["tracks"], old["rows"])
            no("swapped" if crossed else "inconsistent", f"pair {name}, {one['folder']}/replays.json: {fault}"
               + (". Both sets of tracks fit the other release" if crossed else ""))


def split(row):
    return 0 < row["breaches"] < row["repeats"]


def expected(keys, a, b):
    """What comparison.json must state for these routes, with a as baseline and b as candidate."""
    moved = sorted(k for k in keys if a[k]["breached"] != b[k]["breached"])
    unsure = [k for k in moved if split(a[k]) or split(b[k])]
    sure = [k for k in moved if k not in unsure]
    lists = {"flights": len(keys), "introduced": [k for k in sure if b[k]["breached"]], "fixed": [k for k in sure if a[k]["breached"]],
             "still_unsafe": sum(a[k]["breached"] and b[k]["breached"] for k in keys)}
    totals = [(sum(r[k]["breached"] for k in keys), round(statistics.median(r[k]["worst"] for k in keys), 6) if keys else None) for r in (a, b)]
    return totals, lists, unsure


def read_block(box, name, where):
    """The checked values of one block: ((count, median) for each side, and the lists)."""
    block, totals = field(box, name, where, "object"), []
    where = f"{where} {name}"
    for side in ("baseline", "candidate"):
        one = field(block, side, where, "object")
        count = field(field(one, "unsafe", f"{where} {side}", "object"), "count", f"{where} {side} unsafe", "count", True)
        totals.append((count, field(one, "median_worst_m", f"{where} {side}", "size", True)))
    lists = {k: field(block, k, where, "names" if k in ("introduced", "fixed") else "count") for k in ("flights", "introduced", "fixed", "still_unsafe")}
    return totals, {k: sorted(v) if type(v) is list else v for k, v in lists.items()}


def check_comparison(name, box, old, new):
    where = f"pair {name}, comparison.json"
    check_kind(box, where)
    wrong = []
    for side, own, other in (("baseline", old, new), ("candidate", new, old)):
        for key, kind in (("label", "text"), ("source_sha256", "hash")):
            got = field(field(box, side, where, "object"), key, f"{where} {side}", kind)
            if got != own[key]:
                wrong.append((got == other[key], f"{where}: {side} {key} is {show(got)}, expected {show(own[key])}"))
    if wrong:
        no("swapped" if all(w[0] for w in wrong) else "identity", wrong[0][1])

    flew = [k for k in old["rows"] if k in new["rows"] and old["rows"][k]["flew"] and new["rows"][k]["flew"]]
    cases = field(box, "cases", where, "object")
    for case in sorted(set(cases) ^ {scenario(k) for k in flew}):
        if case not in cases:
            no("inconsistent", f"{where}: scenario {case} was flown by both releases but is not listed")
        if case not in old["cases"] + new["cases"]:
            no("inconsistent", f"{where}: scenario {show(case)} is in neither recording")
    blocks = [("overall", flew, read_block(box, "overall", where))]
    blocks += [(c, [k for k in flew if scenario(k) == c], read_block(cases, c, where)) for c in sorted(cases)]
    uncertain = sorted(field(box, "uncertain", where, "names"))

    def faults(a, b):
        """Where the file departs from the rows: in the totals of a side, and in the lists."""
        totals, lists = [], []
        for at, keys, (got_totals, got_lists) in blocks:
            want_totals, want_lists, _ = expected(keys, a, b)
            for side, (count, median), (n, middle) in zip(("baseline", "candidate"), got_totals, want_totals):
                if count != n and (keys or count is not None):  # a block with no flown route may say null
                    totals.append(f"{where} {at} {side}: unsafe.count is {show(count)}, but the rows give {n}")
                if median is not middle and (None in (median, middle) or abs(median - middle) > MEDIAN_SLACK + EPS):
                    totals.append(f"{where} {at} {side}: median_worst_m is {show(median)}, but the rows give {show(middle)}")
            lists += [f"{where} {at}: {k} is {show(got_lists[k])}, but the rows give {show(v)}" for k, v in want_lists.items() if got_lists[k] != v]
        unsure = expected(flew, a, b)[2]
        return totals, lists + ([f"{where}: uncertain is {show(uncertain)}, but the rows give {show(unsure)}"] if uncertain != unsure else [])

    totals, lists = faults(old["rows"], new["rows"])
    if totals or lists:
        crossed_totals, crossed_lists = faults(new["rows"], old["rows"])
        if not crossed_totals and (totals or not crossed_lists):
            no("swapped", (totals or lists)[0] + ". It fits with the two releases exchanged")
        no("inconsistent", (totals or lists)[0])


# --- checks

def same(a, b):
    """Equal in value, where true is not 1."""
    if type(a) is dict and type(b) is dict:
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    return (type(a) is bool) == (type(b) is bool) and a == b


def short(x):
    """One decimal below 10, none above."""
    text = f"{x:.1f}" if abs(x) < 9.95 else f"{x:.0f}"
    text = text[:-2] if text.endswith(".0") else text
    return "0" if text == "-0" else text


def result(ok, sides, note, **more):
    """ok is True, False for differs, or None for missing."""
    status = "missing" if ok is None else "ok" if ok else "differs"
    return {"status": status, "older": sides[0], "newer": sides[1], "note": note, **more}


def pair_checks(rels):
    def group(name, alike, *keys):
        sides = [{k: r[k] for k in keys} for r in rels] if len(keys) > 1 else [r[keys[0]] for r in rels]
        off = [f"{k} {show(rels[0][k])} against {show(rels[1][k])}" for k in keys if not same(rels[0][k], rels[1][k])]
        checks[name] = result(not off, sides, "Different: " + "; ".join(off) + "." if off else alike.format(**rels[0]))

    checks = {}
    group("recorder", "Both recorded with deadreckon {deadreckon}.", "deadreckon")
    group("environment", "Both used Python {python}, numpy {numpy} and {platform}.", "python", "numpy", "platform")
    group("simulator", "Both used simulator {sim_version}.", "sim_version")
    sim = rels[0]["sim_version"]
    if checks["simulator"]["status"] == "ok" and not re.search(r"[0-9]\.[0-9]", sim):
        checks["simulator"] = result(None, (sim, sim), f"Both say only {show(sim)}, which gives no version.")
    kinds = [re.sub(r"-%s(?=-|$)" % re.escape(r["version"]), "", r["estimator"]) for r in rels]
    checks["target"] = result(kinds[0] == kinds[1], [r["estimator"] for r in rels], f"Both are {show(kinds[0])}." if kinds[0] == kinds[1]
                              else f"Different: {show(kinds[0])} against {show(kinds[1])}.")
    checks["defaults"] = result(None, (None, None), "The archive does not hold the default settings of either release.")
    checks["dates"] = result(None, (None, None), "The archive does not hold flight dates.")
    a, b = params = [r["params"] for r in rels]
    off = [f"{k} {show(a.get(k, 'not set'))} against {show(b.get(k, 'not set'))}" for k in sorted(set(a) | set(b))
           if k not in a or k not in b or not same(a[k], b[k])]
    more = f"; and {len(off) - 3} more" if len(off) > 3 else ""
    checks["overrides"] = result(not off, params, "Different: " + "; ".join(off[:3]) + more + "." if off else
                                 f"Same changed settings, {len(a)} in all." if a else "No setting is recorded as changed on either side.")
    group("limits", "Both use {limit_m:g} m across and {limit_vertical_m:g} m in height.", "limit_m", "limit_vertical_m")
    group("repeats", "Flights per route on each side: {repeats}.", "repeats")
    group("speedup", "Both flown at {speedup:g} times real time.", "speedup")
    return checks


def before_fault(rels, key, what):
    """For each side the row's own value, else the median of that release's other tracks on the route. Then the basis."""
    sides, basis = [], []
    for rel in rels:
        own = rel["tracks"].get(key, {}).get(what)
        near = [t[what] for k, t in rel["tracks"].items() if k.rpartition("#")[2] == key.rpartition("#")[2] and t[what] is not None]
        sides.append(own or ([round(statistics.median(axis), 3) for axis in zip(*near)] if near else None))
        basis.append(own is not None)
    return sides, None if None in sides else "measured" if all(basis) else "inferred"


def up(point):
    height = -point[2]
    return f"{short(height)} m up" if height > -0.05 else f"{short(-height)} m below zero height"


def route_checks(key, rels):
    rows, names = [r["rows"].get(key) for r in rels], [r["version"] for r in rels]
    tracks = [r["tracks"].get(key) for r in rels]

    def lacking(sides, what):
        return f"Neither side has a {what}." if not any(sides) else f"{names[1] if sides[0] else names[0]} has no {what}."

    def each(say):
        return " ".join(f"{n}: {say(r)}." for n, r in zip(names, rows))

    if None in rows:
        return {"matched": result(None, [r is not None for r in rows], f"Only {names[0] if rows[0] else names[1]} has this route.")}
    checks = {"matched": result(True, (True, True), "Both releases have this route.")}

    files = [r["mission"] for r in rows]
    checks["mission"] = result(files[0] == files[1], files, "Same mission file on both sides." if files[0] == files[1]
                               else f"Mission files {files[0][:8]} and {files[1][:8]} differ.")
    # a peak that is absent counts as a repeat that was not flown
    done = [f"{r['status']}, {min(r['repeats'], len(r['each']))} of {rel['repeats']} repeats" for r, rel in zip(rows, rels)]
    full = all(r["flew"] and r["repeats"] == rel["repeats"] == len(r["each"]) for r, rel in zip(rows, rels))
    checks["flown"] = result(full or None, done, f"{names[0]}: {done[0]}. {names[1]}: {done[1]}.")

    sides, basis = before_fault(rels, key, "start")
    borrowed = " Inferred from other tracks on the route."
    if basis:
        (x,), (y,) = sides
        checks["fault_start"] = result(abs(x - y) <= LIMITS["start_s"] + EPS, (x, y), f"Fault starts {abs(x - y):.2f} s apart, at {x:.1f} s "
                                       f"and {y:.1f} s." + borrowed * (basis == "inferred"), basis=basis)
    else:
        checks["fault_start"] = result(None, [s and s[0] for s in sides], lacking(sides, "fault start time on this route"), basis=None)

    sides, basis = before_fault(rels, key, "place")
    if basis:
        x, y = sides
        across, height = math.hypot(x[0] - y[0], x[1] - y[1]), abs(x[2] - y[2])
        near = across <= LIMITS["across_m"] + EPS and height <= LIMITS["height_m"] + EPS
        note = f"{short(across)} m apart across, {short(height)} m in height when the fault starts. {up(x)} against {up(y)}."
        checks["place"] = result(near, sides, note + borrowed * (basis == "inferred"), basis=basis,
                                 across_m=round(across, 2), height_m=round(height, 2))
    else:
        checks["place"] = result(None, sides, lacking(sides, "position at the fault's start on this route"),
                                 basis=None, across_m=None, height_m=None)

    s, t = tracks
    lasts = [k and round(k["off"] - k["on"], 3) for k in tracks]
    if s and t:
        checks["window"] = result(abs(lasts[0] - lasts[1]) <= LIMITS["window_s"] + EPS, lasts, f"Fault lasts {lasts[0]:.1f} s against {lasts[1]:.1f} s.")
        at, x, y = next(((i, x, y) for i, (x, y) in enumerate(zip(s["t"], t["t"])) if abs(x - y) > EPS), (None, s["t"][0], t["t"][0]))
        checks["clock"] = result(at is None, (x, y), f"Same sample times, {min(len(s['t']), len(t['t']))} shared samples." if at is None
                                 else f"Sample {at + 1} is at {x:g} s against {y:g} s.")
        checks["tracks"] = result(True, (len(s["t"]), len(t["t"])), f"{len(s['t'])} and {len(t['t'])} samples.")
    else:
        note = lacking(tracks, "track of this route")
        checks["window"] = result(None, lasts, note)
        checks["clock"] = result(None, [k and k["t"][0] for k in tracks], note)
        checks["tracks"] = result(None, [k and len(k["t"]) for k in tracks], note)

    lost = [r["lost"] for r in rows]
    kept = all(r["flew"] and (r["lost"] is None or r["lost"] > LIMITS["fault_window_s"]) for r in rows)
    checks["position"] = result(kept or None, lost, each(lambda r: "not flown" if not r["flew"] else "no position loss recorded"
                                if r["lost"] is None else f"position lost {r['lost']:g} s after the fault starts"))
    noticed = [r["noticed"] for r in rows]
    note = each(lambda r: "no notice time" if r["noticed"] is None else f"noticed {r['noticed']:g} s after the fault starts")
    checks["notice"] = result(None if None in noticed else True, noticed, note + " A blank can mean that it never noticed." * (None in noticed))
    n, m = (r["repeats"] for r in rels)
    checks["other_flights"] = result(n == m == 1 or None, (n, m), "One flight on each side." if n == m == 1 else
                                     f"Flights: {n} and {m}. At most one on each side has a track or a notice time.")
    votes = [f"{r['breaches']} of {r['repeats']}" if r["flew"] else None for r in rows]
    checks["agreement"] = result(None if None in votes else not any(map(split, rows)), votes,
                                 each(lambda r: f"{r['breaches']} of {r['repeats']} repeats breached" if r["flew"] else "not flown"))
    return checks


def answer(checks, question, all_breached=False):
    hits = {"blocks": [], "limits": []}
    for check in ORDER:
        status = checks[check]["status"] if check in checks else "ok"
        effect, dropped = EFFECTS[check, status].get(question, (None, False))
        if effect and not (dropped and all_breached):
            hits[effect].append(check)
    kind = "blocked" if hits["blocks"] else "limited" if hits["limits"] else "supported"
    return {"answer": kind, "because": hits["blocks"] or hits["limits"]}


# --- the model

SAME_TRACK = "Same flights and samples as the true position."
CHANNELS = [  # name, whether a row holds it (None if format 1 never does), note
    ("true position track", lambda r, t: t, "One flight, one sample a second. Held only where most repeats breached."),
    ("believed position track", lambda r, t: t, SAME_TRACK),
    ("claimed radius track", lambda r, t: t, SAME_TRACK),
    ("fault start and end times", lambda r, t: t, "Stored with the track."),
    ("notice time", lambda r, t: r["noticed"] is not None, "A blank can mean that it never noticed."),
    ("breach time", lambda r, t: r["breach_at"] is not None, "Blank where most repeats did not breach."),
    ("position loss time", lambda r, t: r["lost"] is not None, "Blank where no loss was recorded."),
    ("peak across for every repeat", lambda r, t: r["flew"] and len(r["each"]) == r["repeats"], "The largest error of each repeat."),
    ("tracks of the other repeats", None, "Only one flight of a route can have a track."),
    ("velocity", None, "Would show how fast each aircraft was moving when the fault started."),
    ("attitude", None, "Would show how each aircraft was turning."),
    ("raw sensor inputs", None, "Would show whether both estimators were fed the same data."),
    ("autopilot messages", None, "Would show why a position was dropped or kept."),
    ("default settings", None, "Would show whether the releases were set up alike."),
    ("flight dates", None, "Would show whether the recordings were made together."),
]


def assess_pair(name, rels):
    order = [[f"{c}#{s}" for c in r["cases"] for s in sorted(r["seeds"], key=int)] for r in rels]
    checks, routes = pair_checks(rels), []
    for key in order[0] + [k for k in order[1] if k not in rels[0]["rows"]]:
        own, rows = route_checks(key, rels), [r["rows"].get(key) for r in rels]
        all_breached = all(r and r["flew"] and r["breaches"] == r["repeats"] for r in rows)
        routes.append({"key": key, "scenario": scenario(key), "route": key.rpartition("#")[2], "checks": own,
                       "questions": {q: answer({**checks, **own}, q, all_breached) for q in ASKED}})
    summary = {}
    for q in ASKED:
        given = [r["questions"][q] for r in routes]
        summary[q] = {a: sum(g["answer"] == a for g in given) for a in ("supported", "limited", "blocked")}
        for a in ("blocked", "limited"):
            counts = Counter(c for g in given if g["answer"] == a for c in g["because"])
            summary[q][a + "_by"] = {c: counts[c] for c in ORDER if counts[c]}
    held = [[sum(1 for k, r in rel["rows"].items() if test(r, k in rel["tracks"])) for rel in rels] if test else (None, None)
            for _, test, _ in CHANNELS]
    return {"id": name, **{side: {"folder": r["folder"], "label": r["label"], "version": r["version"], "binary_sha256": r["source_sha256"]}
                           for side, r in zip(("older", "newer"), rels)},
            "checks": checks, "cause": answer(checks, "cause"),
            "channels": [{"name": c[0], "older": n[0], "newer": n[1], "of": len(routes), "note": c[2]} for c, n in zip(CHANNELS, held)],
            "routes": routes, "summary": summary,
            "route_checks": {c: {s: sum(c in r["checks"] and r["checks"][c]["status"] == s for r in routes) for s in ("ok", "differs", "missing")}
                             for c in ROUTE_CHECKS}}


def assess(data, any_archive=False):
    """The content of comparability.json for the zip in data, or Rejected."""
    sha = hashlib.sha256(data).hexdigest()
    if sha != PINNED and not any_archive:
        no("unpinned", f"the archive's SHA-256 is {sha}, expected {PINNED}. To assess it anyway, add --any-archive")
    files, pairs = members(data), []
    for name, older, newer in resolve_pairs(files):
        old, new = rels = [read_header(f, files[f]["recording.json"], other) for f, other in ((older, newer), (newer, older))]
        if old["source_sha256"] == new["source_sha256"]:
            no("identity", f"pair {name}: source_sha256 is {old['source_sha256']} on both sides, so it is one build")
        for release in rels:
            read_rows(release, files[release["folder"]]["recording.json"])
            read_tracks(release, files[release["folder"]]["replays.json"])
        check_comparison(name, files[name]["comparison.json"], old, new)
        check_tracks(name, old, new)
        pairs.append(assess_pair(name, rels))
    return {"format": 1, "tool": "paired-evidence 1", "archive": {"sha256": sha, "bytes": len(data), "pinned": sha == PINNED},
            "thresholds": dict(LIMITS), "checks": [dict(zip(("id", "group", "scope", "meaning"), c)) for c in CHECKS],
            "questions": [{"id": q, "scope": scope, "text": text} for q, scope, text in QUESTIONS], "pairs": pairs}


# --- the page

STYLE = """
:root{color-scheme:light dark;--bg:#fff;--fg:#1b1f24;--soft:#505a65;--line:#c9d1d9;--band:#f3f5f7;--ok:#0f5c2c;--part:#714400;--bad:#a1101f;--focus:#0550ae}
@media (prefers-color-scheme:dark){:root{--bg:#0f1318;--fg:#e6edf3;--soft:#a3afbb;--line:#39424c;--band:#1a2027;--ok:#74d68f;--part:#e6b64c;--bad:#ff9a95;--focus:#85bfff}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:76rem;margin:0 auto;padding:1.25rem 1rem 3rem;overflow-wrap:anywhere}
h1{font-size:1.7rem;line-height:1.2;margin:.5rem 0}
h2{font-size:1.25rem;margin:2.2rem 0 .4rem}
h3{font-size:1.05rem;margin:1.4rem 0 .4rem}
p,dd{max-width:46rem}
p{margin:.5rem 0}
.lead{font-size:1.08rem}
.warn{border:2px solid var(--bad);padding:.6rem .8rem}
.scroll{overflow-x:auto;border:1px solid var(--line);margin:.6rem 0}
table{border-collapse:collapse;width:100%;font-size:.9rem;overflow-wrap:normal}
.wide{min-width:62rem}.mid{min-width:44rem}.full{min-width:84rem}
caption{text-align:left;padding:.5rem .6rem;color:var(--soft)}
th,td{text-align:left;vertical-align:top;padding:.4rem .6rem;border-top:1px solid var(--line)}
thead th{background:var(--band)}
tbody th{font-weight:600;min-width:8rem;max-width:20rem}
.band th{background:var(--band)}
td{font-variant-numeric:tabular-nums}
small{display:block;font-weight:400;font-size:.85rem;color:var(--soft)}
.line{display:block;white-space:nowrap}
.hash{overflow-wrap:anywhere}
.ok{color:var(--ok);font-weight:600}.part{color:var(--part);font-weight:600}.bad{color:var(--bad);font-weight:600}.none{color:var(--soft)}
details{border:1px solid var(--line);margin:.6rem 0;padding:0 .8rem}
summary{cursor:pointer;font-weight:600;padding:.6rem 0}
dt{font-weight:600;margin-top:.6rem}dd{margin:0}
:focus-visible{outline:3px solid var(--focus);outline-offset:2px}
"""
GROUPS = [("provenance", "Provenance"), ("settings", "Mission settings"), ("timeline", "Timeline"), ("channels", "Channels")]
ANSWERS = [("supported", "can be answered", "ok"), ("limited", "with limits", "part"), ("blocked", "blocked", "bad")]
SAID = {a: f'<span class="{css}">{words}</span>' for a, words, css in ANSWERS}
STATUS = {"ok": "ok", "differs": "bad", "missing": "part"}


def esc(value):
    return html.escape(str(value), quote=True)


def words(check):
    return esc(check.replace("_", " "))


def title(pair):
    return esc(f"{pair['older']['label']} to {pair['newer']['version']}")


def plain(value):
    """A checked value as text."""
    if value is None:
        return "not in the archive"
    if type(value) is bool:
        return "yes" if value else "no"
    if type(value) is dict:
        return "; ".join(f"{k} {plain(v)}" for k, v in value.items()) or "none"
    return str(value)


def table(caption, heads, body, size=""):
    """body is ready-made rows. The wrapper scrolls, so it must be reachable by keyboard."""
    head = "".join(f'<th scope="col">{h}</th>' for h in heads)
    label = esc(re.sub("<[^>]*>", "", caption))
    return (f'<div class="scroll" role="region" tabindex="0" aria-label="{label}"><table class="{size}"><caption>{caption}</caption>'
            f'<thead><tr>{head}</tr></thead>{body}</table></div>\n')


def row(head, cells):
    return f'<tr><th scope="row">{head}</th>' + "".join(f"<td>{c}</td>" for c in cells) + "</tr>\n"


def join(parts):
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def lead(model):
    pairs = model["pairs"]
    count = {a: sum(s[a] for p in pairs for s in p["summary"].values()) for a in SAID}
    total = sum(count.values())
    first = "Yes, route by route" if count["supported"] == total else "No" if count["blocked"] == total else "Only in part"
    text = [f"{first}. Of {total} route questions, {len(ASKED)} for each of {total // len(ASKED)} routes, {count['supported']} can be answered, "
            f"{count['limited']} can be answered with limits and {count['blocked']} are blocked."]
    blocked = {p["id"]: sum(s["blocked"] for s in p["summary"].values()) for p in pairs}
    asked = {p["id"]: len(p["routes"]) * len(p["summary"]) for p in pairs}
    most = [p for p in pairs if 2 * blocked[p["id"]] > asked[p["id"]]] or \
           [p for p in pairs if blocked[p["id"]] == max(blocked.values()) > 0]
    said = []
    for p in most:
        by = Counter()
        for s in p["summary"].values():
            by.update(s["blocked_by"])
        main_check = max(ORDER, key=lambda c: by[c])
        said.append(f"{title(p)} ({blocked[p['id']]} of {asked[p['id']]}), mainly because {WRONG[main_check]}")
    if said:
        text.append("Most is blocked for " + "; and for ".join(said) + ".")
    stuck = [p for p in pairs if p["cause"]["answer"] == "blocked"]
    if stuck:
        why = [WRONG[c] for c in ORDER if any(c in p["cause"]["because"] for p in stuck)]
        who = "No pair" if len(stuck) == len(pairs) else "Not every pair"
        text.append(f"{who} can show that a difference is due to the flight code, because {join(why)}.")
    return " ".join(text)


def answer_matrix(model):
    body = ""
    for p in model["pairs"]:
        cells = ["".join(f'<span class="line {css if s[a] else "none"}">{s[a]} {said}</span>' for a, said, css in ANSWERS)
                 for s in (p["summary"][q] for q in ASKED)]
        by = ", ".join(map(words, p["cause"]["because"]))
        cells.append(SAID[p["cause"]["answer"]] + (f"<small>by {by}</small>" if by else ""))
        body += row(f"{title(p)}<small>{len(p['routes'])} routes</small>", cells)
    heads = ["Pair"] + [f"{words(q['id'])}<small>{esc(q['text'])}</small>" for q in model["questions"]]
    return table("Number of routes for which each question can be answered. The last column is one answer for the whole pair.",
                 heads, f"<tbody>{body}</tbody>", "wide")


def check_cell(pair, check):
    if check["scope"] == "pair":
        status = pair["checks"][check["id"]]["status"]
        return f'<span class="{STATUS[status]}">{status}</span>'
    tally, total = pair["route_checks"][check["id"]], len(pair["routes"])
    parts = [f'<span class="line {STATUS[s]}">{s} {tally[s]}/{total}</span>' for s in ("differs", "missing", "ok") if tally[s]]
    left = total - sum(tally.values())
    return "".join(parts) + (f'<span class="line none">not checked {left}/{total}</span>' if left else "")


def check_matrix(model):
    pairs, body = model["pairs"], ""
    for group, name in GROUPS:
        body += f'<tbody><tr class="band"><th scope="rowgroup" colspan="{len(pairs) + 1}">{name}</th></tr>\n'
        for c in model["checks"]:
            if c["group"] == group:
                body += row(f"{words(c['id'])}<small>{esc(c['meaning'])}</small>", [check_cell(p, c) for p in pairs])
        body += "</tbody>"
    return table("Result of each check. Counts are routes. A result without a count is for the whole pair.",
                 ["Check"] + [title(p) for p in pairs], body, "wide")


def blockers(pair):
    body = ""
    for check in ORDER:
        hit = [(r, [q for q, a in r["questions"].items() if a["answer"] == "blocked" and check in a["because"]]) for r in pair["routes"]]
        hit = [(r, qs) for r, qs in hit if qs]
        asked = [q for q in ASKED if any(q in qs for _, qs in hit)]
        if pair["cause"]["answer"] == "blocked" and check in pair["cause"]["because"]:
            asked.append("cause")
        if not asked:
            continue
        own = pair["checks"].get(check)
        if own:
            example = own["note"]
        else:  # a measured route is better evidence than an inferred one
            shown = next((r for r, _ in hit if r["checks"][check].get("basis") != "inferred"), hit[0][0])
            example = f"{shown['key']}: {shown['checks'][check]['note']}"
        body += row(f"{words(check)}<small>{esc(WRONG[check])}</small>",
                    [", ".join(asked), f"{len(hit)} of {len(pair['routes'])}" if hit else "whole pair", esc(example)])
    if not body:
        return f"<h3>{title(pair)}</h3><p>Nothing is blocked.</p>\n"
    return f"<h3>{title(pair)}</h3>" + table(f"What blocks {title(pair)}, with one example for each check", ["Check", "Questions blocked", "Routes", "Example"],
                                            f"<tbody>{body}</tbody>", "mid")


def provenance(pair):
    older, newer = pair["older"], pair["newer"]
    body = row("release", ["", esc(older["label"]), esc(newer["label"]), ""])
    body += row("binary SHA-256", ["", *(f'<span class="hash">{esc(s["binary_sha256"])}</span>' for s in (older, newer)), "Two different builds."])
    for check, c in pair["checks"].items():
        body += row(words(check), [f'<span class="{STATUS[c["status"]]}">{c["status"]}</span>', esc(plain(c["older"])), esc(plain(c["newer"])), esc(c["note"])])
    return table(f"Provenance and settings of {title(pair)}", ["Item", "Check", esc(older["version"]), esc(newer["version"]), "Note"],
                 f"<tbody>{body}</tbody>", "wide")


def channel_table(pair):
    body = ""
    for c in pair["channels"]:
        counts = ["never held" if c[s] is None else f"{c[s]} of {c['of']}" for s in ("older", "newer")]
        body += row(esc(c["name"]), [*counts, esc(c["note"])])
    return table(f"Channels of {title(pair)}: for how many routes the archive holds each one", ["Channel", esc(pair["older"]["version"]), esc(pair["newer"]["version"]), "Note"],
                 f"<tbody>{body}</tbody>", "mid")


def route_table(pair):
    def seconds(value):
        return "no track" if value is None else f"{value:.1f} s"

    body = ""
    for r in pair["routes"]:
        cells = [esc(r["route"])]
        for q in ASKED:
            a = r["questions"][q]
            cells.append(SAID[a["answer"]] + (f"<small>{', '.join(map(words, a['because']))}</small>" if a["because"] else ""))
        c = r["checks"]
        if "place" in c:
            start, place, window = c["fault_start"], c["place"], c["window"]
            gap = None if start["older"] is None or start["newer"] is None else abs(start["older"] - start["newer"])
            cells += ["no track" if gap is None else f"{gap:.2f} s", "no track" if place["across_m"] is None else f"{short(place['across_m'])} m",
                      *("no track" if place[s] is None else up(place[s]) for s in ("older", "newer")),
                      seconds(window["older"]), seconds(window["newer"]), esc(place["basis"] or "none")]
        else:
            cells += ["not checked"] * 7
        body += row(esc(r["scenario"]), cells)
    a, b = esc(pair["older"]["version"]), esc(pair["newer"]["version"])
    heads = ["Scenario", "Route", *ASKED, "Fault start gap", "Apart across", f"Height, {a}", f"Height, {b}",
             f"Fault length, {a}", f"Fault length, {b}", "Basis"]
    return table(f"Every route of {title(pair)}. Under each answer are the checks that set it. Distances and heights are at the fault's start.",
                 heads, f"<tbody>{body}</tbody>", "full")


def guide(model):
    t = model["thresholds"]
    items = [
        ("can be answered", "No check stands in the way. This does not say what the answer is."),
        ("with limits", "The archive holds an answer, but a check weakens it. State the limit next to any result."),
        ("blocked", "At least one check rules out a conclusion from this archive."),
        ("ok, differs, missing", "The two sides pass the check, fail it, or the archive does not hold what the check needs."),
        ("cause", "Asked once for each pair: could a difference come from anything other than the flight code?"),
        ("across and height", "Distance over the ground, and height above the zero of the recorded track."),
        ("measured or inferred", "Measured values come from the route's own tracks. Most routes that did not breach have no track. For them the "
         "value is the median of the same release's other tracks on that route, assuming similar pre-fault trajectories."),
        ("notice time", "Seconds from the fault's start. A blank can mean that it never noticed, or that the time was not recorded."),
        ("breach", "A route breached when more than half of its repeats passed a limit."),
        ("thresholds", f"Fault starts at most {t['start_s']} s apart. Aircraft at most {t['across_m']} m apart across and {t['height_m']} m in height. "
         f"Fault lengths equal to {t['window_s']} s. Position losses count within {t['fault_window_s']} s of the fault's start. "
         f"A track may exceed its row's peak by {t['peak_slack_m']} m, or the archive is rejected."),
    ]
    return "<dl>" + "".join(f"<dt>{esc(k)}</dt><dd>{esc(v)}</dd>" for k, v in items) + "</dl>\n"


def render(model):
    """The page for a model from assess(). Static: no script, and only the style whose hash is stated."""
    digest = base64.b64encode(hashlib.sha256(STYLE.encode("utf-8")).digest()).decode("ascii")
    archive = model["archive"]
    warning = "" if archive["pinned"] else (f'<p class="warn"><strong>Not the pinned archive.</strong> This page describes a zip with SHA-256 '
                                            f'<span class="hash">{esc(archive["sha256"])}</span>.</p>\n')
    details = "".join(f"<details><summary>{title(p)}</summary>\n{provenance(p)}{channel_table(p)}{route_table(p)}</details>\n" for p in model["pairs"])
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'sha256-{digest}'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Can these releases be compared?</title>
<style>{STYLE}</style>
</head>
<body>
<main>
{warning}<h1>Can these releases be compared?</h1>
<p class="lead">{lead(model)}</p>
<h2>What can be answered</h2>
{answer_matrix(model)}<h2>What was checked</h2>
{check_matrix(model)}<h2>What prevents a conclusion</h2>
{"".join(map(blockers, model["pairs"]))}<h2>Each pair in full</h2>
{details}<h2>How to read it</h2>
{guide(model)}<p><small>Made by {esc(model["tool"])} from {"the pinned archive" if archive["pinned"] else "an archive that is not the pinned one"}, {archive["bytes"]} bytes, SHA-256
<span class="hash">{esc(archive["sha256"])}</span>. The same results are in comparability.json.</small></p>
</main>
</body>
</html>
"""


# --- command line

def find_archive():
    named = os.environ.get(VARIABLE)
    if named:
        if os.path.isfile(named):
            return Path(named)
        raise FileNotFoundError(f"{VARIABLE} is {show(named)}, which is not a file. Set it to the path of {USUAL}")
    for base in (Path.cwd(), *Path(__file__).resolve().parents):
        if (base / USUAL).is_file():
            return base / USUAL
    raise FileNotFoundError(f"no archive. Run from the root of a deadreckon checkout, which holds {USUAL}, "
                            f"or set {VARIABLE} to that file's path")


def read_archive(path):
    if not os.path.isfile(path):
        raise FileNotFoundError(f"{show(str(path))} is not a file. Give the path of {USUAL} from a deadreckon checkout")
    with open(path, "rb") as f:
        data = f.read(MAX_ARCHIVE + 1)
    if len(data) > MAX_ARCHIVE:
        no("archive", f"the archive is over the limit of {MAX_ARCHIVE} bytes")
    return data


def write(folder, files):
    """Both files are written in full before either is put in place."""
    os.makedirs(folder, exist_ok=True)
    ready = []
    try:
        for name, raw in files.items():
            target = os.path.join(folder, name)
            if os.path.isdir(target):
                raise IsADirectoryError(f"{name} is a folder")
            temp = os.path.join(folder, f".{name}.{os.getpid()}.tmp")
            with open(temp, "xb") as f:
                ready.append((temp, target))
                f.write(raw)
        for temp, target in ready:
            os.replace(temp, target)
    finally:
        for temp, _ in ready:
            if os.path.exists(temp):
                os.unlink(temp)


def current(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def main(argv=None):
    parser = argparse.ArgumentParser(prog="paired_evidence.py", allow_abbrev=False,
                                     description="Check which archived release pairs can be compared. Offline and read only.")
    parser.add_argument("archive", nargs="?", metavar="ARCHIVE", help=f"the release archive (default: {VARIABLE}, then {USUAL})")
    parser.add_argument("--out", required=True, metavar="DIR", help="where comparability.json and comparability.html go")
    parser.add_argument("--check", action="store_true", help="write nothing, exit 1 if the files in DIR are not up to date")
    parser.add_argument("--any-archive", action="store_true", help="accept an archive other than the pinned one")
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        return stop.code or 0
    try:
        data = read_archive(args.archive if args.archive is not None else find_archive())
        model = assess(data, args.any_archive)
        files = {"comparability.json": (json.dumps(model, indent=1, allow_nan=False) + "\n").encode("ascii"),
                 "comparability.html": render(model).encode("utf-8")}
        if args.check:
            stale = [n for n, raw in files.items() if current(os.path.join(args.out, n)) != raw]
            print("differs or absent: " + ", ".join(stale) if stale else "up to date: " + ", ".join(files))
            return 1 if stale else 0
        write(args.out, files)
    except Rejected as error:
        print(f"rejected [{error.code}]: {error}", file=sys.stderr)
        return 3
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print("wrote " + " and ".join(files))
    for pair in model["pairs"]:
        print(pair["id"] + ": " + "; ".join(f"{q} {s['supported']} can be answered, {s['limited']} with limits, {s['blocked']} blocked"
                                            for q, s in pair["summary"].items()) + f"; cause {pair['cause']['answer']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
