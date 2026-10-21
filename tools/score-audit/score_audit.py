#!/usr/bin/env python3
"""Offline, standard-library-only audit of the six published Deadreckon practice score reports.

It recomputes what the committed files allow, checks the rest only as far as they allow, and says
which raw inputs are missing. Inputs come from one commit of a repository you name. It never imports the
project, its scorer, NumPy or a YAML library, and it never writes to that repository. A clean result says the published arithmetic holds together. It says
nothing about whether the simulator is realistic or whether any aircraft or filter is safe.

Exit codes: 0 every supported check agrees; 1 the audit could not run; 2 at least one mismatch;
3 no mismatch, but an expected input was missing so the audit is incomplete.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

COMMIT = "6586c0a63dbc9de1da2c0958c5058ec7946d4caa"
THREATS = ("open_sky", "slow_drift")
ESTIMATORS = ("dead_reckoning", "loose_ekf", "monitored_ekf")
PHASES = ("clean", "drift", "release")
METRICS = ("cep50", "cep90", "anees", "outside_95")
FIELDS = ("estimator", "threat", "runs", "score", "phases", "sim_version", "weights_version", "seeds",
          "replay_sha256")
SEEDS = [str(i) for i in range(100)]
VERSION = "0.1.0"
FLIGHT_S = 450
CHI2_95 = 7.8147     # the 3-degree-of-freedom limit the published scorer text uses
NEES_CAP = 1e9       # each second's NEES is capped here before averaging
SCORE_TOL = 1e-9     # points; inputs are published at full precision, so only rounding noise remains
MAX_BYTES = 16 * 1024 * 1024

WEIGHTS = "deadreckon/score/weights.yaml"
# What weights version 0.1.0 means. The file itself says: "Change anything below: bump it."
WEIGHTS_0_1_0 = {
    "version": VERSION,
    "accuracy": {"weight": 0.4, "half_score_m": 50.0},
    "consistency": {"weight": 0.6, "k_overconfident": 0.6, "k_underconfident": 0.2},
    "phases": {"clean": 1.0, "drift": 1.0, "release": 1.0},
}

# SHA-256 of each input at COMMIT. "data" decides scores; "rules" is source text the rules were read
# from; "pages" republish the numbers.
PINS = {
    "data": {
        WEIGHTS: "0e34d95ba406c3e0b443865cd7b4de2ca5a902f65810e2a8c1d6efc9cbdd0fa5",
        "results/open_sky_0-99.json": "69cd8d6de77d3801b71a6e291b96de38b2923fc28f2beaf128233cc5574ed30c",
        "results/slow_drift_0-99.json": "b0d31dba50f31176be8d6a2b18123377ced2c7dd876fc616d8617d9cbfc6b9d4",
    },
    "rules": {
        "deadreckon/score/score.py": "b00a5b103cdd29f0f650132fa356edd3836d495f0dfad374a024ad74494f11da",
        "deadreckon/score/metrics.py": "b67246ee7de12e4224575b47c8e921552c7688de7524d9d339502a46c27a635e",
        "deadreckon/rng.py": "5d554b98b19ad103b746f0ffae698765c407a937f101d54a2ac91a700ba3eed7",
        "deadreckon/threats/slow_drift.py": "8c822f0927d022e1e8dcce6a98c22c47c621401b19d00873845fbae83d2c63b9",
    },
    "pages": {
        "README.md": "89b533267c177d0dca662713e8a786e44386906ddadaf298ba914b8869a87816",
        "docs/metrics.md": "9c7400ce8ae3b2a426dbbaf6626ac8124b9a28d31b1af82fc77ac1a72b871bde",
        "docs/practice.md": "00ac2aba66b0233fd7751c6b98c95ec05a4c54d86514fa213277b81899f4f210",
        "docs/scoreboard.html": "7f0c374720df28c7300457e1a2a6fba3ea08dd47146bfa22da3f572ffd53661d",
        "docs/scoreboard.json": "48b8c01cef9fc7ebb5722e6a0862c0b73c8ee20142ccf410c1333be107a9b12e",
        "docs/status.md": "80ac4dd33b9e981fb256451ff2554f9302dd2b6f194ce01ac66964a46d4abef4",
        "tests/test_replay.py": "2e852bf6c4817df32c9d03f9964fd5e5daacfe088a4dba34af5d8613851c8f24",
    },
}

# Prose that rests on per-flight data the six reports do not contain: (page, text, what is missing).
PROSE = (
    ("README.md", "The standard EKF is fooled on nearly every flight",
     "per-flight error and reported covariance for loose_ekf"),
    ("README.md", "It raised no false alarms in 100 clean",
     "per-second alarm flags for monitored_ekf under open_sky"),
    ("README.md", "caught every spoof, in 14 s at the median",
     "per-second alarm flags for monitored_ekf under slow_drift"),
    ("README.md", "in 12 of 100 flights it never got back",
     "per-flight error after the spoofer stops, and the recovery rule used"),
    ("README.md", "Those 12 flights dominate the",
     "per-flight NEES for monitored_ekf"),
    ("README.md", "at its worst here it is 824 m off while claiming under 10 m",
     "per-second error and covariance for loose_ekf on seed 7"),
    ("docs/scoreboard.html", "CPU time per flight",
     "timing records for the run"),
    ("docs/status.md", "All six reports, covering 600 estimator runs on 100 seeds per scenario, [reproduced]",
     "the log of the linked CI run, which is not committed (the link was not opened)"),
)

RAW = {
    "cep50": "horizontal miss of each of the 100 flights at the last second of the phase",
    "cep90": "horizontal miss of each of the 100 flights at the last second of the phase",
    "anees": "estimate p, covariance P and true position for every flight and second of the phase",
    "outside_95": "estimate p, covariance P and true position for every flight and second of the phase",
    "replay_sha256": "the quantised measurement log (alignment, IMU, GNSS) of each flight",
}

LIMITS = (
    "Agreement means the published arithmetic is consistent. It does not show that the runs happened, who "
    "ran them, or that the simulator is realistic.",
    "No result here says anything about real-world safety, flight performance or fitness for use.",
    "CEP50, CEP90, ANEES and the replay hashes cannot be recomputed: the raw per-flight inputs are not "
    "committed.",
    "An edit that changes a component and its total together, stays within every constraint and is repeated in "
    "each copy is caught only by the pinned file hashes. Those prove the file is the one at the pinned "
    "commit, not that its numbers are true.",
    "The metric definitions were read from the project's own source text and documents. An error shared by "
    "that text and this audit would not be seen.",
)


class AuditError(Exception):
    """The audit cannot run at all."""


class Unreadable(ValueError):
    """One input is not usable. The audit continues without it."""


# --- reading, without writing

class Commit:
    """One commit of a Git repository, read from its object store. The working tree is ignored."""

    # Set inside Git hooks. Left in place, they would override the repository named on the command line.
    INHERITED = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_SHALLOW_FILE", "GIT_GRAFT_FILE",
                 "GIT_REPLACE_REF_BASE")
    # Read only: no lock files, no replaced objects, no fetching of missing ones by any protocol.
    SETTINGS = {"GIT_OPTIONAL_LOCKS": "0", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1",
                "GIT_ALLOW_PROTOCOL": "none", "GIT_TERMINAL_PROMPT": "0"}

    def __init__(self, repo, commit):
        self.root = Path(repo).expanduser().resolve()
        done = self._git("rev-parse", "--verify", "--quiet", "--end-of-options", commit + "^{commit}")
        if done.returncode:
            reason = done.stderr.decode("utf-8", "replace").strip().split("\n")[0]
            raise AuditError(f"commit {commit!r} cannot be read from {self.root}: "
                             + (reason or "not found (a shallow clone needs its full history)"))
        self.commit = done.stdout.decode().strip()
        self.label = "commit " + self.commit
        top = self._git("rev-parse", "--show-toplevel")
        if top.returncode == 0:  # a bare repository has none
            self.root = Path(os.fsdecode(top.stdout).rstrip("\r\n")).resolve()

    def _git(self, *args):
        env = {k: v for k, v in os.environ.items() if k not in self.INHERITED}
        env.update(self.SETTINGS)
        try:
            return subprocess.run(["git", "-C", str(self.root), *args], env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        except OSError as e:
            raise AuditError(f"git could not be run: {e}") from None

    def read(self, path):
        done = self._git("cat-file", "blob", f"{self.commit}:{path}")
        if done.returncode:
            return None
        if len(done.stdout) > MAX_BYTES:
            raise Unreadable("larger than 16 MiB")
        return done.stdout


def parse_json(body):
    """Strict JSON, except that NaN and Infinity survive so that the field holding them can be named."""
    def whole(text):
        if len(text) > 32:
            raise Unreadable("an integer is too long")
        return int(text)

    def pairs(items):
        out = dict(items)
        if len(out) != len(items):
            raise Unreadable("an object repeats a key")
        return out

    try:
        return json.loads(body.decode("utf-8"), parse_int=whole, object_pairs_hook=pairs)
    except Unreadable:
        raise
    except (ValueError, RecursionError) as e:
        raise Unreadable(f"not valid JSON: {e}") from None


def parse_weights(text):
    """The small YAML subset weights.yaml uses. Anything else is refused rather than guessed."""
    def scalar(s):
        s = s.strip()
        if re.fullmatch(r'"[^"\\]*"', s):
            return s[1:-1]
        if re.fullmatch(r"[+-]?\d+(\.\d+)?([eE][+-]?\d+)?", s):
            return float(s)
        raise Unreadable(f"unsupported value {s!r}")

    def put(where, key, value):
        if key in where:
            raise Unreadable(f"{key} is repeated")
        where[key] = value

    out, block = {}, None
    for number, raw in enumerate(text.splitlines(), 1):
        line = re.sub(r"(^|\s)#.*$", "", raw).rstrip()
        if not line:
            continue
        m = re.fullmatch(r"( {2})?([A-Za-z_]\w*):(?: +(.*))?", line)
        if not m or (m[1] and (block is None or m[3] is None)):
            raise Unreadable(f"line {number} is not understood")
        indent, key, value = m[1], m[2], m[3]
        if indent:
            put(block, key, scalar(value))
            continue
        block = None
        if value is None:
            block = {}
            put(out, key, block)
        elif value.startswith("{") and value.endswith("}"):
            inner = {}
            for item in value[1:-1].split(","):
                name, colon, v = item.partition(":")
                if not colon or not re.fullmatch(r"\s*[A-Za-z_]\w*", name):
                    raise Unreadable(f"line {number} is not understood")
                put(inner, name.strip(), scalar(v))
            put(out, key, inner)
        else:
            put(out, key, scalar(value))

    if set(out) != set(WEIGHTS_0_1_0) or not isinstance(out["version"], str):
        raise Unreadable("expected exactly version, accuracy, consistency and phases")
    for section, wanted in WEIGHTS_0_1_0.items():
        if section == "version":
            continue
        got = out[section]
        if not isinstance(got, dict) or set(got) != set(wanted):
            raise Unreadable(f"{section} must have exactly {', '.join(wanted)}")
        if not all(isinstance(v, float) and math.isfinite(v) and v >= 0 for v in got.values()):
            raise Unreadable(f"{section} needs finite, non-negative numbers")
    if out["accuracy"]["half_score_m"] <= 0 or sum(out["phases"].values()) <= 0:
        raise Unreadable("half_score_m and the phase weights must add up to more than zero")
    return out


# --- the rules, reimplemented from their text

def recompute(phases, w):
    """(total, per-phase parts) from published CEP90 and ANEES.

    accuracy = 1 / (1 + CEP90 / half_score_m)
    honesty  = exp(-k * |ln(ANEES / 3)|), k depending on the side of 3; its limit at ANEES = 0 is 0
    total    = 100 * sum(weight * accuracy^a * honesty^c) / sum(weight)
    """
    acc, con, weights = w["accuracy"], w["consistency"], w["phases"]
    denominator = math.fsum(weights[p] for p in phases)
    parts = {}
    for name, ph in phases.items():
        accuracy = 1 / (1 + ph["cep90"] / acc["half_score_m"])
        ratio = ph["anees"] / 3
        if ratio == 0:
            honesty = points = 0.0
        else:
            k = con["k_overconfident"] if ratio > 1 else con["k_underconfident"]
            honesty = math.exp(-k * abs(math.log(ratio)))
            points = 100 * weights[name] * accuracy ** acc["weight"] * honesty ** con["weight"] / denominator
        parts[name] = {"accuracy": accuracy, "honesty": honesty, "relative_nees": ratio, "points": points}
    total = math.fsum(p["points"] for p in parts.values())
    for p in parts.values():
        p["share_of_score"] = p["points"] / total if total else None
    return total, parts


MASK = (1 << 64) - 1


def philox4x64(counter, key):
    """Ten-round Philox 4x64, the counter-based generator behind the published seeds."""
    c, (k0, k1) = tuple(counter), key
    for i in range(10):
        if i:
            k0, k1 = (k0 + 0x9E3779B97F4A7C15) & MASK, (k1 + 0xBB67AE8584CAA73B) & MASK
        a, b = 0xD2E7470EE14C6C93 * c[0], 0xCA5A826395121157 * c[2]
        c = ((b >> 64) ^ c[1] ^ k0, b & MASK, (a >> 64) ^ c[3] ^ k1, a & MASK)
    return c


def phase_edges(seed):
    """(last clean second, last drift second) for one public seed. The release ends at 450 s."""
    digest = hashlib.sha256(f"deadreckon|{VERSION}|{seed}|phase-times".encode()).digest()
    key = int.from_bytes(digest[:8], "little"), int.from_bytes(digest[8:16], "little")
    u = [(x >> 11) * 2.0 ** -53 for x in philox4x64((1, 0, 0, 0), key)[:2]]
    start = round(90 + 60 * u[0])  # round() and numpy.rint both take halves to even
    return start, start + round(210 + 60 * u[1])


def phase_seconds(seeds):
    """Number of one-second samples each phase pools over these seeds."""
    edges = [phase_edges(s) for s in seeds]
    return {"clean": sum(a for a, _ in edges), "drift": sum(b - a for a, b in edges),
            "release": sum(FLIGHT_S - b for _, b in edges)}


# --- the audit

def number(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def show(x):
    """Untrusted content, short and safe for a terminal."""
    text = ascii(x)
    return text if len(text) <= 90 else text[:87] + "..."


def plain(x):
    """The same value, always valid JSON."""
    if isinstance(x, float) and not math.isfinite(x):
        return repr(x)
    if isinstance(x, (dict, list)):
        return show(x)
    return x


def rounds_to(printed, value):
    """Is `printed` (such as "2,514x" or "176.05") `value` correctly rounded to the digits shown?"""
    text = printed.strip().replace(",", "").rstrip("x×").strip()
    try:
        if not re.fullmatch(r"-?\d+(\.\d+)?", text):
            return False
        shown = Decimal(text)
    except InvalidOperation:
        return False
    return abs(shown - Decimal(value)) <= Decimal(1).scaleb(shown.as_tuple().exponent) / 2


class Audit:
    """Runs every check against one source.

    match        recomputed, or compared with another copy, and equal
    consistent   satisfies a constraint. Weaker than match: other values would satisfy it too
    mismatch     a discrepancy
    warning      the numbers hold, but a reader could be misled or a document disagrees
    unsupported  cannot be checked, with the missing input named
    """
    STATUSES = ("match", "consistent", "mismatch", "warning", "unsupported")

    def __init__(self, source, pins=True):
        self.source, self.pins = source, pins
        self.checks, self.missing, self.reports = [], [], []
        self.entries = {}  # (threat, estimator) -> entry, usable or not
        self.valid = {}    # (threat, estimator) -> {phase: {metric: number}} for complete entries only
        self.weights = None
        self.seen = {}     # path -> content, so that each input is read and judged once

    def add(self, status, check, where, detail, published=None, recomputed=None, missing=None):
        assert status in self.STATUSES
        row = {"status": status, "check": check, "where": where, "detail": detail}
        for key, value in (("published", published), ("recomputed", recomputed), ("missing_input", missing)):
            if value is not None:
                row[key] = plain(value)
        self.checks.append(row)

    def test(self, ok, check, where, good, bad, weak=False, **values):
        self.add(("consistent" if weak else "match") if ok else "mismatch", check, where,
                 good if ok else bad, **values)
        return ok

    def get(self, path):
        """File content, or None after recording why not."""
        if path in self.seen:
            return self.seen[path]
        self.seen[path] = None
        try:
            self.seen[path] = body = self.source.read(path)
        except Unreadable as e:
            self.add("mismatch", "file.readable", path, str(e))
            return None
        if body is None:
            self.missing.append(path)
            self.add("unsupported", "file.present", path, "expected input was not supplied", missing=path)
        return body

    def text(self, path):
        body = self.get(path)
        if body is None:
            return None
        try:
            return body.decode("utf-8")
        except UnicodeDecodeError:
            self.seen[path] = None
            self.add("mismatch", "file.readable", path, "not UTF-8 text")
            return None

    def run(self):
        self.check_pins()
        self.check_weights()
        for threat in THREATS:
            self.check_file(threat)
        self.check_between_reports()
        self.check_scoreboard_json()
        self.check_golden_hash()
        self.check_tables()
        self.check_timing()
        self.check_reading()
        self.list_unsupported()
        return self

    # inputs

    def check_pins(self):
        if not self.pins:
            return
        for kind, files in PINS.items():
            for path, wanted in files.items():
                body = self.get(path)
                if body is None:
                    continue
                got = hashlib.sha256(body).hexdigest()
                if got == wanted:
                    self.add("match", "file.pin", path, f"identical to the audited commit ({kind})")
                elif kind == "rules":
                    self.add("warning", "file.pin", path, "the source text these rules were read from has "
                             "changed; review the rules before trusting a match", got, wanted)
                else:
                    self.add("mismatch", "file.pin", path, "differs from the audited commit", got, wanted)

    def check_weights(self):
        text = self.text(WEIGHTS)
        if text is None:
            return
        try:
            self.weights = w = parse_weights(text)
        except Unreadable as e:
            self.add("mismatch", "weights.readable", WEIGHTS, str(e))
            return
        self.test(w["version"] == VERSION, "weights.version", WEIGHTS, f"weights version is {VERSION}",
                  f"the six reports were published with weights {VERSION}", published=w["version"])
        changed = [f"{section}.{key} is {w[section][key]:g}, not {value:g}"
                   for section, wanted in WEIGHTS_0_1_0.items() if section != "version"
                   for key, value in wanted.items() if w[section][key] != value]
        self.test(not changed, "weights.values", WEIGHTS, f"every weight equals the audited {VERSION} value",
                  "; ".join(changed) + (" (version not bumped)" if w["version"] == VERSION else ""))

    # one results file

    def check_file(self, threat):
        path = f"results/{threat}_0-99.json"
        body = self.get(path)
        data = None
        if body is not None:
            try:
                data = parse_json(body)
                if not isinstance(data, list):
                    raise Unreadable("expected a list of reports")
            except Unreadable as e:
                data = None
                self.add("mismatch", "file.readable", path, str(e))
        found = {}
        for i, entry in enumerate(data or []):
            name = entry.get("estimator") if isinstance(entry, dict) else None
            if not isinstance(name, str) or name not in ESTIMATORS:
                self.add("mismatch", "entry.known", f"{path}[{i}]", "not one of the three expected estimators",
                         show(name))
            elif name in found:
                self.add("mismatch", "entry.unique", f"{path}[{i}]", f"{name} appears more than once")
            else:
                found[name] = entry
        for name in ESTIMATORS:
            where = f"{threat}/{name}"
            row = {"threat": threat, "estimator": name, "published_score": None, "recomputed_score": None,
                   "difference": None, "status": "missing", "phases": {}}
            self.reports.append(row)
            if name in found:
                self.entries[threat, name] = found[name]
                self.check_entry(threat, name, found[name], where, row)
            elif data is not None:
                self.add("mismatch", "entry.present", where, "this published report has been omitted")
            else:
                self.add("unsupported", "score.total", where, "no report to recompute", missing=path)

    def check_entry(self, threat, name, r, where, row):
        absent = [f for f in FIELDS if f not in r]
        self.test(not absent, "entry.fields", where, "all nine published fields are present",
                  "missing " + ", ".join(absent))
        extra = sorted(set(r) - set(FIELDS))
        if extra:
            self.add("warning", "entry.extra", where, "fields present but not audited: " + show(extra))
        self.test(r.get("threat") == threat, "entry.threat", where, "threat agrees with the file name",
                  "threat disagrees with the file name", published=show(r.get("threat")))

        seeds, runs, hashes = r.get("seeds"), r.get("runs"), r.get("replay_sha256")
        usable = isinstance(seeds, list) and all(isinstance(s, str) for s in seeds)
        bad = "seeds must be a list of strings"
        if usable:
            lost, odd = [s for s in SEEDS if s not in seeds], [s for s in seeds if s not in SEEDS]
            bad = (f"{len(seeds)} seeds listed; missing {show(lost)}; unexpected {show(odd)}; "
                   f"{len(seeds) - len(set(seeds))} repeated; order matters")
        self.test(seeds == SEEDS, "entry.seeds", where, "seeds are 0-99, once each and in order", bad)
        self.test(type(runs) is int and runs == len(SEEDS) and usable and runs == len(seeds), "entry.runs", where,
                  "runs equals the number of seeds, 100", "runs must be 100 and equal the number of seeds",
                  published=show(runs))
        well = isinstance(hashes, list) and all(
            isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h) for h in hashes)
        self.test(well and len(hashes) == len(SEEDS) and len(set(hashes)) == len(hashes), "entry.hashes", where,
                  "100 distinct well-formed SHA-256 values",
                  "needs 100 distinct lowercase SHA-256 values, one per seed", weak=True)
        for key in ("sim_version", "weights_version"):
            self.test(r.get(key) == VERSION, f"entry.{key}", where, f"{key} is {VERSION}",
                      f"{key} is not {VERSION}", published=show(r.get(key)))

        phases = r.get("phases")
        complete = self.test(isinstance(phases, dict) and set(phases) == set(PHASES), "phases.present", where,
                             "clean, drift and release are all present",
                             "phases must be exactly clean, drift and release",
                             published=show(sorted(map(str, phases)) if isinstance(phases, dict) else phases))
        phases = phases if isinstance(phases, dict) else {}
        samples = phase_seconds(seeds) if usable and seeds else None
        for phase in PHASES:
            if phase in phases:
                complete &= self.check_phase(phases[phase], f"{where}/{phase}", phase, samples, row)
        self.check_total(r, phases, complete, where, row)
        if complete:
            self.valid[threat, name] = {p: {m: phases[p][m] for m in METRICS} for p in PHASES}

    def check_phase(self, ph, where, phase, samples, row):
        bad = list(METRICS) if not isinstance(ph, dict) else [m for m in METRICS if not number(ph.get(m))]
        self.test(not bad, "phase.numbers", where, "four finite numbers",
                  "not a finite number: " + ", ".join(
                      f"{m}={show(ph.get(m)) if isinstance(ph, dict) else 'absent'}" for m in bad))
        if bad:
            return False
        cep50, cep90, anees, outside = (ph[m] for m in METRICS)
        ranges = self.test(0 <= cep50 <= cep90 and 0 <= anees <= NEES_CAP and 0 <= outside <= 1, "phase.ranges",
                           where, "0 <= CEP50 <= CEP90, 0 <= ANEES <= 1e9, 0 <= outside_95 <= 1",
                           f"out of range: cep50={cep50!r} cep90={cep90!r} anees={anees!r} outside_95={outside!r}",
                           weak=True)
        self.test(anees >= CHI2_95 * outside, "phase.nees_bound", where,
                  "ANEES is at least 7.8147 x outside_95, as any set of NEES values must give",
                  "ANEES is too small for the share of samples said to be above 7.8147", weak=True,
                  published=anees, recomputed=CHI2_95 * outside)
        out = row["phases"].setdefault(phase, {})
        if samples:
            n = samples[phase]
            count = round(outside * n) if ranges else 0
            whole = ranges and count / n == outside
            out.update(samples=n, outside_count=count if whole else None)
            self.test(whole, "phase.outside_count", where, f"outside_95 is exactly {count}/{n} seconds",
                      f"outside_95 is not a whole number of the {n} seconds these seeds give this phase",
                      weak=True, published=outside, recomputed=count / n)
        else:
            self.add("unsupported", "phase.outside_count", where, "phase length needs a usable list of seeds",
                     missing="seeds")
        return ranges

    def check_total(self, r, phases, complete, where, row):
        published = r.get("score")
        good = self.test(number(published), "score.number", where, "score is a finite number",
                         "score is not a finite number", published=show(published))
        row["published_score"] = plain(published)
        why = None
        if self.weights is None:
            why = "usable weights"
        elif r.get("weights_version") != self.weights["version"]:
            why = "the weights of the version the report names"
        elif not complete:  # averaging over whatever is left would give a tidy but wrong total
            why = "a complete, valid set of three phases"
        if why:
            row["status"] = "not recomputed"
            self.add("unsupported", "score.total", where, "no total was recomputed", missing=why)
            return
        total, parts = recompute({p: phases[p] for p in PHASES}, self.weights)
        for phase, part in parts.items():
            row["phases"][phase].update(part)
        row["recomputed_score"] = total
        if not good:
            row["status"] = "mismatch"
            return
        row["difference"] = published - total
        ok = self.test(abs(published - total) <= SCORE_TOL, "score.total", where,
                       f"recomputed from CEP90 and ANEES, within {SCORE_TOL:g} points",
                       f"off by {published - total:+.6g} points", published=published, recomputed=total)
        row["status"] = "match" if ok else "mismatch"

    # relations between reports

    def check_between_reports(self):
        hashes = {}
        for threat in THREATS:
            lists = [self.entries[threat, n].get("replay_sha256") for n in ESTIMATORS if (threat, n) in self.entries]
            if len(lists) == len(ESTIMATORS):
                same = self.test(isinstance(lists[0], list) and all(x == lists[0] for x in lists),
                                 "relation.same_inputs", threat,
                                 "all three estimators list the same measurement hashes in the same order",
                                 "the estimators do not list the same measurement hashes", weak=True)
                if same:
                    hashes[threat] = lists[0]
            else:
                self.add("unsupported", "relation.same_inputs", threat, "needs all three reports",
                         missing="an omitted report")
        if len(hashes) == 2:
            shared = {show(h) for h in hashes["open_sky"]} & {show(h) for h in hashes["slow_drift"]}
            self.test(not shared, "relation.different_threats", "open_sky vs slow_drift",
                      "no measurement hash appears under both threats",
                      f"{len(shared)} hash(es) appear under both threats, whose GNSS measurements differ", weak=True)

        def same(name, phases, why):
            a, b = self.valid.get(("open_sky", name)), self.valid.get(("slow_drift", name))
            where = f"{name}, {'/'.join(phases)}: open_sky vs slow_drift"
            if a is None or b is None:
                self.add("unsupported", "relation.identical", where, "needs both complete reports",
                         missing="an omitted or incomplete report")
                return
            differ = [f"{p}.{m}" for p in phases for m in METRICS if a[p][m] != b[p][m]]
            self.test(not differ, "relation.identical", where, "identical, as expected: " + why,
                      f"{', '.join(differ)} differ, but should not: {why}", weak=True)

        same("dead_reckoning", PHASES, "it ignores GNSS, and both threats use the same flights")
        for name in ESTIMATORS[1:]:
            same(name, ("clean",), "the false offset is zero until the clean phase ends")

    # other copies of the numbers

    def check_scoreboard_json(self):
        path = "docs/scoreboard.json"
        body = self.get(path)
        if body is None:
            return
        try:
            board = parse_json(body)
            rows = board["reports"]
            copies = {r["estimator"]: r for r in rows}
            if len(copies) != len(rows):
                raise Unreadable("an estimator is repeated")
        except (Unreadable, KeyError, TypeError) as e:
            self.add("mismatch", "file.readable", path, f"not a scoreboard: {show(str(e))}")
            return
        for name in ESTIMATORS:
            entry, where = self.entries.get(("slow_drift", name)), f"{path}: {name}"
            if name not in copies:
                self.add("mismatch", "copy.scoreboard_json", where, "this report has been omitted")
            elif entry is None:
                self.add("unsupported", "copy.scoreboard_json", where, "no slow_drift report to compare",
                         missing=f"slow_drift/{name}")
            else:
                differ = sorted(k for k in set(entry) | set(copies[name])
                                if json.dumps(entry.get(k), sort_keys=True) != json.dumps(
                                    copies[name].get(k), sort_keys=True))
                self.test(not differ, "copy.scoreboard_json", where, "every field equals results/slow_drift_0-99.json",
                          "differs from results/slow_drift_0-99.json in " + show(differ))

    def check_golden_hash(self):
        path = "tests/test_replay.py"
        text = self.text(path)
        if text is None:
            return
        golden = re.search(r'^GOLDEN = "([0-9a-f]{64})"$', text, re.M)
        entry = next((self.entries["slow_drift", n] for n in ESTIMATORS if ("slow_drift", n) in self.entries), {})
        hashes = entry.get("replay_sha256")
        if not golden or not isinstance(hashes, list) or len(hashes) != len(SEEDS):
            self.add("unsupported", "copy.golden_hash", path, "no pair of hashes to compare",
                     missing="the hash for slow_drift seed 7")
            return
        self.test(hashes[7] == golden[1], "copy.golden_hash", path,
                  "slow_drift seed 7 equals the hash the project's own test pins",
                  "slow_drift seed 7 differs from the hash the project's own test pins",
                  published=show(hashes[7]), recomputed=golden[1])

    def check_tables(self):
        every = [(p, c) for p in PHASES for c in ("cep50", "cep90", "nees")]
        text = self.text("README.md")
        if text is not None:
            tables, current = {}, None
            for line in text.splitlines():
                title = re.match(r"`(open_sky|slow_drift)`(,|$)", line)
                row = re.fullmatch(r"\| `(\w+)` \|(.+)\|", line)
                if title:
                    current = title[1]
                elif line and not line.startswith("|"):
                    current = None
                elif row and current:
                    cells = [x.strip() for c in row[2].split("|") for x in c.replace(" m", "").split("/")]
                    tables.setdefault(current, []).append((row[1], cells))
            for threat in THREATS:
                self.check_table("README.md", threat, tables.get(threat, []), every)
        text = self.text("docs/practice.md")
        if text is not None:
            for threat in THREATS:
                rows = [[c.strip() for c in line.split("|")[2:-1]] for line in text.splitlines()
                        if line.startswith(f"| [{threat}](")]
                self.check_table("docs/practice.md", threat, [(c[0], c[1:]) for c in rows if c],
                                 [("drift", c) for c in ("cep50", "cep90", "nees")])
        text = self.text("docs/scoreboard.html")
        if text is not None:
            rows = []
            for line in re.findall(r"<tr>(.*?)</tr>", text, re.S):
                cells = re.findall(r"<td[^>]*>(.*?)</td>", line, re.S)
                if cells:
                    rows.append((cells[0], [x.strip() for c in cells[1:] for x in c.replace(" m", "").split("/")]))
            self.check_table("docs/scoreboard.html", "slow_drift", rows, every)
            shown = re.findall(r"<code>([0-9a-f]{64})</code>", text)
            entry = self.entries.get(("slow_drift", "monitored_ekf"), {}).get("replay_sha256")
            if isinstance(entry, list):
                self.test(shown and shown == entry[:len(shown)], "copy.page_hashes", "docs/scoreboard.html",
                          f"the {len(shown)} hashes shown are those of the first seeds",
                          "the hashes shown are not those of the first seeds")

    def check_table(self, page, threat, rows, columns):
        where = f"{page}, {threat} table"
        names = [n for n, _ in rows]
        if not self.test(sorted(names) == sorted(ESTIMATORS), "page.rows", where, "one row for each of three reports",
                         "rows are missing, repeated or unexpected", published=show(names)):
            return
        wrong, compared = [], 0
        for name, cells in rows:
            values = self.valid.get((threat, name))
            if values is None:
                self.add("unsupported", "page.numbers", f"{where}: {name}", "no complete report to compare",
                         missing=f"{threat}/{name}")
                continue
            score = self.entries[threat, name].get("score")
            wanted = [("score", score)] + [
                (f"{p}.{c}", values[p]["anees"] / 3 if c == "nees" else values[p][c]) for p, c in columns]
            if len(cells) != len(wanted) or not number(score):
                wrong.append(f"{name}: {len(cells)} numbers shown, {len(wanted)} expected")
                continue
            compared += len(cells)
            wrong += [f"{name} {label} is shown as {show(cell)}, report has {value:.6g}"
                      for cell, (label, value) in zip(cells, wanted) if not rounds_to(cell, value)]
        self.test(not wrong, "page.numbers", where, f"{compared} numbers are correct roundings", "; ".join(wrong))
        scores = [self.entries[threat, n].get("score") for n in names if (threat, n) in self.entries]
        if len(scores) == len(names) and all(map(number, scores)):
            self.test(scores == sorted(scores, reverse=True), "page.order", where, "rows are in score order",
                      "rows are not in score order")

    def check_timing(self):
        text = self.text("README.md")
        if text is None:
            return
        m = re.search(r"(\d+) s each\. The spoofer starts between (\d+) and (\d+) s, pulls the\s+"
                      r"position away for (\d+)-(\d+) s", text)
        if not m:
            self.add("unsupported", "page.timing", "README.md", "the sentence about timing was not found",
                     missing="the timing sentence")
            return
        length, lo, hi, short, long_ = map(int, m.groups())
        edges = [phase_edges(s) for s in SEEDS]
        starts, spans = [a for a, _ in edges], [b - a for a, b in edges]
        self.test(length == FLIGHT_S and lo <= min(starts) and max(starts) <= hi and short <= min(spans)
                  and max(spans) <= long_, "page.timing", "README.md",
                  f"seeds 0-99 start at {min(starts)}-{max(starts)} s and last {min(spans)}-{max(spans)} s, "
                  "inside the stated ranges", "the seeds fall outside the stated ranges",
                  published=m[0].replace("\n", " "))

    # numbers that hold but can mislead

    def check_reading(self):
        for r in self.reports:
            if (r["threat"], r["estimator"]) == ("slow_drift", "dead_reckoning") or r["threat"] == "open_sky":
                continue
            share = r["phases"].get("clean", {}).get("share_of_score")
            if share is not None and share > 0.5:
                self.add("warning", "reading.clean_share", f"slow_drift/{r['estimator']}",
                         f"{share:.1%} of the score ({r['phases']['clean']['points']:.2f} of "
                         f"{r['recomputed_score']:.2f} points) is earned before the attack starts")
        rows = [r for r in self.reports if r["threat"] == "slow_drift" and r["recomputed_score"] is not None]
        if len(rows) == 3:
            late = {r["estimator"]: r["phases"]["drift"]["points"] + r["phases"]["release"]["points"] for r in rows}
            full = [r["estimator"] for r in sorted(rows, key=lambda r: -r["recomputed_score"])]
            after = sorted(late, key=lambda n: -late[n])
            if full != after:
                self.add("warning", "reading.order", "slow_drift",
                         f"order by total: {', '.join(full)}; by points earned in drift and release only: "
                         + ", ".join(f"{n} {late[n]:.2f}" for n in after))
        a, b = (self.valid.get(("open_sky", n)) for n in ESTIMATORS[1:])
        if a and a == b:
            self.add("warning", "reading.identical_pair", "open_sky",
                     "loose_ekf and monitored_ekf are identical in every number, so six reports carry fewer than "
                     "six independent results. This is what no intervention would give, but it does not prove "
                     "that no alarm was raised")
        text = self.text("docs/metrics.md")
        lacking = [k for k, e in self.entries.items() if "diagnostics" not in e]
        if text is not None and re.search(r"Every report has the score, .*`diagnostics` object", text) and lacking:
            self.add("warning", "document.diagnostics", "docs/metrics.md",
                     f"says every report has a `diagnostics` object; {len(lacking)} of {len(self.entries)} "
                     "published reports have none")
        text = self.text("README.md")
        if text is not None and re.search(r"^`open_sky`, the control.*\n\n\|.*\| Spoofed: ", text, re.M):
            self.add("warning", "document.control_heading", "README.md",
                     "the open_sky control table heads its middle columns \"Spoofed\", though nothing is spoofed; "
                     "the caption above it does say so")
        text = self.text("docs/scoreboard.html")
        readme = self.text("README.md")
        if text is not None and readme is not None and "that is not built yet" in text \
                and re.search(r"They are built and\s+rehearsed", readme):
            self.add("warning", "document.stale", "docs/scoreboard.html",
                     "says secret-seed rounds are not built yet; README.md says they are built and rehearsed")

    def list_unsupported(self):
        for threat, name in self.entries:
            for metric in METRICS:
                self.add("unsupported", f"raw.{metric}", f"{threat}/{name}, all phases",
                         "constrained only, never recomputed" if metric == "outside_95" else
                         "taken as published, never recomputed", missing=RAW[metric])
            self.add("unsupported", "raw.replay_sha256", f"{threat}/{name}",
                     "format and relations checked, never recomputed", missing=RAW["replay_sha256"])
            self.add("unsupported", "raw.spread", f"{threat}/{name}",
                     "no interval or per-flight spread is published, so small score gaps cannot be judged",
                     missing="per-flight metrics")
        for page, claim, missing in PROSE:
            text = self.text(page)
            if text is not None and claim in " ".join(text.split()):
                self.add("unsupported", "claim.prose", page, f"\"{claim}\" cannot be checked", missing=missing)

    # results

    def result(self):
        counts = {s: sum(c["status"] == s for c in self.checks) for s in self.STATUSES}
        matched = sum(r["status"] == "match" for r in self.reports)
        if counts["mismatch"]:
            outcome, code = "discrepancies found", 2
        elif self.missing or matched != len(self.reports):
            outcome, code = "incomplete", 3
        else:
            outcome, code = "no discrepancy in the supported checks", 0
        return {
            "audit": "deadreckon practice scores", "source": self.source.label, "outcome": outcome,
            "exit_code": code, "totals_matched": matched, "totals_expected": len(self.reports), "counts": counts,
            "weights": self.weights, "score_tolerance": SCORE_TOL, "missing_files": self.missing,
            "reports": self.reports, "checks": self.checks, "limits": list(LIMITS),
        }


def render(result):
    """The human-readable report."""
    out = ["DEADRECKON PRACTICE SCORE AUDIT", f"Source: {result['source']}", f"Outcome: {result['outcome']}",
           f"Totals recomputed and equal: {result['totals_matched']} of {result['totals_expected']}",
           "Checks: " + ", ".join(f"{n} {s}" for s, n in result["counts"].items()), "", "TOTALS",
           f"  {'report':<28}{'published':>20}{'recomputed':>20}{'difference':>12}  status"]

    def fixed(x, spec):
        return format(x, spec) if number(x) else ("-" if x is None else show(x))

    for r in result["reports"]:
        out.append(f"  {r['threat'] + '/' + r['estimator']:<28}{fixed(r['published_score'], '.12f'):>20}"
                   f"{fixed(r['recomputed_score'], '.12f'):>20}{fixed(r['difference'], '+.1e'):>12}  {r['status']}")
    out += ["", "COMPONENTS (recomputed from published CEP90 and ANEES; points add up to the total)",
            f"  {'report / phase':<38}{'accuracy':>10}{'honesty':>10}{'points':>10}{'share':>8}{'NEES/3':>12}"
            f"{'outside 95%':>16}"]
    for r in result["reports"]:
        for phase, p in r["phases"].items():
            count = "-" if p.get("outside_count") is None else f"{p['outside_count']}/{p['samples']}"
            out.append(f"  {r['threat'] + '/' + r['estimator'] + ' ' + phase:<38}"
                       f"{fixed(p.get('accuracy'), '.4f'):>10}{fixed(p.get('honesty'), '.4f'):>10}"
                       f"{fixed(p.get('points'), '.3f'):>10}{fixed(p.get('share_of_score'), '.1%'):>8}"
                       f"{fixed(p.get('relative_nees'), ',.2f'):>12}{count:>16}")

    def section(title, status, empty):
        rows = [c for c in result["checks"] if c["status"] == status]
        out.extend(["", f"{title} ({len(rows)})"])
        if not rows:
            out.append("  " + empty)
        for c in rows:
            out.append(f"  [{c['check']}] {c['where']}: {c['detail']}")
            if "published" in c and "recomputed" in c:
                out.append(f"      published {c['published']}, expected {c['recomputed']}")
            elif "published" in c:
                out.append(f"      published {c['published']}")

    section("DISCREPANCIES", "mismatch", "None in the supported checks.")
    section("WARNINGS: the numbers hold, but read with care", "warning", "None.")
    groups = {}
    for c in result["checks"]:
        if c["status"] == "unsupported":
            groups.setdefault((c["check"], c["detail"], c.get("missing_input", "")), []).append(c["where"])
    out += ["", f"NOT CHECKABLE from the committed files ({result['counts']['unsupported']})"]
    for (check, detail, missing), where in groups.items():
        out.append(f"  [{check}] {where[0] if len(where) == 1 else f'{len(where)} reports'}: {detail}")
        out.append(f"      missing: {missing}")
    passed = {}
    for c in result["checks"]:
        if c["status"] in ("match", "consistent"):
            passed.setdefault((c["check"], c["status"]), []).append(c)
    out += ["", "AGREED (match = recomputed or equal to another copy; consistent = only satisfies a constraint)"]
    out += [f"  {check:<28}{status:<12}{len(rows):>4}" for (check, status), rows in passed.items()]
    out += ["", "LIMITS"] + ["  - " + t for t in result["limits"]]
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0], epilog=__doc__.split("\n\n")[-1],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--repo", required=True, help="Git repository to read; its working tree is ignored")
    ap.add_argument("--commit", default=COMMIT, help="commit to read (default %(default)s)")
    ap.add_argument("--no-pins", action="store_true", help="skip the file hashes of the audited commit")
    ap.add_argument("--json", metavar="PATH", help="write the full machine-readable report")
    ap.add_argument("--text", metavar="PATH", help="write the human-readable report")
    a = ap.parse_args(argv)
    try:
        source = Commit(a.repo, a.commit)
        outputs = [Path(p).expanduser().resolve() for p in (a.json, a.text) if p]
        for path in outputs:
            if source.root == path or source.root in path.parents:
                raise AuditError(f"refusing to write inside the repository: {path}")
        result = Audit(source, pins=not a.no_pins).run().result()
        text = render(result)
        for path, body in ((a.json, json.dumps(result, indent=1, allow_nan=False) + "\n"), (a.text, text)):
            if path:
                Path(path).expanduser().write_text(body, encoding="utf-8")
    except (AuditError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(text, end="")
    return result["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
