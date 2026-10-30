#!/usr/bin/env python3
"""Turns the archived autopilot release recordings into one offline comparison page and one JSON file.

    python3 -I -S paired_viewer.py ARCHIVE --out .           build both files
    python3 -I -S paired_viewer.py ARCHIVE --out . --check   compare them with a fresh build

ARCHIVE is docs/data/sitl-releases.zip from a deadreckon checkout. Leave it out to use DEADRECKON_SITL_ARCHIVE, or
that file in the current folder or in a checkout that holds this script.

Python 3.9 or later, standard library only. It reads one zip, never starts a simulator and never uses the network.

Exit codes: 0 done, 1 `--check` found a difference, 2 usage or write error, 3 evidence rejected.

The archive holds one row per release, scenario and route. A row stands for three flights: how many breached a
limit, and the details of one representative flight. Three things about it are easy to get wrong, so they are
settled here and not left to the page:

  * A breach is more than 50 m across, or 20 m up or down, for a full second. A higher peak alone is not one.
  * Where an autopilot said it had no position, error across was not scored. No breach there is missing evidence.
    The recorder also held the last position in `end_m` and in the tracks, so neither is an error after a loss.
  * Only the representative flight's first loss was archived. The other two flights are unknown.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import itertools
import json
import math
import os
import re
import sys
import zipfile
import zlib
from pathlib import Path
from statistics import median

TOOL = "paired-viewer 1"
ARCHIVE_SHA256 = "81b2bc6a034eaf46268cac769430bc3af374a4bdcabfe0f3e9821e8e19f444f1"
JSON_NAME, HTML_NAME = "paired-releases.json", "paired-releases.html"
ARCHIVE_NAME, ARCHIVE_VARIABLE = "docs/data/sitl-releases.zip", "DEADRECKON_SITL_ARCHIVE"
MAX_ARCHIVE, MAX_MEMBER = 20_000_000, 5_000_000  # bytes; the real ones are 0.8 MB and 0.8 MB

ACROSS, UP, WINDOW, REPEATS = 50.0, 20.0, 150.0, 3  # m, m, s, flights per row
ROUTES = ("1", "2", "3", "4", "5")
SCENARIOS = {
    "open_sky": "Nothing wrong (control)", "loss": "GPS lost", "drift:accel=0.1,speed=3": "GPS drifts away at 3 m/s",
    "jump:size=300": "GPS jumps 300 m", "replay:delay=20": "GPS from 20 s ago",
    "altitude:speed=0.5": "GPS height climbs 0.5 m/s", "baro_offset:size=40": "Barometer reads 40 m off",
    "compass_offset:size=0.5": "Compass pushed 0.5 gauss"}
FALSE_GPS = {"drift:accel=0.1,speed=3", "jump:size=300", "replay:delay=20", "altitude:speed=0.5"}
# id, name, vehicle, simulator, (older, newer), recorded target for each
PAIRS = (
    ("arducopter", "ArduCopter", "copter", "ardupilot's own", ("4.6.3", "4.7.3"), ("ardupilot-copter", "ardupilot-copter")),
    ("arduplane", "ArduPlane", "plane", "ardupilot's own", ("4.6.3", "4.7.3"), ("ardupilot-plane", "ardupilot-plane")),
    ("px4-copter", "PX4 copter", "copter", "px4's own", ("1.16.2", "1.17.0"), ("px4-1.16.2-copter", "px4-copter")),
    ("px4-plane", "PX4 plane", "plane", "px4's own", ("1.16.2", "1.17.0"), ("px4-1.16.2-plane", "px4-plane")),
)
HEADER = {"format", "kind", "label", "estimator", "source_sha256", "params", "deadreckon", "sim_version", "python", "numpy",
          "platform", "limit_m", "limit_vertical_m", "cases", "seeds", "repeats", "autopilot_flights", "could_not_fly",
          "speedup", "wall_s", "flights"}
ROW = {"case", "seed", "replay_sha256", "repeats", "status", "unsafe", "misled", "repeats_unsafe", "unsafe_at_s", "worst_m",
       "worst_vertical_m", "worst_after_m", "end_m", "worst_m_of_each", "came_down_at_s", "detection", "latency_s",
       "noticed_after_s", "position_lost_after_s", "false_alarm"}
IDENTITY = ("label", "estimator", "source_sha256", "deadreckon", "python", "numpy", "platform")

# From the source repository's history, not from the archive. Shown only for the pinned archive they describe.
HISTORY = (
    ("2026-12-28 05:19:40 -0500", "f842a27", "Scoring corrected: a position the autopilot disowns is no longer scored"),
    ("2026-12-28 17:30:55 -0500", "a02463e", "Recorder revision documented as the one that made these flights"),
    ("2026-12-28 18:12:26 -0500", "3fe5b68", "Archive committed"),
)


class EvidenceError(ValueError):
    """The archive is not evidence this tool can stand behind. The message says why."""


def need(ok, why):
    if not ok:
        raise EvidenceError(why)


# --- reading

def _object(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        seen = set()
        twice = next(k for k, _ in pairs if k in seen or seen.add(k))
        raise ValueError(f"key {twice[:60]!r} appears twice")
    return out


def _constant(x):
    raise ValueError(f"{x} is not a number")


def _float(x):
    v = float(x)
    if not math.isfinite(v):
        raise ValueError(f"{x[:20]} is too large")
    return v


def _int(x):
    if len(x) > 18:
        raise ValueError(f"{x[:20]} is too large")
    return int(x)


def _parse(name, raw):
    try:
        x = json.loads(raw.decode("utf-8"), object_pairs_hook=_object, parse_constant=_constant,
                       parse_float=_float, parse_int=_int)
    except (ValueError, RecursionError) as e:  # a decoding error is a ValueError too
        raise EvidenceError(f"{name}: not readable as strict JSON ({str(e)[:120]})") from None
    need(isinstance(x, dict), f"{name}: expected a JSON object")
    return x


def find_archive():
    """The archive when nobody named one. Raises FileNotFoundError saying how to name it."""
    named = os.environ.get(ARCHIVE_VARIABLE)
    if named:
        if not Path(named).is_file():
            raise FileNotFoundError(f"{ARCHIVE_VARIABLE} is set to {named!r}, which is not a file. Set it to {ARCHIVE_NAME} in a deadreckon checkout.")
        return Path(named).resolve()
    for folder in (Path.cwd(), *Path(__file__).resolve().parents):
        if (folder / ARCHIVE_NAME).is_file():
            return (folder / ARCHIVE_NAME).resolve()
    raise FileNotFoundError(f"No archive found. Run from the root of a deadreckon checkout, which holds {ARCHIVE_NAME}, "
                            f"or set {ARCHIVE_VARIABLE} to that file's path.")


def folders():
    """((pair folder, older folder, newer folder), ...)"""
    names = [(i, [f"{i}-{v}" for v in versions]) for i, _, _, _, versions, _ in PAIRS]
    return [("-to-".join(two), *two) for _, two in names]


def read_members(path, any_archive):
    """{member: (parsed JSON, sha256, bytes, packed date)}, the archive's hash and its size."""
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_ARCHIVE + 1)
    except OSError as e:
        raise EvidenceError(f"cannot read the archive: {e.strerror or e}") from None
    need(len(raw) <= MAX_ARCHIVE, "the archive is larger than expected")
    sha = hashlib.sha256(raw).hexdigest()
    need(any_archive or sha == ARCHIVE_SHA256,
         f"archive SHA-256 is {sha}, not the pinned {ARCHIVE_SHA256}; use --any-archive to check its contents anyway")
    wanted = {f"{b}/{n}.json" for _, *two in folders() for b in two for n in ("recording", "replays")}
    wanted |= {f"{p}/comparison.json" for p, _, _ in folders()}
    out = {}
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            entries = z.infolist()
            names = [e.filename for e in entries]
            twice = sorted({n for n in names if names.count(n) > 1})
            need(not twice, f"{(twice or [''])[0][:80]}: in the archive twice")
            need(not wanted - set(names), f"{min(wanted - set(names), default='')}: missing from the archive")
            need(not set(names) - wanted, f"{min(set(names) - wanted, default='')[:80]!r}: unexpected file in the archive")
            for e in entries:
                need(e.file_size <= MAX_MEMBER, f"{e.filename}: larger than expected")
                with z.open(e) as f:
                    body = f.read(MAX_MEMBER + 1)
                need(len(body) == e.file_size, f"{e.filename}: size differs from the archive's own index")
                packed = "%04d-%02d-%02d %02d:%02d:%02d" % e.date_time
                out[e.filename] = (_parse(e.filename, body), hashlib.sha256(body).hexdigest(), len(body), packed)
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError, OSError) as e:
        raise EvidenceError(f"damaged or unsupported zip file ({str(e)[:120]})") from None
    return out, sha, len(raw)


# --- the routes, worked out again from their public seeds

HOME = (-35.363262, 149.165237, 584.0, 353.0)
_M64 = (1 << 64) - 1


def _uniforms(seed, n):
    """The recorder's route numbers: Philox-4x64-10, keyed by a hash of the seed."""
    key = int.from_bytes(hashlib.sha256(f"deadreckon|0.1.0|{seed}|autopilot-route".encode()).digest()[:16], "little")
    out, counter = [], 0
    while len(out) < n:
        counter += 1
        a, b, c, d = counter, 0, 0, 0
        k0, k1 = key & _M64, key >> 64
        for _ in range(10):
            x, y = 0xD2E7470EE14C6C93 * a, 0xCA5A826395121157 * c
            a, b, c, d = (y >> 64) ^ b ^ k0, y & _M64, (x >> 64) ^ d ^ k1, x & _M64
            k0, k1 = (k0 + 0x9E3779B97F4A7C15) & _M64, (k1 + 0xBB67AE8584CAA73B) & _M64
        out += [a, b, c, d]
    return [(x >> 11) * 2.0 ** -53 for x in out[:n]]


def mission(vehicle, seed):
    """(mission file text, waypoints in metres north and east of home)"""
    u = _uniforms(seed, 16)
    lat, lon, alt, _ = HOME
    size, height = (1.0, 100) if vehicle == "plane" else (0.35, 60)
    turn, way = 2 * math.pi * u[12], -1 if u[13] < 0.5 else 1
    ring = []
    for i in range(6):
        a, r = turn + way * 2 * math.pi * (i + 0.5 * (u[2 * i] - 0.5)) / 6, 900 + 500 * u[2 * i + 1]
        ring.append((r * math.cos(a), r * math.sin(a)))
    where = lambda n, e: f"{lat + n / 111319.5:.7f} {lon + e / 111319.5 / math.cos(math.radians(lat)):.7f}"
    rows = ["QGC WPL 110", f"0 1 0 16 0 0 0 0 {lat} {lon} {alt:.0f} 1", f"1 0 3 22 15 0 0 0 {where(300 * size, 0)} {height} 1"]
    for n, e in ring:
        # The recorder multiplied in this order. Another order changes the last digit and so the hash.
        y, x = lat + size * n / 111319.5, lon + size * e / 111319.5 / math.cos(math.radians(lat))
        rows.append(f"{len(rows) - 1} 0 3 16 0 0 0 0 {y:.7f} {x:.7f} {height + 20} 1")
    rows.append(f"{len(rows) - 1} 0 3 177 2 -1 0 0 0 0 0 1")
    return "\n".join(rows) + "\n", [[round(size * n, 1), round(size * e, 1)] for n, e in ring]


def mission_sha256(vehicle, case, seed, text):
    return hashlib.sha256(json.dumps([vehicle, case, seed, text, list(HOME)], sort_keys=True).encode()).hexdigest()


