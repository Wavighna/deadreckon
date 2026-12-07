"""Tests for sensitivity.py, written from its contract without reading the implementation (one Git test came later).

    python3 -I -S -B test_sensitivity.py (--repo PATH | --dir PATH) [unittest options]

Expected values come from the oracle below: 40-digit decimals and exp of summed logarithms, not the tool's own
arithmetic. Every grid check runs twice, on the archived inputs and on a synthetic set built to reach the branches the
archived numbers never touch. The repository is only read; the tool itself is pointed at throwaway folders.
"""
import argparse
import ast
import contextlib
import copy
import csv
import decimal
import functools
import hashlib
import importlib.util
import io
import itertools
import json
import math
import os
import pathlib
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from html.parser import HTMLParser

HERE = pathlib.Path(__file__).resolve().parent
TOOL = HERE / "sensitivity.py"
D = decimal.Decimal
decimal.getcontext().prec = 40

COMMIT = "6586c0a63dbc9de1da2c0958c5058ec7946d4caa"
THREATS, PHASES = ("open_sky", "slow_drift"), ("clean", "drift", "release")
ESTIMATORS = ("dead_reckoning", "loose_ekf", "monitored_ekf")
PAIRS = list(itertools.combinations(ESTIMATORS, 2))
REPORTS = [f"{t}/{e}" for t in THREATS for e in ESTIMATORS]
WEIGHTS, OPEN, SLOW = "deadreckon/score/weights.yaml", "results/open_sky_0-99.json", "results/slow_drift_0-99.json"
PINS = {WEIGHTS: "0e34d95ba406c3e0b443865cd7b4de2ca5a902f65810e2a8c1d6efc9cbdd0fa5",
        OPEN: "69cd8d6de77d3801b71a6e291b96de38b2923fc28f2beaf128233cc5574ed30c",
        SLOW: "b0d31dba50f31176be8d6a2b18123377ced2c7dd876fc616d8617d9cbfc6b9d4"}
KEYS = ("accuracy", "consistency", "half_score_m", "k_overconfident", "k_underconfident", "phases")
OFFICIAL = dict(zip(KEYS, (0.4, 0.6, 50, 0.6, 0.2, (1, 1, 1))))
AXES = ([i / 10 for i in range(11)], [12.5, 25, 50, 100, 200], [0.3, 0.6, 1.2], [0.1, 0.2, 0.4],
        [w for w in itertools.product(range(3), repeat=3) if math.gcd(math.gcd(*w[:2]), w[2]) == 1])
GRID = [dict(zip(KEYS, (a, (10 - round(10 * a)) / 10, h, ko, ku, w))) for a, h, ko, ku, w in itertools.product(*AXES)]
KEEP = [0 < s["accuracy"] < 1 and min(s["phases"]) > 0 for s in GRID]
LINES = {"accuracy": (0, 1), "half_score_m": (12.5, 200), "k_overconfident": (0.3, 1.2), "k_underconfident": (0.1, 0.4),
         "clean": (0, 2), "drift": (0, 2), "release": (0, 2)}  # the three middle ones are spaced in the logarithm
HEADER = ("index,accuracy,consistency,half_score_m,k_overconfident,k_underconfident,clean,drift,release,official,"
          + ",".join(REPORTS) + ",open_sky_order,slow_drift_order,open_sky_flags,slow_drift_flags")
# Synthetic (cep90, anees) per phase. open_sky: dead_reckoning dominates; the EKFs differ by 1e-12 m, so they tie without
# identical inputs. slow_drift: the EKFs swap two phases, so they tie only when clean and drift weigh the same; ANEES of
# 0, 3 and nearly 0 (printed as 0.00), and ratios either side of 10.
SYNTHETIC = {"open_sky": (((10, 3), (20, 2), (5, 4)), ((10, 5), (25, 1.5), (5, 4.5)),
                          ((10.000000000001, 5), (25, 1.5), (5, 4.5))),
             "slow_drift": (((30, 0), (1.26, 2.9), (90, 0.01)), ((40, 8), (60, 2), (80.04, 29.9)),
                            ((60, 2), (40, 8), (80.04, 29.9)))}
ARGS = argparse.Namespace(repo=None, dir=None)
S = TMP = REAL = None


# ---- oracle -----------------------------------------------------------------------------------------------------------

@functools.lru_cache(None)
def part(cep90, anees, a, c, half, over, under):
    """accuracy^a * honesty^c for one phase, as exp(-a ln(1 + cep90/half) - c k |ln r|)."""
    if anees == 0:
        return D(0)
    log_r = (D(anees) / 3).ln()
    return (-D(a) * (1 + D(cep90) / D(half)).ln() - D(c) * D(over if log_r > 0 else under) * abs(log_r)).exp()


def points(phases, s):
    """Each phase's share of the total."""
    total = sum(D(w) for w in s["phases"])
    return [100 * D(w) * part(phases[p]["cep90"], phases[p]["anees"], *(s[k] for k in KEYS[:5])) / total
            for p, w in zip(PHASES, s["phases"])]


def oracle(phases, s):
    return sum(points(phases, s))


def relation(x, y):
    return "tie" if abs(x - y) <= D("1e-9") else "a" if x > y else "b"


def order_text(scores):
    names = sorted(scores, key=lambda n: (-scores[n], n))
    groups = [names[:1]]
    for before, name in zip(names, names[1:]):
        if relation(scores[before], scores[name]) == "tie":
            groups[-1].append(name)
        else:
            groups.append([name])
    return " > ".join(" = ".join(sorted(g)) for g in groups)


def printed(phases):
    """The inputs as the README prints them."""
    ratio = {p: phases[p]["anees"] / 3 for p in PHASES}
    return {p: {"cep90": D(format(phases[p]["cep90"], ".1f")),
                "anees": 3 * D(format(ratio[p], ".2f" if ratio[p] < 10 else ".0f"))} for p in PHASES}


def dominates(x, y):
    """|ln(a/3)| <= |ln(b/3)| on one side of 3 is just a lying between 3 and b."""
    return all(x[p]["cep90"] <= y[p]["cep90"] and (
        x[p]["anees"] in (3, y[p]["anees"]) or 3 < x[p]["anees"] <= y[p]["anees"]
        or y[p]["anees"] <= x[p]["anees"] < 3) for p in PHASES)


def line_setting(name, value):
    s = dict(OFFICIAL)
    if name in PHASES:
        s["phases"] = tuple(value if p == name else 1 for p in PHASES)
    else:
        s[name] = value
        if name == "accuracy":
            s["consistency"] = 1 - D(value)
    return s


def along(name, t):
    """The line's value a fraction t (0..1) of the way along."""
    lo, hi = map(D, LINES[name])
    return lo + (hi - lo) * t if name == "accuracy" or name in PHASES else lo * (t * (hi / lo).ln()).exp()


