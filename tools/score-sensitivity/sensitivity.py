#!/usr/bin/env python3
"""How the six published Deadreckon practice scores change under other weights. Offline.

It first reproduces the official totals from the published CEP90 and ANEES. Then it recomputes them on a fixed
grid of 9,405 weightings including the official one and counts orders, ties and reversals. The grid part is exploratory: it
describes the arithmetic, it does not rank estimators, and it says nothing about real-world safety.

Exit codes: 0 success; 1 invalid input or cannot run; 2 official totals not reproduced, or a usage error.
"""
import argparse
import hashlib
import itertools
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import textwrap
from collections import Counter
from pathlib import Path

COMMIT = "6586c0a63dbc9de1da2c0958c5058ec7946d4caa"
THREATS = ("open_sky", "slow_drift")
ESTIMATORS = ("dead_reckoning", "loose_ekf", "monitored_ekf")
PHASES = ("clean", "drift", "release")
METRICS = ("cep50", "cep90", "anees", "outside_95")
SCORED = ("cep90", "anees")  # the two metrics the formula uses
FIELDS = ("estimator", "threat", "runs", "score", "phases", "sim_version", "weights_version", "seeds",
          "replay_sha256")
SEEDS = [str(i) for i in range(100)]
VERSION = "0.1.0"
TIE = 1e-9        # points; totals this close count as equal
TOLERANCE = 1e-9  # points; how closely a published total must be reproduced

WEIGHTS = "deadreckon/score/weights.yaml"
RESULTS = {threat: f"results/{threat}_0-99.json" for threat in THREATS}
PINS = {
    WEIGHTS: "0e34d95ba406c3e0b443865cd7b4de2ca5a902f65810e2a8c1d6efc9cbdd0fa5",
    RESULTS["open_sky"]: "69cd8d6de77d3801b71a6e291b96de38b2923fc28f2beaf128233cc5574ed30c",
    RESULTS["slow_drift"]: "b0d31dba50f31176be8d6a2b18123377ced2c7dd876fc616d8617d9cbfc6b9d4",
}

OFFICIAL = {"accuracy": 0.4, "consistency": 0.6, "half_score_m": 50.0, "k_overconfident": 0.6,
            "k_underconfident": 0.2, "phases": (1, 1, 1)}
# The same values under the names weights.yaml gives them.
OFFICIAL_FILE = {
    "accuracy": {"weight": OFFICIAL["accuracy"], "half_score_m": OFFICIAL["half_score_m"]},
    "consistency": {"weight": OFFICIAL["consistency"], "k_overconfident": OFFICIAL["k_overconfident"],
                    "k_underconfident": OFFICIAL["k_underconfident"]},
    "phases": dict(zip(PHASES, OFFICIAL["phases"])),
}