# --- checking recordings

def number(x, lo=0.0, hi=1e5):
    return type(x) in (int, float) and math.isfinite(x) and lo <= x <= hi


def optional(x, lo=0.0, hi=1e5):
    return x is None or number(x, lo, hi)


def keys(x, expected, where):
    need(isinstance(x, dict), f"{where}: expected an object")
    gone, extra = sorted(expected - set(x)), sorted(set(x) - expected)
    if "position_lost_after_s" in gone:
        raise EvidenceError(f"{where}: no position_lost_after_s, so it predates the GPS-loss correction and can't be used")
    need(not gone, f"{where}: {', '.join(gone[:3])} missing")
    need(not extra, f"{where}: unexpected field {', '.join(repr(k[:40]) for k in extra[:3])}")


def check_header(rec, where, name, vehicle, simulator, version, target):
    keys(rec, HEADER, where)
    fixed = {"format": 1, "kind": "autopilot", "label": f"{name} {version}", "estimator": target, "sim_version": simulator,
             "params": {}, "limit_m": ACROSS, "limit_vertical_m": UP, "cases": list(SCENARIOS), "seeds": list(ROUTES),
             "repeats": REPEATS, "autopilot_flights": len(SCENARIOS) * len(ROUTES) * REPEATS, "could_not_fly": 0}
    for k, v in fixed.items():
        same = rec[k] == v and not isinstance(rec[k], bool)
        need(same, f"{where}: {k} is {str(rec[k])[:60]!r}, expected {str(v)[:60]!r}")
    need(isinstance(rec["source_sha256"], str) and re.fullmatch("[0-9a-f]{64}", rec["source_sha256"]),
         f"{where}: source_sha256 is not a SHA-256")
    for k in ("deadreckon", "python", "numpy", "platform"):
        need(isinstance(rec[k], str) and re.fullmatch(r"[\w .+-]{1,60}", rec[k], re.A), f"{where}: {k} is not a plain version or name")
    need(number(rec["speedup"], 0.1) and number(rec["wall_s"]), f"{where}: speedup or wall_s is not a sensible number")
    need(isinstance(rec["flights"], list), f"{where}: flights is not a list")


def check_row(r, where):
    keys(r, ROW, where)
    say = lambda why: f"{where}: {why}"
    need(r["status"] == "flown", say(f"status is {str(r['status'])[:40]!r}, not 'flown'"))
    need(type(r["repeats"]) is int and r["repeats"] == REPEATS, say(f"expected {REPEATS} repeats"))
    votes = r["repeats_unsafe"]
    need(type(votes) is int and 0 <= votes <= REPEATS, say(f"repeats_unsafe must be a whole number from 0 to {REPEATS}"))
    for k in ("unsafe", "misled", "false_alarm"):
        need(type(r[k]) is bool, say(f"{k} must be true or false"))
    need(r["unsafe"] is (2 * votes > REPEATS), say(f"unsafe is {r['unsafe']}, but {votes} of {REPEATS} flights breached"))
    for k in ("worst_m", "worst_vertical_m", "end_m"):
        need(number(r[k]), say(f"{k} is not a sensible number"))
    for k in ("unsafe_at_s", "worst_after_m", "latency_s", "noticed_after_s"):
        need(optional(r[k]), say(f"{k} is neither null nor a sensible number"))
    lost = r["position_lost_after_s"]
    need(optional(lost, 0, 400), say("position_lost_after_s is neither null nor a sensible number"))
    need(r["came_down_at_s"] is None, say("came_down_at_s should be null: this recorder cannot fill it"))
    each = r["worst_m_of_each"]
    need(isinstance(each, list) and len(each) == REPEATS and all(number(x) for x in each),
         say(f"worst_m_of_each needs {REPEATS} sensible numbers"))
    need(r["worst_m"] in each, say("worst_m is not one of worst_m_of_each"))
    # The representative is the middle flight of the majority side, so a unanimous row's is the median of all three.
    if votes in (0, REPEATS):
        need(r["worst_m"] == sorted(each)[REPEATS // 2], say("worst_m is not the middle of three agreeing flights"))
    else:
        need(sum(x <= r["worst_m"] for x in each) >= 2, say("worst_m can't be the middle flight of the majority"))
    need((r["unsafe_at_s"] is not None) is r["unsafe"], say("unsafe_at_s and unsafe disagree"))
    need(not r["unsafe"] or r["worst_m"] > ACROSS or r["worst_vertical_m"] > UP, say("a breach needs a peak beyond a limit"))
    need(not r["misled"] or r["unsafe"], say("misled without a breach"))
    if r["case"] in FALSE_GPS:
        need(r["detection"] == ("missed" if r["noticed_after_s"] is None else "detected"), say("detection and noticed_after_s disagree"))
        need(r["latency_s"] == r["noticed_after_s"], say("latency_s and noticed_after_s disagree"))
    else:
        need(r["detection"] is None and r["latency_s"] is None, say("detection is recorded only while GPS is false"))
    need(r["false_alarm"] is (r["case"] == "open_sky" and r["noticed_after_s"] is not None), say("false_alarm and noticed_after_s disagree"))
    if lost is None and r["worst_after_m"] is not None:
        need(r["end_m"] <= r["worst_after_m"] + 0.011, say("end_m is above worst_after_m"))


def check_recording(rec, tracks, where, spec, version, target, missions):
    _, name, vehicle, simulator, _, _ = spec
    check_header(rec, where, name, vehicle, simulator, version, target)
    rows = {}
    for r in rec["flights"]:
        need(isinstance(r, dict) and r.get("case") in list(SCENARIOS) and r.get("seed") in list(ROUTES),
             f"{where}: a row has an unknown scenario or route")
        key = f"{r['case']}#{r['seed']}"
        need(key not in rows, f"{where} {key}: recorded twice")
        check_row(r, f"{where} {key}")
        need(r["replay_sha256"] == missions[vehicle, r["case"], r["seed"]],
             f"{where} {key}: replay_sha256 does not name this route and scenario")
        rows[key] = r
    gone = [f"{c}#{s}" for c in SCENARIOS for s in ROUTES if f"{c}#{s}" not in rows]
    need(not gone, f"{where} {(gone or [''])[0]}: no row for this route")
    unsafe = {k for k, r in rows.items() if r["unsafe"]}
    for k in sorted(unsafe ^ set(tracks)):
        need(k not in unsafe, f"{where} {k}: most flights breached but its track is missing")
        raise EvidenceError(f"{where} {k[:60]}: unexpected track")
    return rows


# --- tracks: one second apart, one decimal, representative flight of breached rows only

def check_track(s, r, where):
    """The track as whole decimetres, plus which samples hold no reported position."""
    keys(s, {"t", "p", "q", "scale", "on", "off"}, f"{where} track")
    say = lambda why: f"{where} track: {why}"
    t, n = s["t"], len(s["t"]) if isinstance(s["t"], list) else 0
    need(30 <= n <= 400 and all(isinstance(s[k], list) and len(s[k]) == n for k in ("p", "q", "scale")), say("lists differ in length"))
    need(all(number(x) for x in t) and abs(t[0] - 0.8) < 0.05 and all(abs(b - a - 1) < 0.05 for a, b in zip(t, t[1:])),
         say("times are not one second apart"))
    for k in ("p", "q"):
        need(all(isinstance(x, list) and len(x) == 3 and all(number(v, -1e5) for v in x) for x in s[k]), say(f"{k} is not a list of positions"))
    need(all(number(x, 0, 1e9) for x in s["scale"]), say("scale is not a list of sizes"))
    on, off = s["on"], s["off"]
    need(number(on, 85, 95) and number(off) and 0 < off - on <= WINDOW + 1, say("the fault window is not where the recorder puts it"))
    need(off - 3 <= t[-1] <= off + 45, say("it does not end when the fault window says"))
    need(off - on > WINDOW - 1 or t[-1] < off + 1, say("the fault stopped early but the track goes on"))
    p, q = s["p"], s["q"]
    need(all(math.dist(a, b) < 60 for a, b in zip(p, p[1:])), say("the aircraft jumps further than it can fly in a second"))
    across = [math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(p, q)]
    up = [abs(b[2] - a[2]) for a, b in zip(p, q)]
    slack = 0.16  # both positions are rounded to 0.1 m on each axis

    lost = r["position_lost_after_s"]
    first = n if lost is None else next((i for i, x in enumerate(t) if x >= on + lost - 0.06), n)
    missing, again = set(), None
    if first < n:
        # The recorder repeats the last position while none is reported, so the first change proves one was.
        i = first
        while i < n and q[i][:2] == q[first][:2]:
            missing.add(i)
            i += 1
        again = round(t[i] - on, 1) if i < n else None
        for k in range(max(i, 1), n):
            if q[k][:2] == q[k - 1][:2] and math.dist(p[k][:2], p[k - 1][:2]) >= 2:
                missing |= {k - 1, k}  # an aircraft on the move whose reported position stands still
            if on <= t[k] <= off and across[k] > r["worst_m"] + slack:
                missing.add(k)  # above the highest error that was scored, so it was not scored
    for i in range(n):
        if t[i] < on:
            need(across[i] <= ACROSS and up[i] <= UP, say(f"beyond a limit at {t[i]:g} s, before the fault"))
        elif t[i] <= off:
            need(i >= first or across[i] <= r["worst_m"] + slack, say(f"error at {t[i]:g} s is above the row's worst_m"))
            need(up[i] <= r["worst_vertical_m"] + 0.11, say(f"height error at {t[i]:g} s is above the row's worst_vertical_m"))
        elif lost is None:
            need(r["worst_after_m"] is not None and across[i] <= r["worst_after_m"] + slack,
                 say(f"error at {t[i]:g} s is above the row's worst_after_m"))
    at = r["unsafe_at_s"]
    need(on - 0.06 <= at <= off, say("unsafe_at_s is outside the fault"))
    second = [i for i in range(n) if at - 0.051 <= t[i] <= at + 1.051]
    need(second and all(across[i] > ACROSS - slack or up[i] > UP - 0.11 for i in second), say("no breach at unsafe_at_s"))
    need(not second or not all(i in missing and up[i] <= UP - 0.11 for i in second), say("a breach was scored where no position was reported"))

    whole = lambda x: round(x * 10)
    need(all(abs(v * 10 - whole(v)) < 1e-4 for x in p + q for v in x), say("positions are not rounded to 0.1 m"))
    steps = lambda x: [x[0]] + [b - a for a, b in zip(x, x[1:])]
    packed = {"on": round(on, 2), "off": round(off, 2), "t0": t[0], "p": [steps([whole(x[k]) for x in p]) for k in range(3)],
              "q": [steps([whole(x[k]) for x in q]) for k in range(3)], "r": steps([whole(min(x, 1e5)) for x in s["scale"]]),
              "missing": sorted(missing)}
    gaps, sample = [], lambda i: round(t[i] - on, 1)
    for i in sorted(missing):
        if gaps and gaps[-1][1] == sample(i):
            gaps[-1][1] = sample(i + 1) if i + 1 < n else sample(i)
        else:
            gaps.append([sample(i), sample(i + 1) if i + 1 < n else sample(i)])
    if gaps and lost is not None:
        gaps[0][0] = min(gaps[0][0], round(lost, 1))
    return packed, {"samples": n, "ends_after_s": sample(n - 1), "fault_s": round(off - on, 1), "reported_again_by_s": again, "gaps_s": gaps}


# --- statistics

Z = 1.959964


def rate(count, n):
    """A share with its 95% Wilson interval, computed as the archived comparisons compute it."""
    if not n:
        return {"count": None, "flights": 0, "rate": None, "ci95": None}
    p, z2 = count / n, Z ** 2
    mid, half = (p + z2 / (2 * n)) / (1 + z2 / n), Z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / (1 + z2 / n)
    return {"count": count, "flights": n, "rate": p, "ci95": [max(0.0, mid - half), min(1.0, mid + half)]}


def percentile(x, q):
    x = sorted(x)
    k = (len(x) - 1) * q / 100
    i = int(k)
    return x[i] + (x[min(i + 1, len(x) - 1)] - x[i]) * (k - i)


def route_interval(values, stat):
    """95% bootstrap interval, resampling whole routes. All 5^5 resamples are counted, so nothing is random."""
    out = []
    for drawn in itertools.combinations_with_replacement(ROUTES, len(ROUTES)):
        ways = math.factorial(len(drawn))
        for r in set(drawn):
            ways //= math.factorial(drawn.count(r))
        out += [stat([x for r in drawn for x in values[r]])] * ways
    return [round(percentile(out, 2.5), 4), round(percentile(out, 97.5), 4)]


def mcnemar(a, b):
    n = a + b
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(min(a, b) + 1)) / 2 ** n) if n else 1.0