def crossings(name, x, y, a, b, steps=997):
    """Every strict change of lead on a line, from this file's own scan (finer than the contract asks for)."""
    def gap(v):
        return oracle(x, line_setting(name, v)) - oracle(y, line_setting(name, v))
    found, last = [], None
    for v in (along(name, D(i) / steps) for i in range(steps + 1)):
        ahead = {"a": a, "b": b}.get(relation(gap(v), 0))
        if ahead and last and ahead != last[1]:
            lo, hi, positive = last[0], v, last[1] == a
            for _ in range(70):
                mid = (lo + hi) / 2
                lo, hi = (mid, hi) if (gap(mid) > 0) == positive else (lo, mid)
            found.append({"a": a, "b": b, "value": lo, "below": last[1], "above": ahead})
        last = (v, ahead) if ahead else last
    return found


@functools.lru_cache(None)
def truth(kind):
    """What analyse() should say about the grid and the lines, in the report's own shape."""
    t = {"phases": phases_of(inputs(kind)), "scores": [{} for _ in GRID], "flags": [{} for _ in GRID],
         "order": [{} for _ in GRID], "exploratory": {}, "printed": {}}
    for threat, by_name in t["phases"].items():
        rough = {e: printed(p) for e, p in by_name.items()}
        t["printed"][threat] = {e: oracle(p, OFFICIAL) for e, p in rough.items()}
        exact = [{e: oracle(p, s) for e, p in by_name.items()} for s in GRID]
        again = [{e: oracle(p, s) for e, p in rough.items()} for s in GRID]
        at = GRID.index(OFFICIAL)
        flags, pairs = [0] * len(GRID), []
        for a, b in PAIRS:
            lead = [relation(x[a], x[b]) for x in exact]
            other = {"a": "b", "b": "a"}.get(lead[at])
            hidden = [[r != "tie" and format(float(x[a]), f) == format(float(x[b]), f) for r, x in zip(lead, exact)]
                      for f in (".2f", ".1f")]
            moved = [r != relation(x[a], x[b]) for r, x in zip(lead, again)]
            for bit, marks in zip((1, 2, 4), (*hidden, moved)):
                flags = [f | bit * m for f, m in zip(flags, marks)]
            wins = [dominates(by_name[x], by_name[y]) for x, y in ((a, b), (b, a))]
            pairs.append({
                "a": a, "b": b, "official": lead[at], "identical_inputs": by_name[a] == by_name[b],
                "dominance": {(True, True): "both", (True, False): "a", (False, True): "b"}.get(tuple(wins)),
                "a_ahead": lead.count("a"), "b_ahead": lead.count("b"), "tied": lead.count("tie"),
                "reversed": lead.count(other), "keep_all_reversed": sum(k and r == other for k, r in zip(KEEP, lead)),
                "largest_a_lead": max(D(0), *(x[a] - x[b] for x in exact)),
                "largest_b_lead": max(D(0), *(x[b] - x[a] for x in exact)),
                "rounding": {"hidden_1dp": sum(hidden[1]), "hidden_2dp": sum(hidden[0]), "printed_inputs": sum(moved)}})
        texts = [order_text(x) for x in exact]
        count, kept = Counter(texts), Counter(x for x, k in zip(texts, KEEP) if k)
        listed = sorted(count, key=lambda x: (-count[x], x))
        orders = [{"id": f"{threat}-{n}", "text": x, "points": count[x], "share": count[x] / D(9405),
                   "keep_all_points": kept[x], "official": x == texts[at], "first_index": texts.index(x)}
                  for n, x in enumerate(listed, 1)]
        t["exploratory"][threat] = {"label": "exploratory, not a ranking", "orders": orders, "pairs": pairs}
        for i, (x, text, f) in enumerate(zip(exact, texts, flags)):
            t["scores"][i][threat], t["order"][i][threat], t["flags"][i][threat] = x, text, f
    return t


# ---- inputs -----------------------------------------------------------------------------------------------------------

def phases_of(files):
    reports = {t: json.loads(files[p]) for t, p in zip(THREATS, (OPEN, SLOW))}
    return {t: {r["estimator"]: {p: {k: r["phases"][p][k] for k in ("cep90", "anees")} for p in PHASES}
                for r in sorted(reports[t], key=lambda r: r["estimator"])} for t in THREATS}


def git(*args):
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    return subprocess.run(["git", "-C", ARGS.repo, *args], env=env, check=True, stdout=subprocess.PIPE).stdout


def edit(change, path=OPEN):
    """The archived files with one results file changed; a string "@@X" becomes the bare token X."""
    data = json.loads(REAL[path])
    data = change(data) or data
    return {**REAL, path: re.sub(r'"@@(.*?)"', r"\1", json.dumps(data, indent=1)).encode()}


def raw(path, old, new):
    assert REAL[path].count(old), old
    return {**REAL, path: REAL[path].replace(old, new, 1)}


def put(value, *keys):
    def change(data):
        for k in keys[:-1]:
            data = data[k]
        data[keys[-1]] = value(data[keys[-1]]) if callable(value) else value
    return change


def drop(*keys):
    def change(data):
        for k in keys[:-1]:
            data = data[k]
        del data[keys[-1]]
    return change


@functools.lru_cache(None)
def inputs(kind):
    if kind == "archived":
        return REAL
    files = dict(REAL)
    for threat, path in zip(THREATS, (OPEN, SLOW)):
        data = json.loads(REAL[path])
        for r in data:
            for p, (cep90, anees) in zip(PHASES, SYNTHETIC[threat][ESTIMATORS.index(r["estimator"])]):
                r["phases"][p].update(cep90=cep90, anees=anees)
            r["score"] = float(oracle(r["phases"], OFFICIAL))
        files[path] = json.dumps(data).encode()
    return files


@functools.lru_cache(None)
def result(kind):
    return S.analyse(dict(inputs(kind)), pins=kind == "archived")


@functools.lru_cache(None)
def written():
    return S.outputs(*result("archived"))