# The grid. Accuracy is i/10 and consistency the rest of 1.
TENTHS = range(11)
HALF_SCORE_M = (12.5, 25.0, 50.0, 100.0, 200.0)
K_OVERCONFIDENT = (0.3, 0.6, 1.2)
K_UNDERCONFIDENT = (0.1, 0.2, 0.4)
PROFILES = sorted({tuple(w // math.gcd(*p) for w in p)
                   for p in itertools.product((0, 1, 2), repeat=3) if any(p)})

# Lines through the official setting: (first value, last value, spaced evenly in the logarithm).
LINES = {"accuracy": (0.0, 1.0, False), "half_score_m": (12.5, 200.0, True),
         "k_overconfident": (0.3, 1.2, True), "k_underconfident": (0.1, 0.4, True),
         "clean": (0.0, 2.0, False), "drift": (0.0, 2.0, False), "release": (0.0, 2.0, False)}
LINE_STEPS = 40    # 41 published values per line
SCAN_STEPS = 1000  # steps searched for a change of lead

REASONS = {
    "unsupported": "Different threats are different conditions, so these two totals do not rank anything.",
    "indistinguishable": "Their published CEP90 and ANEES are identical in all three phases, so no weighting "
                         "of this form can separate them.",
    "arithmetic only": "Both were scored on the same flights, so the order is a fact about these numbers. No "
                       "per-flight spread is published, so whether a gap means anything cannot be judged.",
}
UNSUPPORTED = (
    "Comparing a total under one weighting with a total under another. Each weighting has its own scale.",
    "Reading a share of the grid as a probability, or as support for an estimator.",
    "Calling any exploratory order a rank, or the first name in it a winner. Only the official weights are "
    "published as scores.",
    "Judging whether a gap between two totals is meaningful. That needs per-flight results, which are not "
    "published.",
    "Comparing totals across threats. The conditions differ.",
    "Any conclusion about real-world safety or performance. These are simulator practice scores.",
)
LIMITS = (
    "CEP90 and ANEES are taken as published. They cannot be recomputed from the archived files.",
    "The grid is a choice. Its spacing and corners set every count; another grid would give other counts.",
    "Only the weights move. The metric definitions and the value 3 that ANEES is compared with stay fixed.",
    "There are six reports, all from the same 100 public seeds.",
    "Crossovers are searched only along lines that move one parameter from the official setting.",
)


class InvalidInput(Exception):
    """An input is missing or unusable, or the tool cannot run. Exit code 1."""


class NotReproduced(Exception):
    """The inputs are readable but do not give the official totals. Exit code 2."""


# --- the formula

def points(phases, setting):
    """{phase: points it adds to the total}. This is the one definition of the score formula.

    accuracy = 1 / (1 + CEP90 / half_score_m)
    honesty  = exp(-k * |ln(ANEES / 3)|), with k_overconfident above 3 and k_underconfident otherwise
    points   = 100 * weight * accuracy^a * honesty^c / (sum of the phase weights)
    A phase with ANEES 0 adds nothing, but its weight still counts in the sum.
    """
    total, out = sum(setting["phases"]), {}
    for name, weight in zip(PHASES, setting["phases"]):
        accuracy = 1 / (1 + phases[name]["cep90"] / setting["half_score_m"])
        ratio = phases[name]["anees"] / 3
        part = 0.0
        if ratio:
            k = setting["k_overconfident"] if ratio > 1 else setting["k_underconfident"]
            honesty = math.exp(-k * abs(math.log(ratio)))
            part = accuracy ** setting["accuracy"] * honesty ** setting["consistency"]
        out[name] = 100 * weight * part / total
    return out


def score(phases, setting):
    """The total, 0 to 100, for one report's phases under one setting."""
    return math.fsum(points(phases, setting).values())


def settings():
    """Every grid setting, in index order."""
    return [{"accuracy": i / 10, "consistency": (10 - i) / 10, "half_score_m": half, "k_overconfident": over,
             "k_underconfident": under, "phases": profile}
            for i, half, over, under, profile in itertools.product(
                TENTHS, HALF_SCORE_M, K_OVERCONFIDENT, K_UNDERCONFIDENT, PROFILES)]


def keeps_all(setting):
    """True if accuracy, consistency and all three phases still count."""
    return 0 < setting["accuracy"] < 1 and all(w > 0 for w in setting["phases"])


# --- reading, without writing

class Commit:
    """COMMIT in a Git repository, read from its object store. The working tree is ignored."""

    # Set inside Git hooks. Left in place, they would override the repository named on the command line.
    INHERITED = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE", "GIT_SHALLOW_FILE", "GIT_GRAFT_FILE",
                 "GIT_REPLACE_REF_BASE")
    # Read only: no lock files, no replaced objects, no fetching of missing ones by any protocol.
    SETTINGS = {"GIT_OPTIONAL_LOCKS": "0", "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1",
                "GIT_ALLOW_PROTOCOL": "none", "GIT_TERMINAL_PROMPT": "0"}

    def __init__(self, repo):
        self.folder = Path(repo).expanduser().resolve()
        done = self._git("rev-parse", "--verify", "--quiet", COMMIT + "^{commit}")
        if done.returncode:
            reason = done.stderr.decode("utf-8", "replace").strip().split("\n")[0]
            raise InvalidInput(f"commit {COMMIT} cannot be read from {self.folder}: "
                               + (reason or "not found (a shallow clone needs its full history)"))
        self.roots = [self.folder]  # nothing may be written in these: the checkout and the shared Git folder
        for flag in ("--show-toplevel", "--git-common-dir"):
            done = self._git("rev-parse", flag)
            if done.returncode == 0:  # a bare repository has no top level
                root = (self.folder / os.fsdecode(done.stdout).rstrip("\r\n")).resolve()
                self.roots += [root, root.parent] if root.name == ".git" else [root]

    def _git(self, *args):
        env = {k: v for k, v in os.environ.items() if k not in self.INHERITED}
        env.update(self.SETTINGS)
        try:
            return subprocess.run(["git", "-C", str(self.folder), *args], env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
        except OSError as e:
            raise InvalidInput(f"git could not be run: {e}") from None

    def read(self, path):
        done = self._git("cat-file", "blob", f"{COMMIT}:{path}")
        return None if done.returncode else done.stdout


class Folder:
    """The same files at the same relative paths in an ordinary folder."""

    def __init__(self, folder):
        root = Path(folder).expanduser().resolve()
        if not root.is_dir():
            raise InvalidInput(f"not a folder: {root}")
        self.roots = [root]

    def read(self, path):
        try:
            return (self.roots[0] / path).read_bytes()
        except FileNotFoundError:
            return None


# --- checking the inputs. These raise ValueError; load() adds the file name.

def show(x):
    """Untrusted content, short and safe for a terminal."""
    text = ascii(x)
    return text if len(text) <= 60 else text[:57] + "..."


def need(ok, problem):
    if not ok:
        raise ValueError(problem)


def number(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def same_keys(found, wanted, where):
    need(isinstance(found, dict), f"{where} is not an object")
    lost, extra = [k for k in wanted if k not in found], sorted(set(found) - set(wanted))
    need(not lost, f"{where} lacks {', '.join(lost)}")
    need(not extra, f"{where} has unexpected {show(extra)}")


def parse_json(text):
    """Strict JSON, except that NaN and Infinity survive so that the field holding them can be named."""
    def whole(digits):
        need(len(digits) <= 32, "an integer is too long")
        return int(digits)

    def pairs(items):
        out = {}
        for key, value in items:
            need(key not in out, f"key {show(key)} is repeated")
            out[key] = value
        return out

    try:
        return json.loads(text, parse_int=whole, object_pairs_hook=pairs)
    except json.JSONDecodeError as e:
        raise ValueError(f"not valid JSON: {e}") from None
    except RecursionError:
        raise ValueError("not valid JSON: nested too deeply") from None


def parse_reports(text, threat):
    """{estimator: report} from one results file, with every field checked."""
    data, out = parse_json(text), {}
    need(isinstance(data, list), "not a list of reports")
    for i, report in enumerate(data):
        need(isinstance(report, dict), f"report {i} is not an object")
        name = report.get("estimator")
        need(name in ESTIMATORS, f"report {i} has unknown estimator {show(name)}")
        need(name not in out, f"estimator {name} is repeated")
        same_keys(report, FIELDS, name)
        need(report["threat"] == threat, f"{name} has threat {show(report['threat'])}")
        for key in ("sim_version", "weights_version"):
            need(report[key] == VERSION, f"{name} has {key} {show(report[key])}, not {VERSION!r}")
        need(number(report["score"]), f"{name} score is not a finite number: {show(report['score'])}")
        same_keys(report["phases"], PHASES, f"{name} phases")
        for phase in PHASES:
            values = report["phases"][phase]
            same_keys(values, METRICS, f"{name} {phase}")
            for metric in METRICS:
                x = values[metric]
                need(number(x), f"{name} {phase} {metric} is not a finite number: {show(x)}")
                need(x >= 0 or metric not in SCORED, f"{name} {phase} {metric} is negative: {show(x)}")
        need(report["seeds"] == SEEDS, f"{name} seeds are not \"0\" to \"99\" in order")
        need(type(report["runs"]) is int and report["runs"] == len(SEEDS),
             f"{name} runs is {show(report['runs'])}, not {len(SEEDS)}")
        hashes = report["replay_sha256"]
        need(isinstance(hashes, list) and len(hashes) == len(SEEDS)
             and all(isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h) for h in hashes)
             and len(set(hashes)) == len(hashes),
             f"{name} replay_sha256 is not {len(SEEDS)} distinct lowercase SHA-256 values")
        out[name] = report
    lost = [name for name in ESTIMATORS if name not in out]
    need(not lost, f"no report for {', '.join(lost)}")
    first = out[ESTIMATORS[0]]["replay_sha256"]
    for name in ESTIMATORS:
        need(out[name]["replay_sha256"] == first, f"{name} replay_sha256 differs from {ESTIMATORS[0]}: "
             "the three were not run on the same flights")
    return out


def parse_weights(text):
    """The small YAML subset weights.yaml uses. Anything else is refused rather than guessed."""
    def scalar(s):
        s = s.strip()
        if re.fullmatch(r'"[^"\\]*"', s):
            return s[1:-1]
        need(re.fullmatch(r"[+-]?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?", s), f"unsupported value {show(s)}")
        return float(s)

    def put(where, key, value):
        need(key not in where, f"{key} is repeated")
        where[key] = value

    out, block = {}, None
    for i, raw in enumerate(text.splitlines(), 1):
        line = re.sub(r"(^|\s)#.*$", "", raw).rstrip()
        if not line:
            continue
        m = re.fullmatch(r"( {2})?([A-Za-z_][A-Za-z0-9_]*):(?: +(.*))?", line)
        need(m and not (m[1] and (block is None or m[3] is None)), f"line {i} is not understood")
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
                need(colon and re.fullmatch(r"\s*[A-Za-z_][A-Za-z0-9_]*", name),
                     f"line {i} is not understood")
                put(inner, name.strip(), scalar(v))
            put(out, key, inner)
        else:
            put(out, key, scalar(value))

    same_keys(out, ("version", *OFFICIAL_FILE), "the file")
    need(out["version"] == VERSION, f"version is {show(out['version'])}, not {VERSION!r}")
    for section, wanted in OFFICIAL_FILE.items():
        same_keys(out[section], wanted, section)
        for key, value in out[section].items():
            need(number(value) and value >= 0, f"{section}.{key} is not a finite, non-negative number")
    return out


def load(files):
    """(weights, {threat: {estimator: report}}) once every file has passed its checks."""
    for path in PINS:
        if files.get(path) is None:
            raise InvalidInput(f"{path}: missing")
    parsed = {}
    for path in PINS:
        try:
            text = files[path].decode("utf-8")
        except UnicodeDecodeError:
            raise InvalidInput(f"{path}: not UTF-8 text") from None
        try:
            if path == WEIGHTS:
                parsed[path] = parse_weights(text)
            else:
                parsed[path] = parse_reports(text, next(t for t in THREATS if RESULTS[t] == path))
        except ValueError as e:
            raise InvalidInput(f"{path}: {e}") from None
    return parsed[WEIGHTS], {threat: parsed[RESULTS[threat]] for threat in THREATS}


def reproduce(weights, reports):
    """Raise NotReproduced unless the file holds the official weights and they give all six totals."""
    for section, wanted in OFFICIAL_FILE.items():
        for key, value in wanted.items():
            if weights[section][key] != value:
                raise NotReproduced(f"{WEIGHTS}: {section}.{key} is {weights[section][key]!r}, "
                                    f"the official value is {float(value)!r}")
    for threat in THREATS:
        for name in ESTIMATORS:
            report = reports[threat][name]
            published, got = report["score"], score(report["phases"], OFFICIAL)
            if not abs(got - published) <= TOLERANCE:
                raise NotReproduced(f"{threat}/{name}: the published score is {published!r} but its phases "
                                    f"give {got!r}")


# --- comparing totals within one threat

def relation(x, y):
    """1 if x is strictly ahead, -1 if y is, 0 for a tie."""
    return 0 if abs(x - y) <= TIE else 1 if x > y else -1


def order_text(scores):
    """{name: total} as text such as "a = b > c"."""
    names = sorted(scores, key=lambda name: (-scores[name], name))
    groups = [[names[0]]]
    for before, name in zip(names, names[1:]):
        if relation(scores[before], scores[name]):
            groups.append([name])
        else:
            groups[-1].append(name)
    return " > ".join(" = ".join(sorted(group)) for group in groups)


def as_printed(phases):
    """The inputs as the project's README prints them: CEP90 to 0.1 m, ANEES / 3 to 0.01 or, from 10, to 1."""
    out = {}
    for phase in PHASES:
        ratio = phases[phase]["anees"] / 3
        out[phase] = {"cep90": float(format(phases[phase]["cep90"], ".1f")),
                      "anees": 3 * float(format(ratio, ".2f" if ratio < 10 else ".0f"))}
    return out


def dominates(x, y):
    """True if no weights of this form can put y strictly ahead of x.

    In every phase x has a CEP90 no larger and an ANEES that is 3, or no farther from 3 on the same side.
    """
    return all(x[p]["cep90"] <= y[p]["cep90"]
               and (3 <= x[p]["anees"] <= y[p]["anees"] or y[p]["anees"] <= x[p]["anees"] <= 3)
               for p in PHASES)


def identical(x, y):
    return all(x[p][m] == y[p][m] for p in PHASES for m in SCORED)


def side(sign):
    return {1: "a", -1: "b", 0: "tie"}[sign]


def explore_pair(a, b, phases, exact, printed, official, keep):
    """(summary, flags per point) for one pair. `exact` and `printed` hold one total per grid point."""
    signs = [relation(x, y) for x, y in zip(exact[a], exact[b])]
    flipped = [signs[official] * sign < 0 for sign in signs]
    hidden = {places: [sign != 0 and format(x, f".{places}f") == format(y, f".{places}f")
                       for sign, x, y in zip(signs, exact[a], exact[b])] for places in (1, 2)}
    moved = [sign != relation(x, y) for sign, x, y in zip(signs, printed[a], printed[b])]
    leads = [x - y for x, y in zip(exact[a], exact[b])]
    a_wins, b_wins = dominates(phases[a], phases[b]), dominates(phases[b], phases[a])
    summary = {
        "a": a, "b": b, "official": side(signs[official]),
        "identical_inputs": identical(phases[a], phases[b]),
        "dominance": "both" if a_wins and b_wins else "a" if a_wins else "b" if b_wins else None,
        "a_ahead": signs.count(1), "b_ahead": signs.count(-1), "tied": signs.count(0),
        "reversed": sum(flipped), "keep_all_reversed": sum(f and k for f, k in zip(flipped, keep)),
        "largest_a_lead": max(0.0, max(leads)), "largest_b_lead": max(0.0, -min(leads)),
        "rounding": {"hidden_1dp": sum(hidden[1]), "hidden_2dp": sum(hidden[2]),
                     "printed_inputs": sum(moved)},
    }
    return summary, [two + 2 * one + 4 * move for two, one, move in zip(hidden[2], hidden[1], moved)]


def explore(threat, phases, grid, official, keep):
    """(section of the report, order id per point, flags per point, totals per estimator) for one threat."""
    exact = {name: [score(phases[name], s) for s in grid] for name in ESTIMATORS}
    rounded = {name: as_printed(phases[name]) for name in ESTIMATORS}
    printed = {name: [score(rounded[name], s) for s in grid] for name in ESTIMATORS}

    texts = [order_text(dict(zip(ESTIMATORS, totals))) for totals in zip(*exact.values())]
    count, kept = Counter(texts), Counter(itertools.compress(texts, keep))
    orders = [{"id": f"{threat}-{i}", "text": text, "points": count[text], "share": count[text] / len(grid),
               "keep_all_points": kept[text], "official": text == texts[official],
               "first_index": texts.index(text)}
              for i, text in enumerate(sorted(count, key=lambda text: (-count[text], text)), 1)]
    ids = {order["text"]: order["id"] for order in orders}

    pairs, flags = [], [0] * len(grid)
    for a, b in itertools.combinations(ESTIMATORS, 2):
        summary, marks = explore_pair(a, b, phases, exact, printed, official, keep)
        pairs.append(summary)
        flags = [x | y for x, y in zip(flags, marks)]
    section = {"label": "exploratory, not a ranking", "orders": orders, "pairs": pairs}
    return section, [ids[text] for text in texts], flags, exact


# --- lines: one parameter moves, the rest stay official

def line_values(parameter, steps):
    """steps + 1 values. The first, middle and last of a logarithmic line are exact."""
    first, last, logarithmic = LINES[parameter]
    if not logarithmic:
        return [first + (last - first) * i / steps for i in range(steps + 1)]
    values = [first * (last / first) ** (i / steps) for i in range(steps + 1)]
    values[0], values[steps // 2], values[-1] = first, OFFICIAL[parameter], last
    return values


def line_setting(parameter, value):
    if parameter == "accuracy":
        return {**OFFICIAL, "accuracy": value, "consistency": 1 - value}
    if parameter in PHASES:
        return {**OFFICIAL, "phases": tuple(value if p == parameter else w
                                            for p, w in zip(PHASES, OFFICIAL["phases"]))}
    return {**OFFICIAL, parameter: value}


def crossovers(parameter, inputs):
    """Every value where a pair's strict lead changes. A tie in between does not count twice."""
    found, values = [], line_values(parameter, SCAN_STEPS)
    grid = [line_setting(parameter, v) for v in values]
    for threat in THREATS:
        phases, changes = inputs[threat], []
        totals = {name: [score(phases[name], s) for s in grid] for name in ESTIMATORS}
        for a, b in itertools.combinations(ESTIMATORS, 2):
            ahead = low = None  # the last strict lead seen, and where
            for value, x, y in zip(values, totals[a], totals[b]):
                sign = relation(x, y)
                if not sign:
                    continue
                if ahead and sign != ahead:
                    lo, hi = low, value
                    for _ in range(60):  # halving: far finer than 1e-9 of any value here
                        middle = (lo + hi) / 2
                        s = line_setting(parameter, middle)
                        if (score(phases[a], s) - score(phases[b], s)) * ahead > 0:
                            lo = middle
                        else:
                            hi = middle
                    changes.append({"threat": threat, "a": a, "b": b, "value": round(hi, 6),
                                    "below": a if ahead > 0 else b, "above": a if sign > 0 else b})
                ahead, low = sign, value
        found += sorted(changes, key=lambda c: (c["value"], c["a"], c["b"]))
    return found


def line(parameter, inputs):
    values = line_values(parameter, LINE_STEPS)
    grid = [line_setting(parameter, v) for v in values]
    official = 1.0 if parameter in PHASES else OFFICIAL[parameter]
    return {"values": values, "official": official,
            "scores": {t: {name: [score(inputs[t][name], s) for s in grid] for name in ESTIMATORS}
                       for t in THREATS},
            "crossovers": crossovers(parameter, inputs)}


# --- the report

def compare(first, second, inputs):
    """What a comparison of two of the six reports can support."""
    (threat, a), (other, b) = first, second
    x, y = inputs[threat][a], inputs[other][b]
    if threat != other:
        label = "unsupported"
    elif identical(x, y):
        label = "indistinguishable"
    else:
        label = "arithmetic only"
    return {"a": f"{threat}/{a}", "b": f"{other}/{b}", "label": label, "reason": REASONS[label]}


def analyse(files, pins=True):
    """(report, rows) from {path: bytes}. Raises InvalidInput or NotReproduced before exploring anything."""
    weights, reports = load(files)
    reproduce(weights, reports)
    digests = {path: hashlib.sha256(files[path]).hexdigest() for path in PINS}
    for path, wanted in PINS.items():
        if pins and digests[path] != wanted:
            raise InvalidInput(f"{path}: SHA-256 is {digests[path]}, not the pinned {wanted}")

    inputs = {t: {name: {p: {m: float(reports[t][name]["phases"][p][m]) for m in SCORED}
                         for p in PHASES} for name in ESTIMATORS} for t in THREATS}
    totals = []
    for threat, name in itertools.product(THREATS, ESTIMATORS):
        phases, published = inputs[threat][name], float(reports[threat][name]["score"])
        parts, recomputed = points(phases, OFFICIAL), score(phases, OFFICIAL)
        totals.append({"threat": threat, "estimator": name,
                       "published": published, "recomputed": recomputed,
                       "difference": recomputed - published, "reproduced": True,
                       "from_printed_inputs": score(as_printed(phases), OFFICIAL),
                       "phases": {p: {**phases[p], "points": parts[p]} for p in PHASES}})

    def official_order(key):
        return {t: order_text({r["estimator"]: r[key] for r in totals if r["threat"] == t}) for t in THREATS}

    grid = settings()
    official, keep = grid.index(OFFICIAL), [keeps_all(s) for s in grid]
    found = {t: explore(t, inputs[t], grid, official, keep) for t in THREATS}
    report = {
        "kind": "deadreckon practice score sensitivity", "schema": 1, "commit": COMMIT, "inputs": digests,
        "official": {
            "label": "official weights " + VERSION,
            "setting": {**OFFICIAL, "phases": list(OFFICIAL["phases"])}, "tolerance": TOLERANCE,
            "totals": totals, "order": official_order("recomputed"),
            "order_from_printed_inputs": official_order("from_printed_inputs")},
        "grid": {
            "points": len(grid), "keep_all_points": sum(keep), "official_index": official,
            "accuracy": [i / 10 for i in TENTHS], "half_score_m": list(HALF_SCORE_M),
            "k_overconfident": list(K_OVERCONFIDENT), "k_underconfident": list(K_UNDERCONFIDENT),
            "phases": [list(profile) for profile in PROFILES]},
        "exploratory": {t: found[t][0] for t in THREATS},
        "lines": {parameter: line(parameter, inputs) for parameter in LINES},
        "comparisons": [compare(x, y, inputs) for x, y in itertools.combinations(
            itertools.product(THREATS, ESTIMATORS), 2)],
        "unsupported": list(UNSUPPORTED), "limits": list(LIMITS),
    }
    rows = [{"index": i, "setting": setting,
             "scores": {t: {name: found[t][3][name][i] for name in ESTIMATORS} for t in THREATS},
             "order": {t: found[t][1][i] for t in THREATS}, "flags": {t: found[t][2][i] for t in THREATS}}
            for i, setting in enumerate(grid)]
    return report, rows


# --- output

def grid_csv(report, rows):
    names = list(itertools.product(THREATS, ESTIMATORS))
    weights = ("accuracy", "consistency", "half_score_m", "k_overconfident", "k_underconfident")
    lines = [["index", *weights, *PHASES, "official", *(f"{t}/{name}" for t, name in names),
              *(f"{t}_order" for t in THREATS), *(f"{t}_flags" for t in THREATS)]]
    for row in rows:
        s = row["setting"]
        lines.append([str(row["index"]),
                      *(format(x, "g") for x in (*(s[key] for key in weights), *s["phases"])),
                      str(int(row["index"] == report["grid"]["official_index"])),
                      *(format(row["scores"][t][name], ".6f") for t, name in names),
                      *(row["order"][t] for t in THREATS), *(str(row["flags"][t]) for t in THREATS)])
    return "".join(",".join(cells) + "\n" for cells in lines)


def page_data(report, rows):
    """What report.html draws. Reports with the same totals to 3 decimals share a column."""
    columns, scores = {}, []
    for t, name in itertools.product(THREATS, ESTIMATORS):
        column = [round(row["scores"][t][name], 3) for row in rows]
        if column not in scores:
            scores.append(column)
        columns[f"{t}/{name}"] = scores.index(column)
    position = {o["id"]: i for t in THREATS for i, o in enumerate(report["exploratory"][t]["orders"])}
    return {"report": report, "grid": {
        "columns": columns, "scores": scores,
        "order": {t: [position[row["order"][t]] for row in rows] for t in THREATS},
        "flags": {t: [row["flags"][t] for row in rows] for t in THREATS}}}


def outputs(report, rows):
    """{file name: bytes} for the three generated files. Writes nothing."""
    try:
        template = Path(__file__).resolve().with_name("template.html").read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise InvalidInput(f"template.html cannot be read: {e}") from None
    if template.count("__DATA__") != 1:
        raise InvalidInput("template.html must contain __DATA__ exactly once")
    data = json.dumps(page_data(report, rows), separators=(",", ":"), allow_nan=False)
    for character in "<>&":  # so that no text can end the script element that holds the data
        data = data.replace(character, f"\\u{ord(character):04x}")
    return {"report.json": (json.dumps(report, indent=1, allow_nan=False) + "\n").encode("utf-8"),
            "grid.csv": grid_csv(report, rows).encode("utf-8"),
            "report.html": template.replace("__DATA__", data).encode("utf-8")}


def pair_lines(pair, keep_all_points):
    a, b, rounding = pair["a"], pair["b"], pair["rounding"]
    if pair["identical_inputs"]:
        return [f"  {a} and {b}: identical published inputs, so they tie at every point."]
    official = {"a": f"officially {a} is ahead", "b": f"officially {b} is ahead", "tie": "officially tied"}
    out = [f"  {a} and {b}: {official[pair['official']]}.",
           f"    {a} ahead at {pair['a_ahead']:,} points, {b} at {pair['b_ahead']:,}, "
           f"tied at {pair['tied']:,}.",
           f"    Reversed at {pair['reversed']:,} points, {pair['keep_all_reversed']:,} of them among the "
           f"{keep_all_points:,} that keep all components."]
    if pair["dominance"] in ("a", "b"):
        ahead, behind = (a, b) if pair["dominance"] == "a" else (b, a)
        out.append(f"    No weights of this form can put {behind} ahead of {ahead}.")
    out.append(f"    Rounding: unequal totals print the same at {rounding['hidden_1dp']:,} points with "
               f"1 decimal, {rounding['hidden_2dp']:,} with 2.")
    out.append(f"    With the README's rounded inputs, who is ahead (or a tie) changes at "
               f"{rounding['printed_inputs']:,} points.")
    return out


def wrapped(text):
    return textwrap.wrap(text, 108, initial_indent="  - ", subsequent_indent="    ")


def summary(report):
    """The plain-text account printed on success."""
    official, grid = report["official"], report["grid"]
    totals = official["totals"]
    out = ["Deadreckon practice scores under other weights",
           f"Source: commit {report['commit']}", "",
           f"OFFICIAL TOTALS, weights {VERSION}: "
           f"{sum(r['reproduced'] for r in totals)} of {len(totals)} reproduced"]
    for r in totals:
        out.append(f"  {r['threat']:<10}  {r['estimator']:<14}  published {r['published']:.9f}  "
                   f"recomputed {r['recomputed']:.9f}")
    for t in THREATS:
        same = official["order"][t] == official["order_from_printed_inputs"][t]
        out.append(f"  {t}: {official['order'][t]} (" + ("the same" if same else "NOT the same")
                   + " from the README's rounded inputs)")
    out += ["", f"EXPLORATORY, not a ranking: {grid['points']:,} alternative weightings, "
            f"{grid['keep_all_points']:,} of which keep all components",
            "Counts describe this grid only. They are not probabilities."]
    for t in THREATS:
        section = report["exploratory"][t]
        out += ["", f"{t}, orders by number of points"]
        for o in section["orders"]:
            out.append(f"  {o['points']:>5,}  {o['text']}" + ("  (as official)" if o["official"] else ""))
        out.append(f"{t}, pairs")
        for pair in section["pairs"]:
            out += pair_lines(pair, grid["keep_all_points"])
    out += ["", "Crossovers when one parameter moves and the rest stay official"]
    for parameter, found in report["lines"].items():
        values = found["values"]
        span = f"{parameter}, {values[0]:g} to {values[-1]:g}, official {found['official']:g}"
        if not found["crossovers"]:
            out.append(f"  {span}: none")
            continue
        out.append(f"  {span}:")
        for c in found["crossovers"]:
            out.append(f"    {c['value']:.6f}  {c['threat']}: {c['below']} ahead below, "
                       f"{c['above']} ahead above")
    out += ["", "Comparisons between the six reports"]
    count = Counter(c["label"] for c in report["comparisons"])
    for label, reason in REASONS.items():
        if count[label]:
            out += wrapped(f"{label} ({count[label]} of {len(report['comparisons'])} pairs): {reason}")
    for title, key in (("Not supported by this analysis", "unsupported"), ("Limits", "limits")):
        out += ["", title, *(part for text in report[key] for part in wrapped(text))]
    return "\n".join(out) + "\n"


def write(folder, files):
    """Write the files whole, or none. Replacing by name never writes through an existing link."""
    folder.mkdir(parents=True, exist_ok=True)
    for name in files:
        if (folder / name).is_dir():
            raise InvalidInput(f"cannot write {folder / name}: it is a folder")
    with tempfile.TemporaryDirectory(dir=folder) as part:
        for name, body in files.items():
            Path(part, name).write_bytes(body)
        for name in files:
            os.replace(Path(part, name), folder / name)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], epilog=__doc__.split("\n\n")[-1])
    source = ap.add_mutually_exclusive_group(required=True)
    source.add_argument("--repo", metavar="PATH", help="Git repository to read; its working tree is ignored")
    source.add_argument("--dir", metavar="PATH", help="folder with the three files at the same paths")
    ap.add_argument("--out", metavar="DIR", help="also write report.json, grid.csv and report.html here")
    a = ap.parse_args(argv)
    try:
        source = Commit(a.repo) if a.repo is not None else Folder(a.dir)
        out = None if a.out is None else Path(a.out).expanduser().resolve()
        # Compared as files, not as text, so that a link or a change of letter case does not hide the source.
        if out and any(p.exists() and p.samefile(root) for p in (out, *out.parents) for root in source.roots):
            raise InvalidInput(f"refusing to write inside the source: {out}")
        report, rows = analyse({path: source.read(path) for path in PINS})
        text = summary(report)
        if out:
            write(out, outputs(report, rows))
    except (InvalidInput, NotReproduced, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2 if isinstance(e, NotReproduced) else 1
    print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