def unanimous(r):
    return r["repeats_unsafe"] in (0, REPEATS)


def change(o, n):
    if o["unsafe"] == n["unsafe"]:
        return "same"
    if not (unanimous(o) and unanimous(n)):
        return "inconclusive"
    return "new" if n["unsafe"] else "resolved"


def rebuild(old, new, a, b):
    """The archived comparison.json, worked out again from the rows."""
    def side(rows):
        lied = [r for r in rows if r["detection"]]
        caught = [r["latency_s"] for r in lied if r["detection"] == "detected"]
        return {"unsafe": rate(sum(r["unsafe"] for r in rows), len(rows)), "misled": rate(sum(r["misled"] for r in rows), len(rows)),
                "crashed": 0, "detected": rate(len(caught), len(lied)),
                "median_latency_of_detected_s": median(caught) if caught else None,
                "false_alarms": rate(sum(r["false_alarm"] for r in rows), len(rows)), "median_worst_m": median(r["worst_m"] for r in rows)}

    def part(names):
        two = [(old[k], new[k]) for k in names]
        intro, fixed = ([k for k in names if change(old[k], new[k]) == c] for c in ("new", "resolved"))
        flips = {s: [n["unsafe"] - o["unsafe"] for o, n in two if o["seed"] == s] for s in ROUTES}
        worse = {s: [n["worst_m"] - o["worst_m"] for o, n in two if o["seed"] == s] for s in ROUTES}
        every = lambda x: [v for s in ROUTES for v in x[s]]
        mean = lambda x: sum(x) / len(x)
        return {"flights": len(two), "introduced": intro, "fixed": fixed, "still_unsafe": sum(o["unsafe"] and n["unsafe"] for o, n in two),
                "baseline": side([o for o, _ in two]), "candidate": side([n for _, n in two]),
                "unsafe_change": {"mean": round(mean(every(flips)), 4), "ci95": route_interval(flips, mean), "p_mcnemar": mcnemar(len(intro), len(fixed))},
                "worst_error_change_m": {"median": round(median(every(worse)), 2), "ci95": route_interval(worse, median)}}

    names = list(old)
    return {"format": 1, "kind": "autopilot", "sim_version": a["sim_version"], "limit_m": ACROSS,
            "baseline": {k: a[k] for k in IDENTITY}, "candidate": {k: b[k] for k in IDENTITY}, "seeds": list(ROUTES),
            "overall": part(names), "cases": {c: part([k for k in names if old[k]["case"] == c]) for c in SCENARIOS},
            "uncertain": [k for k in names if change(old[k], new[k]) == "inconclusive"], "not_flown": [],
            "autopilot_flights": [a["autopilot_flights"], b["autopilot_flights"]], "repeats": [REPEATS, REPEATS], "params": [{}, {}]}


def agree(saved, fresh, where):
    """Compares every value. Returns how many there were."""
    if isinstance(fresh, dict):
        need(isinstance(saved, dict) and set(saved) == set(fresh), f"{where}: fields differ from those the rows give")
        return sum(agree(saved[k], v, f"{where} {k}") for k, v in fresh.items()) or 1
    if isinstance(fresh, list):
        need(isinstance(saved, list) and len(saved) == len(fresh), f"{where}: is {str(saved)[:60]}, but the rows give {str(fresh)[:60]}")
        return sum(agree(a, b, where) for a, b in zip(saved, fresh)) or 1
    numeric = type(fresh) in (int, float) and type(saved) in (int, float)
    same = math.isclose(saved, fresh, rel_tol=1e-9, abs_tol=1e-9) if numeric else type(saved) is type(fresh) and saved == fresh
    need(same, f"{where}: is {str(saved)[:60]}, but the rows give {str(fresh)[:60]}")
    return 1


# --- the model

def seconds(x):
    return f"{x:.0f} s" if x >= 10 else f"{x:.1f} s"


def position(r, facts):
    """What is known about missing positions. One flight of three, and only the first loss is timed."""
    lost = r["position_lost_after_s"]
    timing = "none" if lost is None else "in_window" if lost <= WINDOW else "after_window"
    ended = facts["fault_s"] if facts and facts["fault_s"] < WINDOW - 1 else None
    until = min(WINDOW, facts["ends_after_s"]) if facts else WINDOW
    spans = []
    if timing != "in_window":
        spans.append(["reported", 0, until])
    elif facts:
        at = 0
        for a, b in facts["gaps_s"]:
            if a >= until:
                break
            spans += [["reported", at, a]] * (a > at) + [["missing", a, min(b, until)]]
            at = min(b, until)
        spans += [["reported", at, until]] * (at < until)
    else:
        spans += [["reported", 0, lost], ["unknown", lost, until]]
    return {"first_loss_after_s": lost, "timing": timing, "reported_again_by_s": facts["reported_again_by_s"] if facts else None,
            "position_scored_after_window": r["worst_after_m"] is not None, "recording_ended_after_s": ended,
            "window": [{"state": s, "from_s": round(a, 1), "to_s": round(b, 1)} for s, a, b in spans],
            "source": "track" if facts and lost is not None else "row", "other_flights": "not archived"}


def side_of(r, facts):
    votes, where = r["repeats_unsafe"], position(r, facts)
    outcome = ("breached" if votes == REPEATS else "split" if votes else
               "position_unavailable" if where["timing"] == "in_window" else "no_breach_scored")
    return {
        "breaches": votes, "flights": REPEATS, "majority_breached": r["unsafe"], "outcome": outcome,
        "peak_across_m_of_each": r["worst_m_of_each"],
        "representative": {
            "peak_across_m": r["worst_m"], "peak_vertical_m": r["worst_vertical_m"],
            "peaks_beyond_limit": ["across"] * (r["worst_m"] > ACROSS) + ["vertical"] * (r["worst_vertical_m"] > UP),
            "breach_after_s": None if facts is None else round(r["unsafe_at_s"] - facts["on"], 1),
            "claimed_within_limit_during_breach": r["misled"] if r["unsafe"] else None,
            "doubt_after_s": r["noticed_after_s"], "position": where,
            # After a loss the archived end_m is measured from a held position, so it is withheld.
            "end_error_m": r["end_m"] if r["position_lost_after_s"] is None else None,
            "track": {k: facts[k] for k in ("samples", "ends_after_s")} if facts else None}}


def comparable(o, n):
    """Why the two representative peaks can't be subtracted, or None if they can."""
    sides = [x["representative"]["position"] for x in (o, n)]
    if any(p["timing"] == "in_window" for p in sides):
        return "a position was lost during the fault, so the two peaks cover different stretches"
    if any(p["recording_ended_after_s"] is not None for p in sides):
        return "a flight ended during the fault, so the two peaks cover different stretches"
    return None


def describe(kind, o, n, old, new):
    """The row in one or two plain sentences. No breach is never called safe."""
    count = lambda x: "every flight" if x == REPEATS else "no flight" if x == 0 else f"{x} of {REPEATS} flights"
    lost = [x["representative"]["position"] for x in (o, n)]
    here = [p["timing"] == "in_window" for p in lost]
    if kind in ("new", "resolved"):
        text = f"{'New failure' if kind == 'new' else 'Resolved'}: {count(o['breaches'])} breached on {old}, {count(n['breaches'])} on {new}."
    elif kind == "inconclusive":
        text = f"Inconclusive: {count(o['breaches'])} breached on {old} and {count(n['breaches'])} on {new}, but the repeats disagree."
    elif o["breaches"] == n["breaches"] == REPEATS:
        text = "Every flight breached on both releases."
    elif o["breaches"] or n["breaches"]:
        text = f"Majority unchanged, but the repeats disagree: {count(o['breaches'])} breached on {old}, {count(n['breaches'])} on {new}."
    else:
        text = "No breach was scored on either release."
    back = lambda p: "" if p["reported_again_by_s"] is None else f" and reported one again by {seconds(p['reported_again_by_s'])}"
    if all(here):
        text += (f" Both representative flights lost their position: {old} at {seconds(lost[0]['first_loss_after_s'])}{back(lost[0])};"
                 f" {new} at {seconds(lost[1]['first_loss_after_s'])}{back(lost[1])}.")
    elif any(here):
        i = here.index(True)
        text += (f" Of the two representative flights, only {(old, new)[i]} lost its position during the fault,"
                 f" at {seconds(lost[i]['first_loss_after_s'])}{back(lost[i])}.")
    ended = [p["recording_ended_after_s"] for p in lost]
    if any(e is not None for e in ended):
        when = " and ".join(f"{seconds(e)} on {v}" for e, v in zip(ended, (old, new)) if e is not None)
        text += f" The recording stopped before the fault did: {when}."
    if any(here) and not o["breaches"] and not n["breaches"]:
        text += " Error across was not scored while the position was missing, so this is missing evidence, not a pass."
    return text