def load(path):
    spec = importlib.util.spec_from_file_location("sensitivity_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def folder(name, files):
    """A --dir style source folder holding these bytes."""
    root = TMP / name
    for path, data in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(data)
    return root


def setUpModule():
    global S, TMP, REAL
    if not (ARGS.repo or ARGS.dir):
        raise RuntimeError("inputs needed: python3 -I -S -B test_sensitivity.py (--repo PATH | --dir PATH)")
    if ARGS.repo:
        REAL = {p: git("cat-file", "blob", f"{COMMIT}:{p}") for p in PINS}
    else:
        REAL = {p: pathlib.Path(ARGS.dir, p).read_bytes() for p in PINS}
    wrong = [p for p in PINS if hashlib.sha256(REAL[p]).hexdigest() != PINS[p]]
    if wrong:
        raise RuntimeError(f"not the pinned inputs: {wrong}")
    holder = tempfile.TemporaryDirectory(prefix="score-sensitivity-")
    unittest.addModuleCleanup(holder.cleanup)
    TMP = pathlib.Path(holder.name)
    S = load(TOOL)


def difference(x, y, at="value"):
    """Where two unequal values first differ and what each has there, shortened."""
    if type(x) is type(y) and isinstance(x, dict) and set(x) == set(y):
        key = next((k for k in x if x[k] != y[k]), None)
        if key in x:
            return difference(x[key], y[key], f"{at}[{key!r}]")
    elif type(x) is type(y) and isinstance(x, (list, tuple, str, bytes)):
        i = next((i for i, (a, b) in enumerate(zip(x, y)) if a != b), min(len(x), len(y)))
        if isinstance(x, (str, bytes)) or i == min(len(x), len(y)):
            at, x, y = f"{at} (lengths {len(x)} and {len(y)}) from {i}", x[i:i + 60], y[i:i + 60]
        else:
            return difference(x[i], y[i], f"{at}[{i}]")
    return f"{at}: {repr(x)[:200]} != {repr(y)[:200]}"


class Case(unittest.TestCase):
    def assertEqual(self, first, second, msg=None):
        """The usual check, but a large mismatch names its first difference: difflib would take many minutes."""
        if first == second:
            return
        if max(len(repr(first)), len(repr(second))) > 5000:
            self.fail(self._formatMessage(msg, difference(first, second)))
        super().assertEqual(first, second, msg)

    def near(self, got, want, tol=1e-9, at=""):
        """Same shape, equal text, flags and counts, numbers within tol."""
        if isinstance(want, dict):
            self.assertEqual(set(got), set(want), at)
            for k in want:
                self.near(got[k], want[k], tol, f"{at}/{k}")
        elif isinstance(want, (list, tuple)):
            self.assertEqual(len(got), len(want), at)
            for i, (g, w) in enumerate(zip(got, want)):
                self.near(g, w, tol, f"{at}/{i}")
        elif isinstance(want, (float, D)):
            self.assertTrue(type(got) in (int, float) and abs(D(got) - D(want)) <= D(tol), f"{at}: {got} not {want}")
        else:
            self.assertEqual((got, isinstance(got, bool)), (want, isinstance(want, bool)), at)

    def refused(self, error, files, *names, pins=False):
        """analyse raises exactly this exception and its message has one of the names."""
        with self.assertRaises(Exception) as caught:
            S.analyse(files, pins=pins)
        self.assertIs(type(caught.exception), error, repr(caught.exception))
        self.assertTrue(any(n in str(caught.exception) for n in names), f"{names} not in: {caught.exception}")


# ---- formula and grid ------------------------------------------------------------------------------------------------

class Formula(Case):
    def test_hand_worked(self):
        e, same = math.e, lambda cep90, anees: [(cep90, anees)] * 3
        cases = [  # what, (cep90, anees) per phase, changes to the official setting, expected
            ("honest at the half-score distance", same(50, 3), {}, 100 * 0.5 ** 0.4),
            ("accuracy only", same(50, 3), {"accuracy": 1, "consistency": 0}, 50),
            ("accuracy only ignores a wrong ANEES", same(150, 3000), {"accuracy": 1, "consistency": 0}, 25),
            ("consistency only ignores CEP90", same(1e6, 3), {"accuracy": 0, "consistency": 1}, 100),
            ("perfect", same(0, 3), {}, 100),
            ("half distance doubled", same(100, 3), {"half_score_m": 100}, 100 * 0.5 ** 0.4),
            ("overconfident by e", same(0, 3 * e), {}, 100 * math.exp(-0.36)),
            ("underconfident by e", same(0, 3 / e), {}, 100 * math.exp(-0.12)),
            ("overconfident by 2", same(0, 6), {"accuracy": 0, "consistency": 1, "k_overconfident": 1}, 50),
            ("underconfident by 2", same(0, 1.5), {"accuracy": 0, "consistency": 1, "k_underconfident": 2}, 25),
            ("k of the other side is unused", same(0, 6), {"k_underconfident": 9}, 100 * 2 ** -0.36),
            ("ANEES 0 keeps its weight", [(0, 0), (0, 3), (0, 3)], {}, 200 / 3),
            ("ANEES 0 contributes 0 even when consistency has no weight", [(0, 0), (0, 3), (0, 3)],
             {"accuracy": 1, "consistency": 0}, 200 / 3),
            ("ANEES 0 everywhere", same(0, 0), {}, 0),
            ("one phase only", [(50, 3), (1e9, 1e9), (0, 0)], {"accuracy": 1, "consistency": 0, "phases": (1, 0, 0)}, 50),
            ("phases 2:1:0", [(0, 3), (50, 3), (0, 0)], {"accuracy": 1, "consistency": 0, "phases": (2, 1, 0)}, 250 / 3),
        ]
        for what, values, change, want in cases:
            with self.subTest(what):
                phases = {p: {"cep90": c, "anees": a, "cep50": 1, "outside_95": 0} for p, (c, a) in zip(PHASES, values)}
                self.near(S.score(phases, {**OFFICIAL, **change}), float(want))
                self.assertLess(abs(oracle(phases, {**OFFICIAL, **change}) - D(want)), D("1e-12"), "oracle")

    def test_off_grid(self):
        rng = random.Random(3)
        for i in range(300):
            phases = {p: {"cep90": 10 ** rng.uniform(-2, 4), "anees": 10 ** rng.uniform(-3, 6)} for p in PHASES}
            s = dict(zip(KEYS, (*(rng.uniform(0, 1.5) for _ in "ac"), rng.uniform(1, 300), *(rng.uniform(0, 2) for _ in "ou"),
                                tuple(rng.uniform(0.01, 3) for _ in PHASES))))
            self.near(S.score(phases, s), oracle(phases, s), at=f"case {i}")


class Grid(Case):
    def test_constants(self):
        want = {"COMMIT": COMMIT, "THREATS": THREATS, "ESTIMATORS": ESTIMATORS, "PHASES": PHASES, "PINS": PINS,
                "TIE": 1e-9, "OFFICIAL": OFFICIAL}
        self.assertEqual({k: getattr(S, k) for k in want}, want)
        for x, y in ((S.InvalidInput, S.NotReproduced), (S.NotReproduced, S.InvalidInput)):
            self.assertFalse(issubclass(x, y))

    def test_settings(self):
        got = S.settings()
        self.assertEqual((len(got), len({tuple(s[k] for k in KEYS) for s in got})), (9405, 9405))
        self.assertEqual(got, GRID)  # same points in the same index order
        self.assertEqual(sum(0 < s["accuracy"] < 1 and all(w > 0 for w in s["phases"]) for s in got), 2835)
        profiles = [s["phases"] for s in got[:19]]
        self.assertEqual((profiles, len(set(profiles))), (sorted(profiles), 19))
        for u, v in itertools.combinations(profiles, 2):  # parallel vectors have a zero cross product
            self.assertTrue(any(u[i] * v[j] != u[j] * v[i] for i, j in ((0, 1), (0, 2), (1, 2))), (u, v))
        for w in itertools.product(range(3), repeat=3):  # every other profile is a multiple of one that is kept
            if any(w):
                self.assertTrue(any(tuple(k * x for x in p) == w for p in profiles for k in (1, 2)), w)

    def test_report_grid(self):
        grid = result("archived")[0]["grid"]
        self.assertEqual(json.loads(json.dumps(grid)), {
            "points": 9405, "keep_all_points": 2835, "official_index": GRID.index(OFFICIAL),
            **dict(zip(("accuracy", "half_score_m", "k_overconfident", "k_underconfident"), AXES)),
            "phases": [list(w) for w in AXES[4]]})


# ---- everything recomputed, on both input sets -----------------------------------------------------------------------

class Recomputed:
    def setUp(self):
        self.report, self.rows = result(self.kind)
        self.truth = truth(self.kind)

    def test_official(self):
        got, t = self.report["official"], self.truth
        self.assertEqual((got["label"], got["tolerance"]), ("official weights 0.1.0", 1e-9))
        self.assertEqual(got["setting"], {**OFFICIAL, "phases": [1, 1, 1]})
        self.assertEqual([f"{x['threat']}/{x['estimator']}" for x in got["totals"]], REPORTS)
        files = inputs(self.kind)
        published = {(r["threat"], r["estimator"]): r["score"] for p in (OPEN, SLOW) for r in json.loads(files[p])}
        for x in got["totals"]:
            threat, name = x["threat"], x["estimator"]
            with self.subTest(threat=threat, estimator=name):
                phases, total = t["phases"][threat][name], oracle(t["phases"][threat][name], OFFICIAL)
                self.assertEqual(x["published"], published[threat, name])
                self.assertIs(x["reproduced"], True)
                self.near([x["recomputed"], x["published"]], [total, total])
                self.near(abs(x["difference"]), abs(x["published"] - x["recomputed"]), 1e-13)
                self.near(x["from_printed_inputs"], t["printed"][threat][name])
                self.near(x["phases"], {p: {**phases[p], "points": v} for p, v in zip(PHASES, points(phases, OFFICIAL))})
                self.near(sum(v["points"] for v in x["phases"].values()), D(x["recomputed"]))
        at = GRID.index(OFFICIAL)
        self.assertEqual(got["order"], t["order"][at])
        self.assertEqual(got["order_from_printed_inputs"], {k: order_text(v) for k, v in t["printed"].items()})
        self.assertEqual(self.report["inputs"], {p: hashlib.sha256(b).hexdigest() for p, b in files.items()})

    def test_scores(self):
        self.assertEqual([r["index"] for r in self.rows], list(range(9405)))
        self.assertEqual([{**r["setting"], "phases": tuple(r["setting"]["phases"])} for r in self.rows], GRID)
        self.near([r["scores"] for r in self.rows], self.truth["scores"])

    def test_orders(self):
        for threat in THREATS:
            got, want = self.report["exploratory"][threat], self.truth["exploratory"][threat]
            self.near(got["orders"], want["orders"], 1e-12, threat)
            self.assertEqual(sum(x["points"] for x in got["orders"]), 9405)
            text = {x["id"]: x["text"] for x in got["orders"]}
            self.assertEqual([text[r["order"][threat]] for r in self.rows], [x[threat] for x in self.truth["order"]])

    def test_pairs(self):
        for threat in THREATS:
            got, want = self.report["exploratory"][threat], self.truth["exploratory"][threat]
            self.assertEqual((set(got), got["label"]), (set(want), want["label"]))
            self.near(got["pairs"], want["pairs"], at=threat)
            for x in got["pairs"]:
                self.assertEqual(x["a_ahead"] + x["b_ahead"] + x["tied"], 9405)
                if x["identical_inputs"]:
                    self.assertEqual((x["tied"], x["dominance"]), (9405, "both"))
                for winner, never in (("a", "b_ahead"), ("b", "a_ahead")):
                    if x["dominance"] in (winner, "both"):
                        self.assertEqual(x[never], 0)

    def test_flags(self):
        self.assertEqual([r["flags"] for r in self.rows], self.truth["flags"])
        for threat in THREATS:
            for bit, name in ((1, "hidden_2dp"), (2, "hidden_1dp"), (4, "printed_inputs")):
                each = [p["rounding"][name] for p in self.report["exploratory"][threat]["pairs"]]
                marked = sum(bool(r["flags"][threat] & bit) for r in self.rows)
                self.assertTrue(max(each) <= marked <= sum(each), (threat, name, each, marked))

    def test_lines(self):
        self.assertEqual(list(self.report["lines"]), list(LINES))
        for name, line in self.report["lines"].items():
            with self.subTest(name):
                official = OFFICIAL.get(name, 1)
                middle = 16 if name == "accuracy" else 20
                self.assertEqual(set(line), {"values", "official", "scores", "crossovers"})
                self.assertEqual((line["official"], line["values"][0], line["values"][middle], line["values"][-1]),
                                 (official, LINES[name][0], official, LINES[name][1]))
                self.near(line["values"], [along(name, D(i) / 40) for i in range(41)], 1e-10)
                self.near(line["scores"], {t: {e: [oracle(p, line_setting(name, v)) for v in line["values"]]
                                               for e, p in by_name.items()} for t, by_name in self.truth["phases"].items()})

    def test_crossovers(self):
        for name, line in self.report["lines"].items():
            with self.subTest(name):
                got = line["crossovers"]
                want = [{"threat": t, **x} for t, by_name in self.truth["phases"].items() for a, b in PAIRS
                        for x in crossings(name, by_name[a], by_name[b], a, b)]
                key = lambda x: (THREATS.index(x["threat"]), round(float(x["value"]), 6), x["a"], x["b"])  # noqa: E731
                self.assertEqual(got, sorted(got, key=key))
                self.near(got, sorted(want, key=key), 1.5e-6)
                for x in got:
                    self.assertEqual(x["value"], round(x["value"], 6))
                    both = [self.truth["phases"][x["threat"]][x[k]] for k in "ab"]
                    for side, step in (("below", -1e-5), ("above", 1e-5)):
                        s = line_setting(name, x["value"] + step)
                        ahead = relation(*(oracle(p, s) for p in both))
                        self.assertEqual(x.get(ahead), x[side], (x, side))


class Archived(Recomputed, Case):
    kind = "archived"

    def test_known_orders(self):
        want = {"open_sky": "loose_ekf = monitored_ekf > dead_reckoning",
                "slow_drift": "monitored_ekf > dead_reckoning > loose_ekf"}
        self.assertEqual(self.report["official"]["order"], want)
        self.assertEqual({t: [x["text"] for x in self.report["exploratory"][t]["orders"] if x["official"]]
                          for t in THREATS}, {t: [x] for t, x in want.items()})


class Synthetic(Recomputed, Case):
    kind = "synthetic"

    def test_reaches_the_rare_branches(self):
        sky, slow = (self.truth["exploratory"][t]["pairs"] for t in THREATS)
        self.assertEqual([p["dominance"] for p in sky], ["a", "a", "a"])
        self.assertEqual((sky[2]["identical_inputs"], sky[2]["tied"]), (False, 9405))
        self.assertEqual((slow[2]["official"], slow[2]["reversed"]), ("tie", 0))
        self.assertTrue(slow[2]["a_ahead"] and slow[2]["b_ahead"])
        self.assertTrue(slow[0]["reversed"] and all(slow[0]["rounding"].values()))
        labels = {(x["a"], x["b"]): x["label"] for x in self.report["comparisons"]}
        self.assertEqual(labels["open_sky/loose_ekf", "open_sky/monitored_ekf"], "arithmetic only")

    def test_dominance_needs_the_same_side_of_3(self):
        data = json.loads(inputs("synthetic")[OPEN])
        r = next(r for r in data if r["estimator"] == "dead_reckoning")
        r["phases"]["release"]["anees"] = 2.5  # nearer to 3 than the EKFs' 4.5, but on the other side
        r["score"] = float(oracle(r["phases"], OFFICIAL))
        report, _ = S.analyse({**inputs("synthetic"), OPEN: json.dumps(data).encode()}, pins=False)
        pairs = report["exploratory"]["open_sky"]["pairs"]
        self.assertEqual([p["dominance"] for p in pairs], [None, None, "a"])


# ---- labels ----------------------------------------------------------------------------------------------------------

CLAIM = re.compile(r"\b(rank\w*|winner\w*|best|safe\w*)\b", re.I)
DENIAL = re.compile(r"\b(no|not|nor|never|none|nothing|neither|cannot|without|unsupported)\b|n't\b", re.I)


def claims(text):
    """Uses of rank, winner, best or safe with no denial close by."""
    text = " ".join(text.split())
    return [text[max(0, m.start() - 40):m.end() + 40] for m in CLAIM.finditer(text)
            if not DENIAL.search(text[max(0, m.start() - 100):m.end() + 60])]


class Labels(Case):
    def setUp(self):
        self.report = result("archived")[0]

    def test_sections(self):
        self.assertEqual(set(self.report), {"kind", "schema", "commit", "inputs", "official", "grid", "exploratory", "lines",
                                            "comparisons", "unsupported", "limits"})
        self.assertEqual([self.report[k] for k in ("kind", "schema", "commit", "inputs")],
                         ["deadreckon practice score sensitivity", 1, COMMIT, PINS])
        self.assertEqual(set(self.report["official"]), {"label", "setting", "tolerance", "totals", "order",
                                                        "order_from_printed_inputs"})
        for section in self.report["exploratory"].values():
            self.assertEqual((set(section), section["label"]), ({"label", "orders", "pairs"}, "exploratory, not a ranking"))

    def test_comparisons(self):
        got = self.report["comparisons"]
        self.assertEqual([(x["a"], x["b"]) for x in got], list(itertools.combinations(REPORTS, 2)))
        for x in got:
            same = x["a"].split("/")[0] == x["b"].split("/")[0]
            twins = (x["a"], x["b"]) == ("open_sky/loose_ekf", "open_sky/monitored_ekf")
            self.assertEqual(x["label"], "indistinguishable" if twins else "arithmetic only" if same else "unsupported", x)
            self.assertTrue(set(x) == {"a", "b", "label", "reason"} and len(x["reason"]) > 10, x)
        self.assertEqual(Counter(x["label"] for x in got), {"unsupported": 9, "arithmetic only": 5, "indistinguishable": 1})

    def test_topics(self):
        topics = {"unsupported": [("weight", "compar|differ|between|across"),
                                  ("share|fraction|percent|count", "probab|support|likel|evidence"),
                                  ("rank|winner", "explor|order|grid|weight"),
                                  ("gap|lead|differ|margin", "flight|spread|meaning|noise"),
                                  ("threat|condition", "compar|across|between|differ"),
                                  ("safe|real", "world|perform|safe|flight")],
                  "limits": [("cep90", "anees", "publish"), ("grid", "choice|chos|spacing|corner"),
                             ("weight", r"metric|defin|\b3\b"), (r"six|\b6\b", "100", "seed")]}
        for key, wanted in topics.items():
            for words in wanted:
                with self.subTest(section=key, topic=words):
                    self.assertTrue(any(all(re.search(w, s, re.I) for w in words) for s in self.report[key]))

    def test_no_rank_winner_or_safety_claim(self):
        report = {k: v for k, v in self.report.items() if k != "unsupported"}  # that list names what is not claimed
        page = re.sub(r"(?is)<(script|style)\b.*?</\1>|<[^>]*>", " ", written()["report.html"].decode())
        for where, text in (("report", json.dumps(report)), ("grid.csv", written()["grid.csv"].decode()), ("page", page)):
            self.assertEqual(claims(text), [], where)
        for word in ("official", "exploratory"):
            self.assertIn(word, page.lower())


# ---- invalid inputs --------------------------------------------------------------------------------------------------

class Validation(Case):
    def test_invalid_results(self):
        phase = (1, "phases", "drift")
        hashes = json.loads(REAL[OPEN])[0]["replay_sha256"]
        cases = [("not a list", lambda d: {"reports": d}), ("empty list", lambda d: d.clear()),
                 ("entry not an object", put(7, 1)), ("estimator missing", drop(2)),
                 ("estimator repeated", lambda d: d.append(d[0])), ("estimator unknown", put("raw_gps", 0, "estimator")),
                 ("estimator replaced by another", put("loose_ekf", 0, "estimator")),
                 ("threat of the other file", put("slow_drift", 0, "threat")),
                 ("phase missing", drop(1, "phases", "release")), ("phase extra", put({}, 1, "phases", "hover")),
                 ("phases not an object", put([1, 2, 3], 1, "phases")), ("phase not an object", put(5, *phase)),
                 ("cep90 negative", put(-0.5, *phase, "cep90")), ("anees negative", put(-1e-9, *phase, "anees")),
                 ("seed missing", drop(0, "seeds", 99)), ("seed an integer", put(5, 0, "seeds", 5)),
                 ("seeds out of order", lambda d: d[0]["seeds"].reverse()), ("seed extra", lambda d: d[0]["seeds"].append("100")),
                 ("hash missing", lambda d: [r["replay_sha256"].pop() for r in d] and None),
                 ("hashes differ for one estimator", put("0" * 64, 1, "replay_sha256", 4)),
                 ("hashes reordered for one estimator", lambda d: d[2]["replay_sha256"].reverse()),
                 ("hash repeated for all three", lambda d: [put(d[0]["replay_sha256"][1], i, "replay_sha256", 0)(d)
                                                            for i in (0, 1, 2)] and None)]
        for what, bad in (("uppercase", hashes[0].upper()), ("short", hashes[0][:-1]),
                          ("not hex", "g" * 64), ("a number", 7), ("with a newline", hashes[0] + "\n")):
            cases.append((f"hash {what} for all three", lambda d, bad=bad: [put(bad, i, "replay_sha256", 0)(d) for i in (0, 1, 2)]
                          and None))
        for key in ("sim_version", "weights_version"):
            cases += [(f"{key} {v!r}", put(v, 2, key)) for v in ("0.1.1", 0.1, None)]
        cases += [(f"runs {v!r}", put(v, 0, "runs")) for v in (99, "100", "@@100.0", True, None)]
        for keys in ((1, "score"), *((*phase, k) for k in ("cep50", "cep90", "anees", "outside_95"))):
            cases += [(f"{keys[-1]} {v!r}", put(v, *keys)) for v in
                      (True, "1.5", None, [1], "@@NaN", "@@Infinity", "@@-Infinity", "@@1e999", "@@1" + "0" * 400)]
            cases.append((f"{keys[-1]} missing", drop(*keys)))
        cases += [(f"{k} missing", drop(0, k)) for k in ("estimator", "threat", "runs", "phases", "sim_version",
                                                         "weights_version", "seeds", "replay_sha256")]
        for path in (OPEN, SLOW):
            other = {OPEN: "slow_drift", SLOW: "open_sky"}[path]
            for what, change in cases:
                change = put(other, 0, "threat") if what.startswith("threat of") else change
                with self.subTest(what, file=path):
                    self.refused(S.InvalidInput, edit(change, path), path.split("/")[-1])

    def test_invalid_bytes(self):
        for path in PINS:
            cases = [("missing", {k: v for k, v in REAL.items() if k != path}), ("None", {**REAL, path: None}),
                     ("empty", {**REAL, path: b""}), ("not UTF-8", {**REAL, path: REAL[path] + b"\xff\n"})]
            if path != WEIGHTS:
                cases += [("not JSON", {**REAL, path: REAL[path][:-20]}), ("text after", {**REAL, path: REAL[path] + b"]"}),
                          ("repeated key", raw(path, b'"runs": 100,', b'"runs": 100, "runs": 100,')),
                          ("repeated nested key", raw(path, b'"drift": {', b'"drift": {"anees": 3,'))]
            for what, files in cases:
                with self.subTest(what, file=path):
                    self.refused(S.InvalidInput, files, path.split("/")[-1])

    def test_invalid_weights(self):
        version, phases = b'version: "0.1.0"\n', b"{clean: 1.0, drift: 1.0, release: 1.0}"
        half, under = b"  half_score_m: 50.0\n", b"  k_underconfident: 0.2  # 100x too cautious  -> 0.40\n"
        cases = [("no colon", b"accuracy:\n", b"accuracy\n"), ("broken braces", phases, phases[:-1]),
                 ("version missing", version, b""), ("version changed", version, b'version: "0.2.0"\n'),
                 ("version a number", version, b"version: 0.1\n"), ("version repeated", version, version * 2),
                 ("key missing", half, b""), ("key missing too", under, b""), ("key extra", half, half + b"  bonus: 1.0\n"),
                 ("key repeated", half, half * 2), ("section extra", version, version + b"extra: 1.0\n"),
                 ("section missing", b"phases: " + phases, b""), ("phase missing", phases, b"{clean: 1.0, drift: 1.0}"),
                 ("phase extra", phases, b"{clean: 1.0, drift: 1.0, release: 1.0, hover: 1.0}"),
                 ("phase repeated", phases, b"{clean: 1.0, clean: 1.0, drift: 1.0, release: 1.0}"),
                 ("phase negative", b"drift: 1.0", b"drift: -1.0"), ("phase not a number", b"drift: 1.0", b"drift: x")]
        for value in (b"abc", b"", b"true", b"null", b"nan", b".nan", b"inf", b".inf", b"1e999", b"-50.0", b"[50.0]"):
            cases.append((f"half_score_m {value!r}", half, b"  half_score_m: " + value + b"\n"))
        cases += [(f"negative {k.decode()}", k, k.replace(b": ", b": -")) for k in
                  (b"weight: 0.4", b"weight: 0.6", b"k_overconfident: 0.6", b"k_underconfident: 0.2")]
        for what, old, new in cases:
            with self.subTest(what):
                self.refused(S.InvalidInput, raw(WEIGHTS, old, new), "weights.yaml")

    def test_not_reproduced(self):
        cases = [(f"{t}/{e} {what}", edit(lambda d, e=e, c=change, k=keys: put(
                     c, [r["estimator"] for r in d].index(e), *k)(d), p), (e,))
                 for t, p in zip(THREATS, (OPEN, SLOW)) for e in ESTIMATORS for what, keys, change in (
                     ("score +2e-9", ("score",), lambda x: x + 2e-9), ("score -0.01", ("score",), lambda x: x - 0.01),
                     ("cep90", ("phases", "drift", "cep90"), lambda x: x * 1.001),
                     ("anees", ("phases", "release", "anees"), lambda x: x * 1.001))]
        for key, old, new in (("accuracy", b"weight: 0.4", b"weight: 0.5"), ("consistency", b"weight: 0.6", b"weight: 0.5"),
                              ("half_score_m", b"half_score_m: 50.0", b"half_score_m: 50.1"),
                              ("k_overconfident", b"k_overconfident: 0.6", b"k_overconfident: 0.61"),
                              ("k_underconfident", b"k_underconfident: 0.2", b"k_underconfident: 0.21"),
                              *((p, f"{p}: 1.0".encode(), f"{p}: 2.0".encode()) for p in PHASES),
                              ("phases", b"clean: 1.0, drift: 1.0, release: 1.0", b"clean: 2.0, drift: 2.0, release: 2.0")):
            cases.append((f"weight {key}", raw(WEIGHTS, old, new), (key, *ESTIMATORS, *PHASES)))
        for what, files, names in cases:
            for pins in (False, True):  # with pins on this also shows that totals are checked before pins
                with self.subTest(what, pins=pins):
                    self.refused(S.NotReproduced, files, *names, pins=pins)

    def test_zero_divisors_are_refused_cleanly(self):
        for old, new in ((b"half_score_m: 50.0", b"half_score_m: 0"),
                         (b"clean: 1.0, drift: 1.0, release: 1.0", b"clean: 0, drift: 0, release: 0")):
            with self.subTest(new), self.assertRaises((S.InvalidInput, S.NotReproduced)):
                S.analyse(raw(WEIGHTS, old, new), pins=False)

    def test_validation_comes_before_totals(self):
        wrong, broken = edit(put(1.0, 0, "score")), edit(put(None, 2, "runs"), SLOW)
        self.refused(S.InvalidInput, {**wrong, SLOW: broken[SLOW]}, "slow_drift_0-99.json")
        self.refused(S.InvalidInput, {**wrong, WEIGHTS: b"version: 1\n"}, "weights.yaml")

    def test_pins(self):
        for path in PINS:
            with self.subTest(path):
                self.refused(S.InvalidInput, {**REAL, path: REAL[path] + b"\n"}, path.split("/")[-1], pins=True)
        self.refused(S.InvalidInput, edit(put(1.0, 0, "phases", "clean", "cep50")), "open_sky_0-99.json", pins=True)
        changed = {p: b + b"\n" for p, b in REAL.items()}
        report, rows = S.analyse(changed, pins=False)
        self.assertEqual(report.pop("inputs"), {p: hashlib.sha256(b).hexdigest() for p, b in changed.items()})
        self.assertEqual((report, rows), ({k: v for k, v in result("archived")[0].items() if k != "inputs"},
                                          result("archived")[1]))

    def test_tolerance_accepts_less_than_1e_9(self):
        report, _ = S.analyse(edit(put(lambda x: x + 5e-10, 0, "score")), pins=False)
        self.near(abs(report["official"]["totals"][0]["difference"]), 5e-10, 1e-12)


# ---- files -----------------------------------------------------------------------------------------------------------

def payload(page):
    """The embedded JSON as text and decoded, wherever the template puts it."""
    start = page.index('{"report":')
    data, end = json.JSONDecoder().raw_decode(page, start)
    return page[start:end], data


class Files(Case):
    def test_json(self):
        data = written()["report.json"]
        self.assertEqual(json.loads(data), json.loads(json.dumps(result("archived")[0], allow_nan=False)))
        escaped, plain = (json.dumps(result("archived")[0], indent=1, ensure_ascii=a) + "\n" for a in (True, False))
        self.assertEqual(data.decode(), plain if data.decode() == plain else escaped)

    def test_csv(self):
        text = written()["grid.csv"].decode()
        lines = text.split("\n")
        self.assertEqual((lines[0], len(lines), lines[-1], "\r" in text), (HEADER, 9407, "", False))
        rows = result("archived")[1]
        for line, r in zip(lines[1:], rows):
            s = r["setting"]
            weights = [format(x, "g") for x in (*(s[k] for k in KEYS[:5]), *s["phases"])]
            scores = [format(r["scores"][t][e], ".6f") for t in THREATS for e in ESTIMATORS]
            self.assertEqual(line, ",".join([str(r["index"]), *weights, str(int(GRID[r["index"]] == OFFICIAL)), *scores,
                                             *(r["order"][t] for t in THREATS), *(str(r["flags"][t]) for t in THREATS)]))
        table = list(csv.DictReader(io.StringIO(text)))
        self.assertEqual([i for i, r in enumerate(table) if r["official"] == "1"], [GRID.index(OFFICIAL)])
        want = truth("archived")["scores"]
        self.near([float(r[c]) for r in table for c in REPORTS],
                  [want[i][t][e] for i in range(9405) for t in THREATS for e in ESTIMATORS], 5.1e-7)

    def test_page_data(self):
        report, rows = result("archived")
        text, data = payload(written()["report.html"].decode())
        self.assertFalse(re.search(r"[<>&]|[^\x20-\x7e]", text))
        compact = json.dumps(data, separators=(",", ":"))
        self.assertEqual(text, re.sub("[<>&]", lambda m: "\\u%04x" % ord(m[0]), compact))
        self.assertEqual(set(data), {"report", "grid"})
        self.assertEqual(data["report"], json.loads(written()["report.json"]))
        grid = data["grid"]
        self.assertEqual((set(grid), set(grid["columns"])), ({"columns", "scores", "order", "flags"}, set(REPORTS)))
        want = {f"{t}/{e}": [round(r["scores"][t][e], 3) for r in rows] for t in THREATS for e in ESTIMATORS}
        self.assertEqual({k: grid["scores"][i] for k, i in grid["columns"].items()}, want)
        self.assertEqual(sorted(set(grid["columns"].values())), list(range(len(grid["scores"]))))
        self.assertEqual(len(grid["scores"]), len({tuple(x) for x in want.values()}))
        for t in THREATS:
            ids = [x["id"] for x in report["exploratory"][t]["orders"]]
            self.assertEqual([ids[i] for i in grid["order"][t]], [r["order"][t] for r in rows])
            self.assertEqual(grid["flags"][t], [r["flags"][t] for r in rows])

    def test_page_is_self_contained(self):
        page = written()["report.html"].decode()
        self.assertNotIn("__DATA__", page)
        self.assertEqual(set(re.findall(r"(?:https?|wss?|ftp)://[^\s\"'`<>)\\]*", page)) - {"http://www.w3.org/2000/svg"}, set())
        for word in ("@import", "fetch(", "XMLHttpRequest", "WebSocket", "EventSource", "sendBeacon", "import(",
                     "importScripts"):
            self.assertNotIn(word, page)
        found = []

        class Tags(HTMLParser):
            def handle_starttag(self, tag, attrs):
                found.extend((tag, k, v) for k, v in attrs if k in (
                    "src", "href", "xlink:href", "srcset", "action", "formaction", "poster", "data", "ping", "background"))
                found.extend([(tag, "", "")] if tag in ("link", "iframe", "object", "embed", "base") else [])

        Tags().feed(page)
        found += [("css", "url", v) for v in re.findall(r"url\(\s*[\"']?([^)]*)", page)]
        self.assertEqual([x for x in found if not (x[2] or "").startswith(("#", "data:"))], [])

    def test_data_cannot_close_the_script(self):
        report, rows = copy.deepcopy(result("archived")[0]), result("archived")[1]
        nasty = "</script><script>alert(1)</script><!-- & \u2028 \u00e9 __DATA__"
        report["limits"].append(nasty)
        page = S.outputs(report, rows)["report.html"].decode()
        self.assertEqual(payload(page)[1]["report"]["limits"][-1], nasty)
        for mark in ("</script", "<script", "<!--"):
            self.assertEqual(page.lower().count(mark), written()["report.html"].decode().lower().count(mark), mark)

    def test_template_is_checked(self):
        home = TMP / "template-test"
        home.mkdir()
        shutil.copyfile(TOOL, home / "sensitivity.py")
        module = load(home / "sensitivity.py")
        source, out = folder("template-source", REAL), TMP / "template-out"
        for what, text in (("missing", None), ("no placeholder", "<p></p>"), ("two", "<p>__DATA__ __DATA__</p>")):
            with self.subTest(what):
                if text is not None:
                    (home / "template.html").write_text(text)
                with self.assertRaises(module.InvalidInput):
                    module.outputs(*result("archived"))
        self.assertEqual(call(module, "--dir", source, "--out", out)[0], 1)
        self.assertFalse(out.exists())
        (home / "template.html").write_text("[__DATA__]")
        page = module.outputs(*result("archived"))["report.html"].decode()
        self.assertEqual(page.strip(), "[" + payload(written()["report.html"].decode())[0] + "]")


# ---- determinism and command line -------------------------------------------------------------------------------------

def call(module, *argv):
    """module.main(argv) in this process: exit code, stdout, stderr."""
    out, err = (io.TextIOWrapper(io.BytesIO(), "utf-8", newline="\n", write_through=True) for _ in "oe")
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = module.main([str(a) for a in argv])
        except SystemExit as stop:
            code = stop.code
    return code, out.buffer.getvalue().decode(), err.buffer.getvalue().decode()


def fake_repo(name, objects=None):
    """A repository made by hand that borrows the real one's objects, so the tool never touches the shared checkout."""
    root = TMP / name
    for sub in (".git/objects/info", ".git/refs/heads", "sub"):
        (root / sub).mkdir(parents=True)
    (root / ".git/HEAD").write_text("ref: refs/heads/main\n")
    if objects:
        (root / ".git/objects/info/alternates").write_text(f"{objects}\n")
    return root


def borrowed_repo(name):
    where = os.path.join(ARGS.repo, git("rev-parse", "--git-path", "objects").decode().strip())
    return fake_repo(name, os.path.realpath(where))


def tree(root):
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class CommandLine(Case):
    def test_same_bytes_everywhere(self):
        source = folder("same-source", REAL)
        runs = [("isolated", ["-I", "-S", "-B"], {}, ["--dir", str(source)]),
                ("seed 0", ["-S", "-B"], {"PYTHONHASHSEED": "0", "TZ": "Asia/Tokyo"}, ["--dir", "../../" + source.name]),
                ("seed 4242", ["-S", "-B"], {"PYTHONHASHSEED": "4242", "LC_ALL": "C"}, ["--dir", str(source)])]
        if ARGS.repo:
            repo = borrowed_repo("same-repo")
            folder("same-repo", {p: b"the working tree must not be read" for p in PINS})
            runs.append(("repository", ["-I", "-S", "-B"], {}, ["--repo", str(repo)]))
        started = []
        for i, (what, flags, env, where) in enumerate(runs):
            cwd = TMP / "same" / f"cwd{i}"
            cwd.mkdir(parents=True)
            (cwd / "out").mkdir() if i == 0 else None  # one existing folder, the others are created
            command = [sys.executable, *flags, str(TOOL), *where, "--out", "out"]
            started.append((what, cwd, subprocess.Popen(command, cwd=cwd, env={**os.environ, **env}, stdout=subprocess.PIPE,
                                                        stderr=subprocess.PIPE)))
        ended = [(what, cwd, p.communicate(timeout=120), p.returncode) for what, cwd, p in started]
        for what, cwd, (stdout, stderr), code in ended:
            with self.subTest(what):
                self.assertEqual((code, stderr), (0, b""))
                self.assertEqual(tree(cwd), {f"out/{k}": v for k, v in written().items()})
                self.assertEqual(stdout, ended[0][2][0])
        self.assertEqual(tree(source), REAL)
        summary = ended[0][2][0].decode()
        self.assertTrue(0 <= summary.lower().find("official") < summary.lower().find("exploratory"), summary[:300])
        plain = " ".join(summary.split())
        for sentence in result("archived")[0]["unsupported"]:
            plain = plain.replace(sentence, "")
        self.assertEqual(claims(plain), [])
        for name, data in (*written().items(), ("stdout", ended[0][2][0])):
            text = data.decode()
            for private in {str(HERE), str(TMP), str(pathlib.Path.home()), sys.executable, *filter(None, (ARGS.repo, ARGS.dir))}:
                self.assertFalse(len(private) > 3 and private in text, f"{name} contains {private}")
            self.assertIsNone(re.search(r"\b\d{4}-\d\d-\d\d\b|\b\d\d:\d\d:\d\d\b", text), name)

    def test_repeated_calls(self):
        report, rows = result("archived")
        before = copy.deepcopy((report, rows))
        again = S.analyse(dict(REAL))
        self.assertEqual(again, (report, rows))
        self.assertEqual(set(written()), {"report.json", "grid.csv", "report.html"})
        self.assertEqual(S.outputs(*again), written())
        self.assertEqual((report, rows), before)  # outputs leaves its arguments alone

    def test_success_without_out(self):
        source = folder("quiet-source", REAL)
        before = tree(TMP)
        code, stdout, stderr = call(S, "--dir", source)
        self.assertEqual((code, stderr, tree(TMP)), (0, "", before))
        for name in (*THREATS, *ESTIMATORS):
            self.assertIn(name, stdout)

    def failed(self, code, *argv, prefix="error: "):
        before = tree(TMP), sorted(TMP.rglob("*"))
        got, stdout, stderr = call(S, *argv)
        self.assertEqual((got, stdout), (code, ""), stderr)
        self.assertRegex(stderr, prefix)
        self.assertNotIn("Traceback", stderr)
        self.assertEqual((tree(TMP), sorted(TMP.rglob("*"))), before)

    def test_failures(self):
        out = TMP / "never"
        good = folder("fail-good", REAL)
        (TMP / "fail-file").write_text("a file, not a folder")
        cases = [("no such folder", 1, "--dir", TMP / "absent"), ("not a repository", 1, "--repo", good),
                 ("repository without the commit", 1, "--repo", fake_repo("fail-empty")),
                 ("missing file", 1, "--dir", folder("fail-missing", {p: REAL[p] for p in (WEIGHTS, OPEN)})),
                 ("invalid file", 1, "--dir", folder("fail-invalid", edit(put(None, 0, "score")))),
                 ("pin", 1, "--dir", folder("fail-pin", {**REAL, SLOW: REAL[SLOW] + b" "})),
                 ("edited score", 2, "--dir", folder("fail-score", edit(put(99.0, 0, "score")))),
                 ("edited weight", 2, "--dir", folder("fail-weight", raw(WEIGHTS, b"weight: 0.4", b"weight: 0.3")))]
        for what, code, *argv in cases:
            with self.subTest(what):
                self.failed(code, *argv, "--out", out, prefix=r"\Aerror: ")
        with self.subTest("output path is a file"):
            self.failed(1, "--dir", good, "--out", TMP / "fail-file", prefix=r"\Aerror: ")
        for what, argv in (("no source", []), ("two sources", ["--dir", good, "--repo", good]), ("unknown", ["--what"])):
            with self.subTest(what):
                self.failed(2, *argv, "--out", out)

    def test_refuses_to_write_into_the_source(self):
        source = folder("inside-source", REAL)
        (TMP / "inside-link").symlink_to(source, target_is_directory=True)
        cases = [("--dir", source, x) for x in (source, source / "out", source / "a" / "b", TMP / "x" / ".." / source.name / "o",
                                                TMP / "inside-link" / "out")] + [("--dir", TMP / "inside-link", source / "out")]
        if ARGS.repo:
            repo = borrowed_repo("inside-repo")
            cases += [("--repo", repo, repo / "out"), ("--repo", repo, repo / ".git" / "out"),
                      ("--repo", repo / "sub", repo / "out")]
        for flag, where, out in cases:
            with self.subTest(source=where.name, out=str(out.relative_to(TMP))):
                self.failed(1, flag, where, "--out", out, prefix=r"\Aerror: ")

    def test_inherited_git_dir_is_ignored(self):
        """Git hooks set GIT_DIR. It must not replace the repository named on the command line."""
        if not ARGS.repo:
            self.skipTest("needs --repo")
        env = {**os.environ, "GIT_DIR": str(fake_repo("env-other") / ".git")}
        done = subprocess.run([sys.executable, "-I", "-S", "-B", str(TOOL), "--repo", str(borrowed_repo("env-repo"))],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual((done.returncode, done.stderr), (0, b""))

    def test_exit_status_of_the_process(self):
        bad = {1: edit(put(None, 0, "score")), 2: edit(put(99.0, 0, "score"))}
        for code, files in bad.items():
            done = subprocess.run([sys.executable, "-I", "-S", "-B", str(TOOL), "--dir", str(folder(f"exit-{code}", files))],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual((done.returncode, done.stdout, done.stderr[:7]), (code, b"", b"error: "))


class Source(Case):
    def test_standard_library_only_and_portable(self):
        text = TOOL.read_text(encoding="utf-8")
        names = set()
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Import):
                names |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0, "relative import")
                names.add(node.module.split(".")[0])
        library = pathlib.Path(os.__file__).resolve().parent
        for name in sorted(names):
            spec = importlib.util.find_spec(name)
            self.assertIsNotNone(spec, name)
            inside = spec.origin in ("built-in", "frozen") or library in pathlib.Path(spec.origin).resolve().parents
            self.assertTrue(inside and "site-packages" not in str(spec.origin), f"{name} from {spec.origin}")
        self.assertEqual(names & {"socket", "ssl", "http", "urllib", "ftplib", "smtplib", "requests", "deadreckon"}, set())
        for path in (r"/Users/", r"/home/", r"/private/", r"/tmp/", r"/opt/", r"[A-Za-z]:\\\\", re.escape(str(HERE))):
            self.assertIsNone(re.search(path, text), path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0], allow_abbrev=False, add_help=False)
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--repo", help="Git repository that has the pinned commit")
    where.add_argument("--dir", help="folder holding the three input files")
    ARGS, rest = parser.parse_known_args()
    for option in ("repo", "dir"):
        if getattr(ARGS, option):
            setattr(ARGS, option, os.path.abspath(getattr(ARGS, option)))
    unittest.main(argv=[sys.argv[0], *rest])