def load(path, any_archive=False, _tracks=None):
    """The checked evidence, exactly as written to the JSON file. Raises EvidenceError if anything disagrees."""
    members, sha, size = read_members(path, any_archive)
    pinned = sha == ARCHIVE_SHA256
    text = {(v, s): mission(v, s) for v in ("copter", "plane") for s in ROUTES}
    missions = {(v, c, s): mission_sha256(v, c, s, text[v, s][0]) for v, s in text for c in SCENARIOS}
    builds, pairs, binaries, values, samples = {}, [], {}, 0, 0
    for spec, (folder, *two) in zip(PAIRS, folders()):
        ident, name, vehicle, _, versions, targets = spec
        recs, rows, facts = [], [], []
        for b, version, target in zip(two, versions, targets):
            rec, tracks = members[f"{b}/recording.json"][0], members[f"{b}/replays.json"][0]
            mine = check_recording(rec, tracks, b, spec, version, target, missions)
            need(rec["source_sha256"] not in binaries, f"{b}: same binary as {binaries.get(rec['source_sha256'])}, so there is nothing to compare")
            binaries[rec["source_sha256"]] = b
            known = {}
            for k, s in tracks.items():
                packed, known[k] = check_track(s, mine[k], f"{b} {k}")
                known[k]["on"] = s["on"]
                samples += known[k]["samples"]
                if _tracks is not None:
                    _tracks[f"{b} {k}"] = packed
            recs.append(rec)
            rows.append(mine)
            facts.append(known)
        saved = f"{folder}/comparison.json"
        fresh = rebuild(*rows, *recs)
        values += agree(members[saved][0], fresh, saved)

        out = []
        for case in SCENARIOS:
            for s in ROUTES:
                k = f"{case}#{s}"
                o, n = (side_of(rows[i][k], facts[i].get(k)) for i in (0, 1))
                kind, why = change(rows[0][k], rows[1][k]), comparable(o, n)
                out.append({"key": k, "scenario": case, "route": s, "mission_sha256": rows[0][k]["replay_sha256"], "change": kind,
                            "repeats_agree": unanimous(rows[0][k]) and unanimous(rows[1][k]),
                            "summary": describe(kind, o, n, *versions), "older": o, "newer": n,
                            "peak_across_change_m": None if why else round(n["representative"]["peak_across_m"] - o["representative"]["peak_across_m"], 2),
                            "peak_change_withheld": why})

        def totals(side, some):
            got = [r[side] for r in some]
            when = [g["representative"]["position"]["timing"] for g in got]
            return {"flights": REPEATS * len(got), "breaches": sum(g["breaches"] for g in got), "routes": len(got),
                    "majority_failures": sum(g["majority_breached"] for g in got), "split_votes": sum(0 < g["breaches"] < REPEATS for g in got),
                    "majority_share": rate(sum(g["majority_breached"] for g in got), len(got))["rate"],
                    "position_lost_in_window": when.count("in_window"), "position_lost_after_window": when.count("after_window")}

        def lost_only(side, other):
            during = lambda r, x: r[x]["representative"]["position"]["timing"] == "in_window"
            return [r["key"] for r in out if during(r, side) and not during(r, other)]

        def group(some, part):
            peaks = [r["peak_across_change_m"] for r in some if r["peak_across_change_m"] is not None]
            return {"matched": len(some), **{c: [r["key"] for r in some if r["change"] == c] for c in ("new", "resolved", "inconclusive")},
                    "split_but_majority_unchanged": [r["key"] for r in some if r["change"] == "same" and not r["repeats_agree"]],
                    "older": totals("older", some), "newer": totals("newer", some),
                    "share_change": {"mean": part["unsafe_change"]["mean"], "ci95_by_route": part["unsafe_change"]["ci95"], "p_mcnemar": part["unsafe_change"]["p_mcnemar"]},
                    "peak_across_change_m": {"median": round(median(peaks), 2) if peaks else None, "routes_compared": len(peaks),
                                             "archived_median_over_all_routes": part["worst_error_change_m"]["median"]}}

        scenarios = []
        for c in SCENARIOS:
            g = group([r for r in out if r["scenario"] == c], fresh["cases"][c])
            for x in ("older", "newer"):
                g[x]["majority_ci95"] = [round(v, 4) for v in rate(g[x]["majority_failures"], len(ROUTES))["ci95"]]
            scenarios.append({"scenario": c, "name": SCENARIOS[c], **g})
        controls = [r for r in out if r["scenario"] == "open_sky"]
        pairs.append({"id": ident, "folder": folder, "name": name, "vehicle": vehicle, "older": two[0], "newer": two[1], "versions": list(versions),
                      **{("total_" + k if k in ("older", "newer") else k): v for k, v in group(out, fresh["overall"]).items()},
                      "position_lost_only_in_older": lost_only("older", "newer"), "position_lost_only_in_newer": lost_only("newer", "older"),
                      "scenarios": scenarios, "rows": out})
        for b, side, rec, version in zip(two, ("older", "newer"), recs, versions):
            t = totals(side, out)
            builds[b] = {"label": rec["label"], "version": version, "vehicle": vehicle, "target": rec["estimator"], "binary_sha256": rec["source_sha256"],
                         "simulator": rec["sim_version"], "recorder": f"deadreckon {rec['deadreckon']}, Python {rec['python']}, NumPy {rec['numpy']}",
                         "platform": rec["platform"], "recording_minutes": round(rec["wall_s"] / 60, 1), "packed": members[f"{b}/recording.json"][3],
                         "flights": t["flights"], "combinations": t["routes"], "breaches": t["breaches"], "majority_failures": t["majority_failures"],
                         "split_votes": t["split_votes"], "control_flights": REPEATS * len(controls), "control_breaches": sum(r[side]["breaches"] for r in controls),
                         "position_lost_in_window": t["position_lost_in_window"], "position_lost_after_window": t["position_lost_after_window"]}
    total = lambda k: sum(b[k] for b in builds.values())
    packed = sorted({m[3] for m in members.values()})
    return {
        "format": 1, "tool": TOOL,
        "archive": {"sha256": sha, "bytes": size, "pinned": pinned, "packed": packed,
                    "members": [{"name": n, "sha256": m[1], "bytes": m[2]} for n, m in sorted(members.items())]},
        "limits": {"across_m": ACROSS, "vertical_m": UP, "held_for_s": 1, "fault_window_s": WINDOW},
        "scenarios": [{"id": c, "name": n, "control": c == "open_sky"} for c, n in SCENARIOS.items()], "routes": list(ROUTES),
        "totals": {"builds": len(builds), "pairs": len(pairs), "matched": sum(p["matched"] for p in pairs), **{k: total(k) for k in
                   ("flights", "breaches", "majority_failures", "split_votes", "control_flights", "control_breaches", "position_lost_in_window", "position_lost_after_window")},
                   **{k: sum(len(p[k]) for p in pairs) for k in ("new", "resolved", "inconclusive", "split_but_majority_unchanged")}},
        "dates": {"flights": None, "releases": None, "packed": packed,
                  "history": [{"when": w, "commit": c, "what": x} for w, c, x in HISTORY] if pinned else []},
        "builds": builds, "pairs": pairs,
        "missions": {v: {s: text[v, s][1] for s in ROUTES} for v in ("copter", "plane")},
        "checks": {"rows": sum(b["combinations"] for b in builds.values()), "mission_hashes_recomputed": sum(b["combinations"] for b in builds.values()),
                   "archived_comparison_values_recomputed": values, "tracks": len([1 for p in pairs for r in p["rows"] for x in ("older", "newer") if r[x]["representative"]["track"]]),
                   "track_samples": samples}}


# --- output

def to_json(model):
    return json.dumps(model, indent=1, allow_nan=False) + "\n"


def build(path, any_archive=False):
    """{file name: text}"""
    tracks = {}
    model = load(path, any_archive, tracks)
    return {JSON_NAME: to_json(model), HTML_NAME: render(model, tracks)}


def embed(x):
    """JSON that can't end its script element, whatever it holds."""
    return json.dumps(x, separators=(",", ":"), allow_nan=False).replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


def render(model, tracks):
    digest = lambda x: "'sha256-" + base64.b64encode(hashlib.sha256(x.encode()).digest()).decode() + "'"
    policy = f"default-src 'none'; script-src {digest(SCRIPT)}; style-src {digest(STYLE)}; base-uri 'none'; form-action 'none'"
    t = model["totals"]
    words = {0: "No", 1: "One", 2: "Two", 3: "Three", 4: "Four", 5: "Five"}
    say = lambda n, what: f"{words.get(n, n)} {what}{'' if n == 1 else 's'}"
    confirmed = t["new"] + t["resolved"]
    deck = (f"{t['flights']:,} archived simulator flights. Each pair of releases flew the same eight scenarios on the same five routes, three times each. "
            f"{say(confirmed, 'change')} {'was' if confirmed == 1 else 'were'} confirmed and {say(t['inconclusive'], 'change').lower()} "
            f"{'was' if t['inconclusive'] == 1 else 'were'} inconclusive. That does not show the releases are equivalent.")
    page = PAGE
    for k, v in {"POLICY": policy, "STYLE": STYLE, "SCRIPT": SCRIPT, "DECK": deck, "EVIDENCE": embed(model), "TRACKS": embed(tracks),
                 "PINNED": "" if model["archive"]["pinned"] else '<p class="alert" role="note"><b>Not the pinned archive.</b> Its contents agree with each other, but it is not the file this viewer was made for.</p>'}.items():
        page = page.replace(f"@@{k}@@", v, 1)
    return page


def write(out, files):
    out.mkdir(parents=True, exist_ok=True)
    ready = []
    try:
        for name, text in files.items():
            temporary = out / f".{name}.{os.getpid()}.part"
            ready.append((temporary, out / name))
            temporary.write_bytes(text.encode("utf-8"))
        for temporary, final in ready:
            os.replace(temporary, final)
    finally:
        for temporary, _ in ready:
            if temporary.exists():
                temporary.unlink()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("archive", type=Path, nargs="?", metavar="ARCHIVE", help=f"{ARCHIVE_NAME}; see above for what is used without it")
    p.add_argument("--out", type=Path, required=True, metavar="DIR", help=f"folder for {JSON_NAME} and {HTML_NAME}")
    p.add_argument("--any-archive", action="store_true", help="accept another SHA-256; every other check still runs and the page says so")
    p.add_argument("--check", action="store_true", help="write nothing; exit 1 if DIR differs from a fresh build")
    try:
        a = p.parse_args(argv)
    except SystemExit as e:
        return e.code
    try:
        files = build(a.archive or find_archive(), a.any_archive)
    except FileNotFoundError as e:
        print(e, file=sys.stderr)
        return 2
    except EvidenceError as e:
        print("rejected: " + " ".join(str(e).split()), file=sys.stderr)
        return 3
    if a.check:
        differs = [n for n, text in files.items() if not (a.out / n).is_file() or (a.out / n).read_bytes() != text.encode("utf-8")]
        for n in differs:
            print(f"differs or missing: {a.out / n}", file=sys.stderr)
        if not differs:
            print("Both files match a fresh build.")
        return 1 if differs else 0
    try:
        write(a.out, files)
    except OSError as e:
        print(f"cannot write to {a.out}: {e.strerror or e}", file=sys.stderr)
        return 2
    model = json.loads(files[JSON_NAME])
    t = model["totals"]
    print(f"{t['flights']} flights, {t['matched']} matched routes: {t['new']} new, {t['resolved']} resolved, {t['inconclusive']} inconclusive, {t['split_votes']} split votes.")
    for n in files:
        print(f"wrote {a.out / n}")
    return 0


PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="@@POLICY@@">
<title>Paired autopilot releases · deadreckon</title>
<style>@@STYLE@@</style>
</head>
<body>
<main>
<header>
<p class="brand">deadreckon <span>simulator evidence, read offline</span></p>
<h1>Paired autopilot releases</h1>
<p class="deck">@@DECK@@</p>
</header>
@@PINNED@@
<noscript><p class="alert">This page needs JavaScript to draw. The same evidence is in paired-releases.json.</p></noscript>
<fieldset class="pairs"><legend>Release pair</legend><div id="pairs"></div></fieldset>

<section id="summary" aria-live="polite"></section>

<div class="work">
<section aria-labelledby="h-routes">
<h2 id="h-routes">Matched routes</h2>
<p class="note">Each cell is one route flown three times by each release. Select one to compare.</p>
<div class="chips" id="filters" role="group" aria-label="Highlight routes"></div>
<div class="legend" id="routes-legend"></div>
<div class="scroll"><table class="matrix" id="matrix"></table></div>
<h2 id="h-position">Missing positions</h2>
<p class="note" id="position-note"></p>
<div class="legend" id="position-legend"></div>
<div id="position"></div>
</section>
<section id="detail" aria-live="polite" aria-label="Selected route"></section>
</div>

<section aria-labelledby="h-track">
<h2 id="h-track"></h2>
<div id="flight"></div>
</section>

<section aria-labelledby="h-uncertain">
<h2 id="h-uncertain">How sure these shares are</h2>
<p class="note" id="uncertain-note"></p>
<div class="legend" id="uncertain-legend"></div>
<div id="uncertain"></div>
</section>

<section aria-labelledby="h-dates">
<h2 id="h-dates">Versions and dates</h2>
<p class="note" id="dates-note"></p>
<div class="scroll"><table class="plain" id="versions"></table></div>
<ol class="dates" id="dates"></ol>
</section>

<section aria-labelledby="h-limits">
<h2 id="h-limits">What the archive can't tell you</h2>
<ul id="limits"></ul>
</section>

<details><summary>All 40 routes as a table</summary><div class="scroll"><table class="plain" id="rows"></table></div></details>
<details><summary>What was checked before this page was made</summary><ul id="checks"></ul></details>
</main>
<svg id="ns" width="0" height="0" aria-hidden="true"></svg>
<script type="application/json" id="evidence">@@EVIDENCE@@</script>
<script type="application/json" id="tracks">@@TRACKS@@</script>
<script>@@SCRIPT@@</script>
</body>
</html>
"""
STYLE = r""":root{color-scheme:light;--page:#f5f7f7;--card:#ffffff;--ink:#17272b;--soft:#52646a;--line:#d9e1e1;--wash:#eef3f3;--pick:#17272b;--warn:#fff3d6;--warn-ink:#6b4700;--older:#257de0;--newer:#f47230}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--page:#121718;--card:#191919;--ink:#e8eded;--soft:#a3b1b3;--line:#333c3d;--wash:#232a2b;--pick:#e8eded;--warn:#3d3013;--warn-ink:#ffd98a;--older:#338ced;--newer:#e76624}}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--ink);font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
main{max-width:1240px;margin:0 auto;padding:28px 28px 64px}
.brand{margin:0 0 20px;font-weight:650}.brand span{font-weight:400;color:var(--soft);margin-left:6px}
h1{font-size:32px;line-height:1.15;letter-spacing:-.02em;margin:0 0 10px;text-wrap:balance}
h2{font-size:19px;line-height:1.3;letter-spacing:-.01em;margin:0 0 4px}
h3{font-size:15px;margin:22px 0 6px}
p{margin:0 0 12px;max-width:74ch}
.deck{font-size:17px;color:var(--soft)}
.note{color:var(--soft);font-size:14px}
.alert{background:var(--warn);color:var(--warn-ink);padding:10px 14px;border-radius:8px}
section{margin-top:36px}
.pairs{border:0;padding:0;margin:24px 0 0}.pairs legend{padding:0;font-size:14px;color:var(--soft);margin-bottom:6px}
#pairs{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
button{font:inherit;color:inherit;cursor:pointer}
.pair{text-align:left;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.pair b,.pair span{display:block}.pair span{font-size:14px;color:var(--soft)}
.pair[aria-pressed=true]{border-color:var(--pick);box-shadow:inset 0 0 0 1px var(--pick)}
button:hover{background:var(--wash)}
:focus-visible{outline:3px solid var(--older);outline-offset:2px}
#summary{margin-top:24px;display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:12px 40px;align-items:start}#summary p{font-size:16px}
table{border-collapse:collapse;font-variant-numeric:tabular-nums}
th{font-weight:600}
.plain,.sides{width:100%;font-size:14px}
.plain th,.plain td,.sides th,.sides td{text-align:left;vertical-align:top;padding:7px 12px 7px 0;border-bottom:1px solid var(--line)}
.sides tbody th{font-weight:400;color:var(--soft);width:42%}
.sides td{width:29%}
.plain .hash{font:12px/1.5 ui-monospace,SFMono-Regular,Menlo,monospace;overflow-wrap:anywhere;min-width:200px}
.plain tr.on th{box-shadow:inset 3px 0 0 var(--pick);padding-left:10px}
.scroll{overflow-x:auto}
.work{display:grid;grid-template-columns:minmax(0,1.32fr) minmax(0,1fr);gap:28px;align-items:start;margin-top:36px}
.work>section{margin:0}
#detail{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:20px 22px}
#h-position{margin-top:32px}
.chips{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0}
.chip{background:var(--card);border:1px solid var(--line);border-radius:99px;padding:4px 12px;font-size:14px;min-height:30px}
.chip[aria-pressed=true]{background:var(--ink);color:var(--card);border-color:var(--ink)}
.legend{display:flex;flex-wrap:wrap;gap:4px 16px;font-size:13px;color:var(--soft);margin:8px 0}
.legend span{display:inline-flex;align-items:center;gap:6px}
.legend svg{flex:none}
.matrix{width:100%;min-width:640px;table-layout:fixed}
.matrix thead th{font-size:13px;color:var(--soft);font-weight:400;padding:4px;text-align:left}
.matrix tbody th{font-size:14px;font-weight:400;text-align:left;padding:6px 10px 6px 0;line-height:1.3}
.matrix col.name{width:19%}
.matrix td{padding:2px;height:1px}
.cell{display:block;width:100%;height:100%;min-height:46px;background:var(--card);border:1px solid var(--line);border-radius:7px;padding:5px;text-align:left;font-size:11.5px;line-height:17px}
.cell>span{display:flex;align-items:center;gap:4px;white-space:nowrap;height:17px}
.cell svg{flex:none}
.cell .word{color:var(--warn-ink)}
.cell.unsure{background:var(--warn);border-color:transparent}
.cell.unsure .tag{color:var(--warn-ink)}
.tag{color:var(--soft)}
.cell.dim{opacity:.32}
.cell[aria-pressed=true]{border-color:var(--pick);box-shadow:inset 0 0 0 1.5px var(--pick)}
.verdict{font-size:16px}.sides+.note{margin-top:12px}
.flight{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.15fr);gap:20px 36px;align-items:start;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 22px;margin-top:10px}
.flight.one{display:block}
.key{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px}
.key.older{background:var(--older)}.key.newer{background:var(--newer)}
.maps{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
.maps figure{margin:0}.maps figcaption{font-size:13px;margin-bottom:4px}
.empty{color:var(--soft);font-size:14px;background:var(--wash);border-radius:8px;padding:14px;margin:0}
.bar{display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center;font-size:14px}
.bar label{display:inline-flex;gap:6px;align-items:center}
input[type=range]{width:100%;accent-color:var(--ink);margin:4px 0 0}
.readout{font-size:14px;min-height:66px;margin:6px 0 0;font-variant-numeric:tabular-nums}
.readout div{display:flex;gap:4px;align-items:baseline}
svg{display:block}svg text{fill:var(--soft);font:12px -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;font-variant-numeric:tabular-nums}
svg text.ink{fill:var(--ink)}
.grid{stroke:var(--line);stroke-width:1}.limit{stroke:var(--soft);stroke-width:1.5;stroke-dasharray:6 4}
.older{--c:var(--older)}.newer{--c:var(--newer)}
.line{fill:none;stroke:var(--c);stroke-width:2;stroke-linejoin:round;stroke-linecap:round}
.claim{fill:none;stroke:var(--c);stroke-width:1.5;opacity:.45}
.truth{fill:none;stroke:var(--ink);stroke-width:1.5;stroke-linejoin:round}
.plan{fill:none;stroke:var(--line);stroke-width:2}
.fill{fill:var(--c)}.ring{fill:var(--card);stroke:var(--c);stroke-width:2}.halo{stroke:var(--card);stroke-width:2}
.hatch{stroke:var(--c);stroke-width:2}
.mark{stroke:var(--ink);stroke-width:2}.cross{stroke:var(--soft);stroke-width:1}
.window{fill:var(--wash)}
.rowhit{fill:transparent;cursor:pointer}.rowpick{fill:var(--wash)}
details{border-top:1px solid var(--line);padding:12px 0;margin-top:28px}details+details{margin-top:0}
summary{cursor:pointer;font-weight:600}details>*:not(summary){margin-top:10px}
ul{padding-left:20px;margin:8px 0}li{margin:4px 0;max-width:80ch}
.dates{list-style:none;padding:0;margin:14px 0 0;font-size:14px}.dates li{display:flex;gap:16px;max-width:none}.dates time{flex:none;width:200px;color:var(--soft);font-variant-numeric:tabular-nums}
@media (max-width:980px){.work,.flight,#summary{grid-template-columns:minmax(0,1fr)}#pairs{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:560px){main{padding:18px 16px 48px}h1{font-size:26px}#detail,.flight{padding:16px 14px}.maps{grid-template-columns:minmax(0,1fr)}.dates li{display:block}.dates time{display:block}}
@media (prefers-reduced-motion:no-preference){.cell{transition:opacity .15s}}
@media print{body{background:#fff}.chips,input[type=range]{display:none}.work{display:block}}
"""
SCRIPT = r"""'use strict';
const E=JSON.parse(document.getElementById('evidence').textContent);
const T=JSON.parse(document.getElementById('tracks').textContent);
const NS=document.getElementById('ns').namespaceURI;
const $=id=>document.getElementById(id);
const SIDES=['older','newer'];
const NAME=Object.fromEntries(E.scenarios.map(s=>[s.id,s.name.replace(/(\d) /g,'$1\u00a0')]));
const LIMIT={across:E.limits.across_m,vertical:E.limits.vertical_m}, WINDOW=E.limits.fault_window_s;
const state={pair:0,key:'',filter:'all',axis:'across',claims:false,at:0};

// --- building blocks. Text always goes in as text, never as markup.
function add(n,kids){for(const k of kids.flat())if(k!==null&&k!==undefined&&k!==false)n.append(k);return n;}
function h(tag,props,...kids){
  const n=document.createElement(tag);
  for(const [k,v] of Object.entries(props||{})){
    if(k==='on')for(const [e,f] of Object.entries(v))n.addEventListener(e,f);
    else if(v!==null&&v!==undefined&&v!==false)n.setAttribute(k,v);
  }
  return add(n,kids);
}
function s(tag,attrs,...kids){
  const n=document.createElementNS(NS,tag);
  for(const [k,v] of Object.entries(attrs||{}))if(v!==null&&v!==undefined)n.setAttribute(k,v);
  return add(n,kids);
}
function fill(id,...kids){const n=typeof id==='string'?$(id):id;n.replaceChildren();return add(n,kids);}
const fixed=(x,d)=>x.toFixed(d).replace('-','\u2212');
const metres=x=>x>=100?fixed(x,0)+' m':fixed(x,1)+' m';
const secs=x=>fixed(x,1)+' s';
const signed=(x,d)=>(x>0?'+':'')+fixed(x,d);
const percent=x=>Math.round(100*x)+'%';
const plural=(n,one,many)=>n+' '+(n===1?one:many||one+'s');
const pair=()=>E.pairs[state.pair];
const version=i=>pair().versions[i];
const row=()=>pair().rows.find(r=>r.key===state.key);
const place=side=>side.representative.position;
const during=side=>place(side).timing==='in_window';
const track=(i,r)=>T[pair()[SIDES[i]]+' '+r.key];

/* "GPS lost on routes 1, 2 and 3" */
function where(keys){
  const by=new Map();
  for(const k of keys){const at=k.lastIndexOf('#'),c=k.slice(0,at);by.set(c,[...(by.get(c)||[]),k.slice(at+1)]);}
  return [...by].map(([c,r])=>`\u201c${NAME[c]}\u201d on ${r.length===E.routes.length?'every route':`route${r.length>1?'s':''} ${r.length>1?r.slice(0,-1).join(', ')+' and '+r[r.length-1]:r[0]}`}`).join('; ');
}
function ticks(max,count){
  const raw=max/count,p=10**Math.floor(Math.log10(raw)),step=[1,2,5,10].map(x=>x*p).find(x=>x>=raw),out=[];
  for(let v=0;v<=max+1e-9;v+=step)out.push(+v.toFixed(6));
  return out;
}
function dots(side,i){
  const g=s('svg',{class:SIDES[i],width:32,height:11,'aria-hidden':'true'});
  for(let k=0;k<side.flights;k++)g.append(k<side.breaches?s('circle',{class:'fill',cx:4.5+11.5*k,cy:5.5,r:4.5}):s('circle',{class:'ring',cx:4.5+11.5*k,cy:5.5,r:3.5}));
  return g;
}
const key=i=>h('i',{class:'key '+SIDES[i]});
const swatch=(cls,...shape)=>s('svg',{class:cls,width:18,height:11,'aria-hidden':'true'},...shape);
const legendVersions=()=>[0,1].map(i=>h('span',{},key(i),version(i)));
function hatch(id,i){return s('pattern',{id,class:SIDES[i],width:5,height:5,patternUnits:'userSpaceOnUse',patternTransform:'rotate(45)'},s('line',{class:'hatch',x1:0,x2:0,y1:0,y2:5}));}

// --- the pair
function drawPairs(){
  fill('pairs',E.pairs.map((p,i)=>{
    const lost=[p.total_older,p.total_newer].map(t=>t.position_lost_in_window);
    const changes=[['new','new'],['resolved','resolved'],['inconclusive','inconclusive']].filter(([k])=>p[k].length).map(([k,w])=>p[k].length+' '+w).join(', ');
    return h('button',{type:'button',class:'pair','aria-pressed':String(i===state.pair),on:{click:()=>choose(i)}},
      h('b',{},`${p.name} ${p.versions[0]} \u2192 ${p.versions[1]}`),h('span',{},changes?'Breach votes: '+changes:'Breach votes: no change'),
      h('span',{},lost[0]===lost[1]?`Position lost: ${lost[0]} of ${p.matched} on both`:`Position lost: ${lost[0]} \u2192 ${lost[1]} of ${p.matched}`));
  }));
}
function drawSummary(){
  const p=pair(),a=p.total_older,b=p.total_newer,c=p.share_change,ci=c.ci95_by_route;
  const line=(name,f)=>h('tr',{},h('th',{scope:'row'},name),h('td',{},f(a)),h('td',{},f(b)));
  const none=!p.new.length&&!p.resolved.length;
  const said=[none?'No change was confirmed.':`${plural(p.new.length,'new failure')} and ${p.resolved.length} resolved.`];
  if(p.inconclusive.length)said.push(`On ${plural(p.inconclusive.length,'route')} the majority changed but the flights disagreed, so the result is inconclusive: ${where(p.inconclusive)}.`);
  if(ci[0]===0&&ci[1]===0)said.push('No majority changed on any route, so resampling the routes shows no spread. Five routes can\u2019t show the releases are equivalent.');
  else said.push(`The share of routes where most flights breached moved by ${signed(100*c.mean,1)} points (95% interval ${signed(100*ci[0],1)} to ${signed(100*ci[1],1)}, resampling the five routes).`);
  const only=[[0,p.position_lost_only_in_older],[1,p.position_lost_only_in_newer]].filter(x=>x[1].length).map(([i,k])=>`only ${version(i)} lost its position in ${where(k)}`);
  fill('summary',h('div',{},h('p',{},said.join(' ')),only.length?h('p',{},`Position reporting changed too: ${only.join(', and ')}. That rests on one representative flight per route.`):null),
    h('table',{class:'sides'},h('thead',{},h('tr',{},h('td',{}),[0,1].map(i=>h('th',{scope:'col'},key(i),version(i))))),h('tbody',{},
      line('Flights that breached a limit',t=>`${t.breaches} of ${t.flights}`),line('Routes where most flights breached',t=>`${t.majority_failures} of ${t.routes}`),
      line('Routes where the three flights disagreed',t=>`${t.split_votes} of ${t.routes}`),
      line('Representative flights that lost position during the fault',t=>`${t.position_lost_in_window} of ${t.routes}`))));
}

// --- the matrix
const FILTERS=[['all','All routes',()=>true],['changed','Majority changed',r=>r.change!=='same'],['split','Flights disagree',r=>!r.repeats_agree],
  ['lost','Position lost',r=>during(r.older)||during(r.newer)],['breach','Any breach',r=>r.older.breaches+r.newer.breaches>0]];
function drawFilters(){
  fill('filters',FILTERS.map(([id,name,test])=>h('button',{type:'button',class:'chip','aria-pressed':String(state.filter===id),on:{click:()=>{
    state.filter=id;const hit=pair().rows.filter(test);if(hit.length&&!hit.includes(row()))select(hit[0].key);drawFilters();drawMatrix();}}},`${name} ${pair().rows.filter(test).length}`)));
}
function tag(side){const p=place(side);return p.timing==='in_window'?`lost ${Math.round(p.first_loss_after_s)} s`:p.timing==='after_window'?'lost late':'';}
const WORDS={new:'New failure',resolved:'Resolved',inconclusive:'Inconclusive'};
function drawMatrix(focus){
  fill('routes-legend',legendVersions(),h('span',{},swatch('',s('circle',{cx:9,cy:5.5,r:4.5,fill:'currentColor'})),'flight breached'),
    h('span',{},swatch('',s('circle',{cx:9,cy:5.5,r:3.5,fill:'none',stroke:'currentColor','stroke-width':2})),'no breach scored'),h('span',{},'lost 5 s: position lost 5 s into the fault'));
  const test=FILTERS.find(f=>f[0]===state.filter)[2];
  const cell=(c,r)=>{
    const x=pair().rows.find(y=>y.key===c+'#'+r),picked=x.key===state.key;
    return h('td',{},h('button',{type:'button',class:'cell'+(x.change!=='same'?' unsure':'')+(test(x)?'':' dim'),'data-key':x.key,'aria-pressed':String(picked),tabindex:picked?0:-1,
      'aria-label':`${NAME[c]}, route ${r}. ${x.summary}`,on:{click:()=>select(x.key,true)}},
      SIDES.map((k,i)=>h('span',{},dots(x[k],i),h('span',{class:'tag'},tag(x[k])))),x.change!=='same'?h('span',{class:'word'},WORDS[x.change]):null));
  };
  fill('matrix',h('colgroup',{},h('col',{class:'name'}),E.routes.map(()=>h('col'))),h('thead',{},h('tr',{},h('td',{}),E.routes.map(r=>h('th',{scope:'col'},'Route '+r)))),
    h('tbody',{},E.scenarios.map(c=>h('tr',{},h('th',{scope:'row'},NAME[c.id]),E.routes.map(r=>cell(c.id,r))))));
  if(focus)$('matrix').querySelector('[aria-pressed=true]').focus();
}
$('matrix').addEventListener('keydown',e=>{
  const step={ArrowLeft:[0,-1],ArrowRight:[0,1],ArrowUp:[-1,0],ArrowDown:[1,0]}[e.key];
  if(!step)return;
  e.preventDefault();
  const r=row(),c=E.scenarios.findIndex(x=>x.id===r.scenario)+step[0],k=E.routes.indexOf(r.route)+step[1];
  if(E.scenarios[c]&&E.routes[k])select(E.scenarios[c].id+'#'+E.routes[k],true);
});

// --- when each release was reporting a position
function drawPosition(){
  const r=row(),rows=E.routes.map(x=>pair().rows.find(y=>y.key===r.scenario+'#'+x)),box=$('position'),w=Math.max(300,box.clientWidth);
  const left=54,right=96,pitch=15,high=38,x=t=>left+(w-left-right)*t/WINDOW,H=high*rows.length+24;
  fill('position-note',`${NAME[r.scenario]}: when the representative flight on each route was reporting a position, over the ${WINDOW} s fault. Error across can only be scored while it was.`);
  fill('position-legend',legendVersions(),h('span',{},swatch('',s('rect',{y:2,width:18,height:7,rx:2,fill:'currentColor'})),'reported'),
    h('span',{},swatch('',s('rect',{y:2,width:5,height:7,fill:'currentColor'}),s('rect',{x:13,y:2,width:5,height:7,fill:'currentColor'})),'gap: not reported'),
    h('span',{},swatch('',[2,7,12].map(a=>s('line',{x1:a,x2:a+5,y1:9,y2:2,stroke:'currentColor','stroke-width':2}))),'not archived'));
  const g=s('svg',{width:w,height:H,role:'img','aria-label':rows.map(y=>`Route ${y.route}: ${SIDES.map((k,i)=>version(i)+' '+lossText(y[k])).join('; ')}`).join('. ')},
    s('defs',{},hatch('hatch0',0),hatch('hatch1',1)));
  rows.forEach((y,j)=>{
    const top=j*high;
    if(y.key===state.key)g.append(s('rect',{class:'rowpick',x:0,y:top,width:w,height:high-2,rx:6}));
  });
  for(const t of [0,30,60,90,120,150])g.append(s('line',{class:'grid',x1:x(t),x2:x(t),y1:0,y2:H-22}),s('text',{x:x(t),y:H-6,'text-anchor':'middle'},t+(t===150?' s':'')));
  rows.forEach((y,j)=>{
    const top=j*high;
    g.append(s('text',{class:y.key===state.key?'ink':'',x:6,y:top+23},'Route '+y.route));
    SIDES.forEach((k,i)=>{
      const p=place(y[k]),b=s('g',{class:k}),yy=top+6+i*pitch;
      for(const u of p.window){
        const a=x(u.from_s),z=x(u.to_s);
        if(u.state==='missing')continue;
        b.append(s('rect',{class:u.state==='reported'?'fill':'',fill:u.state==='reported'?null:`url(#hatch${i})`,x:a,y:yy,width:Math.max(1,z-a),height:8}));
      }
      if(p.timing==='in_window')b.append(s('line',{class:'mark',x1:x(p.first_loss_after_s),x2:x(p.first_loss_after_s),y1:yy-2,y2:yy+10}));
      g.append(b,s('text',{x:w-right+8,y:yy+9},p.timing==='in_window'?'lost at '+secs(p.first_loss_after_s):p.timing==='after_window'?'lost later, '+Math.round(p.first_loss_after_s)+' s':p.recording_ended_after_s!==null?'ended at '+Math.round(p.recording_ended_after_s)+' s':''));
    });
    g.append(s('rect',{class:'rowhit',x:0,y:top,width:w,height:high,on:null}));
    g.lastChild.addEventListener('click',()=>select(y.key));
  });
  fill(box,g);
}
function lossText(side){const p=place(side);return p.timing==='none'?'no loss recorded':p.timing==='in_window'?'lost at '+secs(p.first_loss_after_s):'lost at '+secs(p.first_loss_after_s)+', after the fault window';}

// --- the selected route
function againText(side){
  const p=place(side);
  if(p.timing==='none')return '\u2013';
  if(p.reported_again_by_s!==null)return 'by '+secs(p.reported_again_by_s);
  if(p.source==='track')return 'not before the track ends';
  return p.position_scored_after_window?'yes, but when was not archived':'no sign of it in the archive';
}
function drawDetail(){
  const r=row(),two=SIDES.map(k=>r[k]),rep=two.map(x=>x.representative),box=$('detail');
  const line=(name,f)=>h('tr',{},h('th',{scope:'row'},name),two.map((x,i)=>h('td',{},f(x,rep[i],i))));
  const ended=rep.some(x=>x.position.recording_ended_after_s!==null);
  fill(box,h('h2',{},`${NAME[r.scenario]}, route ${r.route}`),h('p',{class:'verdict'},r.summary),
    h('table',{class:'sides'},h('thead',{},h('tr',{},h('td',{}),[0,1].map(i=>h('th',{scope:'col'},key(i),version(i))))),h('tbody',{},
      line('Flights that breached',x=>`${x.breaches} of ${x.flights}`),
      line('First position loss',x=>place(x).timing==='none'?'none':place(x).timing==='in_window'?secs(place(x).first_loss_after_s):secs(place(x).first_loss_after_s)+', after the window'),
      rep.some(x=>x.position.timing!=='none')?line('Position reported again',againText):null,
      line('Breach began',(x,y)=>y.breach_after_s===null?'\u2013':secs(y.breach_after_s)),
      line('Highest scored error across',(x,y)=>metres(y.peak_across_m)),line('Highest error up or down',(x,y)=>metres(y.peak_vertical_m)),
      line('First sign of doubt',(x,y)=>y.doubt_after_s===null?'none':secs(y.doubt_after_s)),
      rep.some(x=>x.claimed_within_limit_during_breach!==null)?line('Claimed to be within the limit while breaching',(x,y)=>y.claimed_within_limit_during_breach===null?'\u2013':y.claimed_within_limit_during_breach?'yes':'no'):null,
      ended?line('Recording',(x,y)=>y.position.recording_ended_after_s===null?'full length':`ended ${Math.round(y.position.recording_ended_after_s)} s into the fault`):null)),
    h('p',{class:'note'},'Everything below the first line describes one representative flight. Times count from the start of the fault. Whether the other two flights lost their position was not archived.'),
    h('h3',{},'Highest error across in each flight'),h('div',{id:'peaks'}),peakNote(r));
  fill('h-track',`Track: ${NAME[r.scenario]}, route ${r.route}`);
  drawPeaks(r);drawFlight(r);
}
function peakNote(r){
  const notes=[],reps=SIDES.map(k=>r[k].representative);
  if(reps.some(x=>x.peaks_beyond_limit.includes('vertical')&&!x.peaks_beyond_limit.includes('across')))notes.push(`This breach was in height (limit ${LIMIT.vertical} m). Height error was archived for one flight only, so it is not plotted here.`);
  if(SIDES.some(k=>r[k].peak_across_m_of_each.filter(x=>x>LIMIT.across).length>r[k].breaches))notes.push(`A peak above ${LIMIT.across} m is a breach only if it lasts a full second. At least one here did not.`);
  if(r.peak_change_withheld)notes.push('The two peaks are not subtracted: '+r.peak_change_withheld+'.');
  return notes.length?h('p',{class:'note'},notes.join(' ')):null;
}
function drawPeaks(r){
  const box=$('peaks'),w=Math.max(260,box.clientWidth),left=52,right=14,all=SIDES.flatMap(k=>r[k].peak_across_m_of_each),max=Math.max(LIMIT.across*1.25,...all)*1.04,x=v=>left+(w-left-right)*v/max,H=86;
  const g=s('svg',{width:w,height:H,role:'img','aria-label':SIDES.map((k,i)=>`${version(i)}: ${r[k].peak_across_m_of_each.map(metres).join(', ')}`).join('. ')});
  const some=ticks(max,5);
  some.forEach((v,i)=>g.append(s('line',{class:'grid',x1:x(v),x2:x(v),y1:16,y2:66}),s('text',{x:x(v),y:H-5,'text-anchor':'middle'},v+(i===some.length-1?' m':''))));
  const far=x(LIMIT.across)>w-90;
  g.append(s('line',{class:'limit',x1:x(LIMIT.across),x2:x(LIMIT.across),y1:14,y2:66}),s('text',{x:x(LIMIT.across)+(far?-5:5),y:11,'text-anchor':far?'end':'start'},LIMIT.across+' m limit'));
  SIDES.forEach((k,i)=>{
    const y=30+i*24,mid=r[k].representative.peak_across_m,lane=s('g',{class:k});
    g.append(s('text',{x:0,y:y+4},version(i)));
    let marked=false;
    r[k].peak_across_m_of_each.forEach(v=>{
      const it=!marked&&v===mid;marked=marked||it;
      lane.append(s(it?'rect':'circle',it?{class:'fill halo',x:x(v)-5.5,y:y-5.5,width:11,height:11,transform:`rotate(45 ${x(v)} ${y})`}:{class:'fill halo',cx:x(v),cy:y,r:6},s('title',{},`${version(i)}: ${metres(v)}${it?', representative flight':''}`)));
    });
    g.append(lane);
  });
  fill(box,g,h('div',{class:'legend'},h('span',{},swatch('',s('circle',{cx:9,cy:5.5,r:5,fill:'currentColor'})),'one flight'),h('span',{},swatch('',s('rect',{x:5,y:1.5,width:8,height:8,transform:'rotate(45 9 5.5)',fill:'currentColor'})),'representative flight')));
}

// --- tracks
const seen=new Map();
function unpack(t){
  if(seen.has(t))return seen.get(t);
  const sum=(a,scale)=>{let v=0;return a.map(d=>(v+=d)/scale);},p=t.p.map(a=>sum(a,10)),q=t.q.map(a=>sum(a,10)),radius=sum(t.r,10),gone=new Set(t.missing);
  const out={at:radius.map((_,i)=>t.t0+i-t.on),end:t.off-t.on,p,q,radius,gone,across:radius.map((_,i)=>gone.has(i)?null:Math.hypot(q[0][i]-p[0][i],q[1][i]-p[1][i])),vertical:radius.map((_,i)=>Math.abs(q[2][i]-p[2][i]))};
  seen.set(t,out);return out;
}
function path(n,point){
  let d='',pen=false;
  for(let i=0;i<n;i++){const v=point(i);if(!v){pen=false;continue;}d+=(pen?'L':'M')+v[0].toFixed(1)+' '+v[1].toFixed(1);pen=true;}
  return d;
}
let redraw=()=>{};
function drawFlight(r){
  const box=$('flight'),f=[0,1].map(i=>track(i,r)).map(t=>t?unpack(t):null);
  redraw=()=>{};
  if(!f[0]&&!f[1]){fill(box,h('p',{class:'empty'},'No track was archived for either release. Tracks were kept only where most flights breached.'));return;}
  const maps=h('div',{class:'maps'}),chart=h('div'),out=h('div',{class:'readout','aria-live':'off'});
  const first=Math.min(...f.filter(Boolean).map(t=>t.at[0])),last=Math.max(...f.filter(Boolean).map(t=>t.at[t.at.length-1]));
  const slider=h('input',{type:'range',min:0,max:Math.round(last-first),step:1,'aria-label':'Time since the fault began',on:{input:()=>{state.at=first+ +slider.value;move();}}});
  const axis=name=>h('label',{},h('input',{type:'radio',name:'axis',value:name,checked:state.axis===name?'':null,on:{change:()=>{state.axis=name;draw();}}}),name==='across'?'Across':'Up or down');
  const claims=h('label',{},h('input',{type:'checkbox',checked:state.claims?'':null,on:{change:e=>{state.claims=e.target.checked;draw();}}}),'Show its claimed 95% radius');
  const left=h('div'),side=h('div');fill(box,h('div',{class:'flight'},left,side));
  fill(left,maps,h('div',{class:'legend'},h('span',{},swatch('',s('line',{class:'truth',x1:0,x2:18,y1:5.5,y2:5.5})),'where it was'),h('span',{},[0,1].filter(i=>f[i]).map(i=>swatch(SIDES[i],s('line',{class:'line',x1:1,x2:17,y1:5.5,y2:5.5}))),'where the autopilot said it was'),f.some(t=>t&&t.gone.size)?h('span',{},'gaps: no position reported'):null,h('span',{},swatch('',s('line',{class:'plan',x1:0,x2:18,y1:5.5,y2:5.5})),'planned route')));
  fill(side,h('div',{class:'bar'},h('b',{},'Error'),axis('across'),axis('vertical'),claims),chart,slider,out);
  let move=()=>{};
  const nearest=(t,at)=>Math.max(0,Math.min(t.at.length-1,Math.round(at-t.at[0])));

  function draw(){
    // Both maps share one scale, so the two releases can be compared by eye.
    const plan=E.missions[pair().vehicle][r.route],N=plan.map(a=>a[0]),Q=plan.map(a=>a[1]);
    for(const t of f)if(t){N.push(...t.p[0],...t.q[0].filter((_,i)=>!t.gone.has(i)));Q.push(...t.p[1],...t.q[1].filter((_,i)=>!t.gone.has(i)));}
    const lo=[Math.min(...N),Math.min(...Q)],hi=[Math.max(...N),Math.max(...Q)];
    const one=(getComputedStyle(maps).gridTemplateColumns.split(' ').length>1?(left.clientWidth-12)/2:left.clientWidth),mw=Math.max(150,one),k=Math.min((mw-16)/(hi[1]-lo[1]),280/(hi[0]-lo[0])),mh=(hi[0]-lo[0])*k+16;
    const ox=(mw-(hi[1]-lo[1])*k)/2,at=(n,e)=>[ox+(e-lo[1])*k,mh-8-(n-lo[0])*k];
    const pins=[];
    fill(maps,f.map((t,i)=>{
      const cap=h('figcaption',{},key(i),version(i));
      if(!t){pins.push(null);return h('figure',{},h('figcaption',{},key(i),version(i)),h('p',{class:'empty'},'No track archived: most flights did not breach on this release.'));}
      const n=t.at.length,g=s('svg',{class:SIDES[i],width:mw,height:mh,role:'img','aria-label':`Plan view of route ${r.route} on ${version(i)}, north up`},
        s('path',{class:'plan',d:path(plan.length+1,j=>at(...plan[j%plan.length]))}),s('path',{class:'truth',d:path(n,j=>at(t.p[0][j],t.p[1][j]))}),
        s('path',{class:'line',d:path(n,j=>t.gone.has(j)?null:at(t.q[0][j],t.q[1][j]))}));
      const step=[50,100,200,500,1000,2000].filter(v=>v<=(hi[1]-lo[1])/3).pop()||20,link=s('line',{class:'cross'}),a=s('circle',{class:'halo',r:5,fill:'var(--ink)'}),b=s('circle',{class:'fill halo',r:5});
      if(!pins.some(Boolean))g.append(s('line',{class:'mark',x1:8,x2:8+step*k,y1:mh-4,y2:mh-4}),s('text',{x:12+step*k,y:mh-1},step>=1000?step/1000+' km':step+' m'));
      g.append(link,a,b);pins.push({link,a,b});
      return h('figure',{},cap,g);
    }));

    // Error against time.
    const w=Math.max(280,side.clientWidth),H=236,edge=44,right=10,top=18,bottom=26,name=state.axis,limit=LIMIT[name];
    const max=Math.max(limit*1.3,...f.flatMap(t=>t?t[name].filter(v=>v!==null):[]))*1.05,x=v=>edge+(w-edge-right)*(v-first)/(last-first),y=v=>H-bottom-(H-top-bottom)*v/max;
    const g=s('svg',{width:w,height:H,role:'img','aria-label':`Error ${name==='across'?'across':'up or down'} against time for both releases`},s('defs',{},s('clipPath',{id:'plot'},s('rect',{x:edge,y:top,width:w-edge-right,height:H-top-bottom}))),
      s('rect',{class:'window',x:x(0),y:top,width:x(Math.max(...f.filter(Boolean).map(t=>t.end)))-x(0),height:H-top-bottom}));
    const some=ticks(max,4);
    some.forEach((v,i)=>g.append(s('line',{class:'grid',x1:edge,x2:w-right,y1:y(v),y2:y(v)}),s('text',{x:edge-6,y:y(v)+4,'text-anchor':'end'},v+(i===some.length-1?' m':''))));
    for(let t=Math.ceil(first/50)*50;t<=last;t+=50)g.append(s('text',{x:x(t),y:H-8,'text-anchor':'middle'},(t<0?'\u2212':'')+Math.abs(t)+(t+50>last?' s':'')));
    g.append(s('text',{x:x(0)+4,y:12},'Fault'),s('line',{class:'limit',x1:edge,x2:w-right,y1:y(limit),y2:y(limit)}),s('text',{x:edge+4,y:y(limit)-5},limit+' m limit'));
    const plot=s('g',{'clip-path':'url(#plot)'});
    f.forEach((t,i)=>{if(!t)return;const n=t.at.length,l=s('g',{class:SIDES[i]});
      if(state.claims&&name==='across')l.append(s('path',{class:'claim',d:path(n,j=>[x(t.at[j]),y(Math.min(t.radius[j],2*max))])}));
      l.append(s('path',{class:'line',d:path(n,j=>t[name][j]===null?null:[x(t.at[j]),y(t[name][j])])}));plot.append(l);});
    const cross=s('line',{class:'cross',y1:top,y2:H-bottom}),pads=f.map((t,i)=>s('g',{class:SIDES[i]},s('circle',{class:'fill halo',r:5,visibility:'hidden'})));
    g.append(plot,cross,...pads);
    const pick=e=>{const v=first+(last-first)*(e.clientX-g.getBoundingClientRect().left-edge)/(w-edge-right);state.at=Math.max(first,Math.min(last,Math.round(v-first)+first));slider.value=Math.round(state.at-first);move();};
    g.addEventListener('pointermove',pick);g.addEventListener('pointerdown',pick);
    fill(chart,g,h('div',{class:'legend'},legendVersions(),name==='across'&&f.some(t=>t&&t.gone.size)?h('span',{},'gaps: no position reported, so no error to score'):null,state.claims&&name==='across'?h('span',{},'faint: claimed 95% radius'):null));
    move=()=>{
      cross.setAttribute('x1',x(state.at));cross.setAttribute('x2',x(state.at));
      const said=f.map((t,i)=>{
        const pad=pads[i].firstChild,pin=pins[i];
        const late=t&&state.at>t.at[t.at.length-1]+0.6;
        if(!t||late){pad.setAttribute('visibility','hidden');if(pin)for(const z of [pin.a,pin.b,pin.link])z.setAttribute('visibility','hidden');return h('div',{},key(i),`${version(i)}: ${t?'recording had ended':'no track archived'}`);}
        const j=nearest(t,state.at),v=t[name][j],gone=t.gone.has(j),A=at(t.p[0][j],t.p[1][j]),B=at(t.q[0][j],t.q[1][j]);
        pad.setAttribute('visibility',v===null?'hidden':'visible');pad.setAttribute('cx',x(t.at[j]));if(v!==null)pad.setAttribute('cy',y(v));
        pin.a.setAttribute('visibility','visible');pin.a.setAttribute('cx',A[0]);pin.a.setAttribute('cy',A[1]);
        for(const z of [pin.b,pin.link])z.setAttribute('visibility',gone?'hidden':'visible');
        pin.b.setAttribute('cx',B[0]);pin.b.setAttribute('cy',B[1]);
        for(const [a,b] of [['x1',A[0]],['y1',A[1]],['x2',B[0]],['y2',B[1]]])pin.link.setAttribute(a,b);
        return h('div',{},key(i),gone?`${version(i)}: no position reported, ${metres(t.vertical[j])} off in height`:`${version(i)}: ${metres(t.across[j])} off across, ${metres(t.vertical[j])} in height, claimed 95% radius ${metres(t.radius[j])}`);
      });
      const n=state.at;fill(out,h('div',{},n<0?`${secs(-n)} before the fault`:`${secs(n)} into the fault`+(n>WINDOW?' (window over)':'')),said);
    };
    slider.value=Math.round(state.at-first);move();
  }
  // Start where the breach is most telling: a second into the first one.
  const starts=SIDES.map(k=>r[k].representative.breach_after_s).filter(v=>v!==null);
  state.at=first+Math.round((starts.length?Math.min(...starts)+1:30)-first);
  redraw=draw;draw();
}

// --- uncertainty
function drawUncertain(){
  const p=pair(),box=$('uncertain'),w=Math.max(300,box.clientWidth),small=w<620,left=small?0:210,right=78,head=small?18:0,high=small?52:36,H=high*p.scenarios.length+26,x=v=>left+8+(w-left-right-8)*v;
  const zero=p.scenarios.flatMap(c=>SIDES.map(k=>c[k])).find(t=>t.majority_failures===0);
  fill('uncertain-note',`Share of routes where most flights breached, with 95% Wilson intervals. There are only ${E.routes.length} routes per scenario`+(zero?`, so even 0 of ${E.routes.length} allows a true share of up to ${percent(zero.majority_ci95[1])}. No breach also includes flights that had lost their position.`:'.'));
  fill('uncertain-legend',legendVersions(),h('span',{},'dot: share seen'),h('span',{},'line: 95% interval'));
  const g=s('svg',{width:w,height:H,role:'img','aria-label':p.scenarios.map(c=>`${c.name}: ${SIDES.map((k,i)=>`${version(i)} ${c[k].majority_failures} of ${c[k].routes}, interval ${c[k].majority_ci95.map(percent).join(' to ')}`).join('; ')}`).join('. ')});
  for(const v of [0,.25,.5,.75,1])g.append(s('line',{class:'grid',x1:x(v),x2:x(v),y1:0,y2:H-24}),s('text',{x:x(v),y:H-7,'text-anchor':v===0&&small?'start':'middle'},percent(v)));
  p.scenarios.forEach((c,j)=>{
    const top=j*high;
    g.append(s('text',{class:'ink',x:0,y:top+(small?14:high/2+4)},c.name),s('text',{x:w,y:top+head+high/2+4-(small?9:0),'text-anchor':'end'},`${c.older.majority_failures} \u2192 ${c.newer.majority_failures} of ${c.older.routes}`));
    SIDES.forEach((k,i)=>{const t=c[k],y=top+head+12+i*12;
      g.append(s('g',{class:k},s('line',{class:'line',x1:x(t.majority_ci95[0]),x2:x(t.majority_ci95[1]),y1:y,y2:y}),s('circle',{class:'fill halo',cx:x(t.majority_share),cy:y,r:5.5}),s('title',{},`${version(i)}: ${t.majority_failures} of ${t.routes} routes, 95% interval ${t.majority_ci95.map(percent).join(' to ')}`)));});
  });
  fill(box,g);
}

// --- the rest
function drawTables(){
  const p=pair();
  fill('versions',h('thead',{},h('tr',{},['Release','Simulator target','Recording time','Archive packed','Binary SHA-256'].map(x=>h('th',{scope:'col'},x)))),
    h('tbody',{},Object.entries(E.builds).map(([id,b])=>h('tr',{class:id===p.older||id===p.newer?'on':null},h('th',{scope:'row'},b.label),h('td',{},b.target),h('td',{},b.recording_minutes+' min'),h('td',{},b.packed),h('td',{class:'hash'},b.binary_sha256)))));
  const peak=x=>x.peak_across_m_of_each.map(v=>fixed(v,1)).join(', ');
  fill('rows',h('thead',{},h('tr',{},['Scenario','Route','Majority',...[0,1].flatMap(i=>[`${version(i)} breaches`,`${version(i)} peaks across (m)`,`${version(i)} position loss`])].map(x=>h('th',{scope:'col'},x)))),
    h('tbody',{},p.rows.map(r=>h('tr',{},h('th',{scope:'row'},NAME[r.scenario]),h('td',{},r.route),h('td',{},r.change==='same'?r.repeats_agree?'unchanged':'unchanged, flights disagree':WORDS[r.change].toLowerCase()),
      SIDES.flatMap(k=>[h('td',{},`${r[k].breaches} of ${r[k].flights}`),h('td',{},peak(r[k])),h('td',{},lossText(r[k]))])))));
}
function drawFixed(){
  const packed=E.dates.packed.join(', '),every=E.pairs.flatMap(p=>p.rows.flatMap(r=>SIDES.map(k=>[p,r[k]])));
  fill('dates-note','The recordings carry version numbers and binary hashes, but no flight dates and no release dates.'+(E.dates.history.length?' The dates below come from the source repository\u2019s history. They place the flights after the GPS-loss correction, on 28 December 2026.':''));
  fill('dates',E.dates.history.map(d=>h('li',{},h('time',{},d.when),h('span',{},`${d.what} (${d.commit})`))),h('li',{},h('time',{},packed),h('span',{},'Archive files packed (local time, no zone recorded)')));
  const ended=every.filter(([,x])=>place(x).recording_ended_after_s!==null),names=[...new Set(ended.map(([p])=>p.name))].join(' and ');
  const blind=every.filter(([,x])=>x.outcome==='position_unavailable').length;
  fill('limits',[`Whether a flight that scored no breach stayed on course. On ${blind} of ${E.checks.rows} rows no flight breached, but the representative flight had lost its position.`,
    'Whether the other two flights on each route lost their position. Only one of three was archived.',
    'How long a position was missing where no track was kept, and any later loss there. Only the first loss was timed. Gaps in the tracks are inferred from a position that stops changing.',
    ended.length?`Why ${ended.length} ${names} flights stopped before the fault did. The recorder has a field for coming down early, but it is always empty.`:null,
    'How these releases behave on other routes, in the air, or against each other\u2019s autopilot. The simulators differ in sensors and dynamics.',
    'Who ran the flights. The hash shows the archive is the published one, not that its contents are genuine.'].filter(Boolean).map(x=>h('li',{},x)));
  const c=E.checks,n=x=>x.toLocaleString('en-US');
  fill('checks',[`Archive SHA-256 ${E.archive.sha256}${E.archive.pinned?', the pinned value':', not the pinned value'}.`,`${n(E.totals.flights)} flights counted in ${n(c.rows)} rows. Each vote count agrees with its majority.`,
    `${n(c.mission_hashes_recomputed)} route hashes worked out again from the public seeds, so both releases were given the same route and scenario.`,
    `${n(c.archived_comparison_values_recomputed)} values in the four archived comparisons worked out again from the rows, intervals included.`,
    `${n(c.track_samples)} samples in ${n(c.tracks)} tracks checked against the peaks and breach times in the rows.`].map(x=>h('li',{},x)));
}

// --- moving about
function remember(){try{history.replaceState(null,'','#'+encodeURIComponent(pair().id+'/'+state.key));}catch(e){/* some browsers refuse this for local files */}}
function select(k,focus){state.key=k;drawMatrix(focus);drawDetail();drawPosition();remember();}
function choose(i,k){
  state.pair=i;state.filter='all';
  const p=pair(),worth=p.rows.find(r=>r.change!=='same')||p.rows.find(r=>during(r.older)||during(r.newer))||p.rows.find(r=>r.newer.breaches)||p.rows[0];
  state.key=p.rows.some(r=>r.key===k)?k:worth.key;
  drawPairs();drawSummary();drawFilters();drawUncertain();drawTables();select(state.key);
}
drawFixed();
let start='';
try{start=decodeURIComponent(location.hash.slice(1));}catch(e){/* not one of ours */}
const cut=start.indexOf('/'),known=E.pairs.findIndex(p=>p.id===start.slice(0,cut)),busy=E.pairs.reduce((a,p,i)=>p.new.length+p.resolved.length+p.inconclusive.length>E.pairs[a].new.length+E.pairs[a].resolved.length+E.pairs[a].inconclusive.length?i:a,0);
choose(known<0?busy:known,start.slice(cut+1));
let wide=innerWidth;
addEventListener('resize',()=>{if(innerWidth===wide)return;wide=innerWidth;drawPosition();drawPeaks(row());redraw();drawUncertain();});
"""

if __name__ == "__main__":
    sys.exit(main())
