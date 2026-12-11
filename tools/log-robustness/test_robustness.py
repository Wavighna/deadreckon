"""Independent tests for robustness.py, written from METHOD.md and the published figures only.

Expected values are worked out by hand in the comments or by the brute-force oracles
below, which share no code with the module.

Run from any folder: python3 test_robustness.py
"""
import contextlib
import copy
import io
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from collections import Counter
from fractions import Fraction
from itertools import product
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import robustness  # noqa: E402

DATA = robustness.DATA
COMPARISON = json.loads((DATA / "flight-comparison.json").read_text())
SOURCES = json.loads((DATA / "flight-sources.json").read_text())
CLEAN = robustness.analyse(copy.deepcopy(COMPARISON), copy.deepcopy(SOURCES))

# A, B, C and D are the recordings in the order of flight-comparison.json.
IDS = A, B, C, D = ["88a2456e", "c691c7f9", "e2a04d76", "f9399258"]
FILTERS = {"default": "as_shipped", "retuned": "retuned"}
POOLED = {"default": "as shipped", "retuned": "with PX4's noise settings"}
HORIZONS = ["5", "10", "20", "30"]


# ---- Oracles: exact arithmetic, one ordered draw at a time ----

def oracle_quantile(values, fraction):
    values = sorted(values)
    position = Fraction(str(fraction)) * (len(values) - 1)
    below = int(position)
    above = min(below + 1, len(values) - 1)
    return values[below] + (values[above] - values[below]) * (position - below)


def oracle_draws(n):
    """{counts tuple: number of ordered draws} from every one of the n**n draws."""
    return Counter(tuple(draw.count(i) for i in range(n)) for draw in product(range(n), repeat=n))


def published_medians(name, group, horizon):
    """{id: exact published median} for the recordings with windows in the group."""
    found = {}
    for key, entry in zip(IDS, COMPARISON["logs"]):
        block = entry[FILTERS[name]]
        block = block if group == "all" else block["accepted_at_start"]
        if horizon in block["after"]:
            found[key] = Fraction(str(block["after"][horizon]["median_m"]))
    return found


def groups():
    """Every (filter, group, horizon) that has windows. The default filter has none accepted."""
    for name, group in (("default", "all"), ("retuned", "all"), ("retuned", "accepted")):
        for horizon in HORIZONS:
            yield name, group, horizon


def analyse_with(*edits):
    """Analyse a deep copy after edits of (file, path..., value). A callable value maps old to new."""
    files = {"comparison": copy.deepcopy(COMPARISON), "sources": copy.deepcopy(SOURCES)}
    for *path, last, value in edits:
        target = files
        for step in path:
            target = target[step]
        target[last] = value(target[last]) if callable(value) else value
    return robustness.analyse(files["comparison"], files["sources"])


def log(index, *path):
    return ("comparison", "logs", index) + path


def real(name, *path):
    return ("comparison", "real", POOLED[name]) + path


def flags(result, kind):
    return {(str(f["where"]), str(f["detail"])) for f in result["flags"] if f["kind"] == kind}


def changed_flags(result, kind):
    """(flags the clean data does not have, clean flags that are gone)"""
    return flags(result, kind) - flags(CLEAN, kind), flags(CLEAN, kind) - flags(result, kind)


class Case(unittest.TestCase):
    def assertRate(self, got, exact):
        self.assertLessEqual(abs(got - float(exact)), 5.1e-7, (got, float(exact)))

    def assertMetres(self, got, exact):
        """Within half a centimetre, so either way of rounding an exact tie passes."""
        self.assertLessEqual(abs(got - float(exact)), 0.005 + 1e-9, (got, float(exact)))

    def assertInside(self, value, bounds, slack=1e-9):
        low, high = bounds
        self.assertTrue(low - slack <= value <= high + slack, (float(value), bounds))


class HandCalculations(Case):
    def test_units_and_shares(self):
        self.assertEqual(CLEAN["units"], {"all": {"recordings": 4, "windows": 12},
                                          "accepted": {"recordings": 3, "windows": 10}})
        self.assertEqual([r["id"] for r in CLEAN["recordings"]], IDS)
        self.assertEqual([r["windows"] for r in CLEAN["recordings"]], [5, 3, 2, 2])
        self.assertEqual([r["accepted_windows"] for r in CLEAN["recordings"]], [5, 3, 0, 2])
        # Offered fixes, not the log's own count, which is one higher in every recording.
        self.assertEqual([r["fixes"] for r in CLEAN["recordings"]], [2576, 994, 837, 899])
        self.assertRate(CLEAN["recordings"][0]["fix_share"], 0.485488)     # 2576 / 5306
        self.assertRate(CLEAN["recordings"][0]["window_share"], 0.416667)  # 5 / 12
        for part in ("leave_one_out", "resampling"):  # no accepted window under the default filter
            self.assertEqual(set(CLEAN[part]["distance"]["default"]), {"all"})

    def test_leave_one_out_rejection(self):
        expected = {
            # Refused of offered: A 2573/2576, B 957/994, C 813/837, D 846/899.
            # Single rates: 0.998835, 0.962777, 0.971326, 0.941046.
            "default": {None: (5189, 5306, 0.977949, 0.968496),  # 3.873984 / 4
                        A: (2616, 2730, 0.958242, 0.958383),     # 5189 - 2573, 5306 - 2576; 2.875149 / 3
                        B: (4232, 4312, 0.981447, 0.970402),     # 5189 - 957,  5306 - 994;  2.911207 / 3
                        C: (4376, 4469, 0.979190, 0.967553),     # 5189 - 813,  5306 - 837;  2.902658 / 3
                        D: (4343, 4407, 0.985478, 0.977646)},    # 5189 - 846,  5306 - 899;  2.932938 / 3
            # Refused of offered: A 6/2576, B 83/994, C 781/837, D 0/899.
            # Single rates: 0.002329, 0.083501, 0.933094, 0.
            "retuned": {None: (870, 5306, 0.163965, 0.254731),   # 1.018924 / 4
                        A: (864, 2730, 0.316484, 0.338865),      # 870 - 6;   1.016595 / 3
                        B: (787, 4312, 0.182514, 0.311808),      # 870 - 83;  0.935423 / 3
                        C: (89, 4469, 0.019915, 0.028610),       # 870 - 781; 0.085830 / 3
                        D: (870, 4407, 0.197413, 0.339642)}}     # 870 - 0;   1.018924 / 3
        for name, rows in expected.items():
            block = CLEAN["leave_one_out"]["rejection"][name]
            self.assertEqual(set(block["without"]), set(IDS))
            for left_out, (refused, fixes, pooled, mean) in rows.items():
                with self.subTest(filter=name, left_out=left_out):
                    got = block["without"][left_out] if left_out else block["all"]
                    self.assertEqual((got["refused"], got["fixes"]), (refused, fixes))
                    self.assertAlmostEqual(got["pooled_rate"], pooled, delta=1.1e-6)
                    self.assertAlmostEqual(got["mean_rate"], mean, delta=1.1e-6)

    def test_leave_one_out_median_of_recording_medians_at_30_s(self):
        expected = {
            # A 25.54, B 25.08, C 12302.08, D 7.23. All four: (25.08 + 25.54) / 2.
            # Any three: the middle one.
            ("retuned", "all"): (25.31, {A: 25.08, B: 25.54, C: 25.08, D: 25.54}),
            # A 25.54, B 25.08, D 7.23. Any two: their average, so
            # (25.08 + 7.23) / 2, (25.54 + 7.23) / 2 and (25.54 + 25.08) / 2.
            ("retuned", "accepted"): (25.08, {A: 16.155, B: 16.385, D: 25.31}),
            # A 11633.49, B 1991.71, C 4732.68, D 7346.53. All four: (4732.68 + 7346.53) / 2.
            ("default", "all"): (6039.605, {A: 4732.68, B: 7346.53, C: 7346.53, D: 4732.68})}
        for (name, group), (everyone, without) in expected.items():
            got = CLEAN["leave_one_out"]["distance"][name][group]["30"]["recording_median_m"]
            self.assertMetres(got["all"], everyone)
            for left_out, value in without.items():
                with self.subTest(filter=name, group=group, left_out=left_out):
                    self.assertMetres(got["without"][left_out], value)
        block = CLEAN["leave_one_out"]["distance"]["retuned"]
        self.assertEqual(block["all"]["30"]["recording_range_m"], [7.23, 12302.08])
        self.assertEqual(block["accepted"]["30"]["recording_range_m"], [7.23, 25.54])
        self.assertEqual(block["accepted"]["30"]["recordings"], [A, B, D])
        self.assertEqual(block["accepted"]["30"]["published_pooled_median_m"], 20.11)

    def test_resampling_weights(self):
        draws = CLEAN["resampling"]["rejection"]["retuned"]["draws"]
        ways = lambda wanted: sum(d["ways"] for d in draws if wanted(d["counts"]))  # noqa: E731
        self.assertEqual(ways(lambda c: True), 256)                           # 4^4
        for key in IDS:
            self.assertEqual(ways(lambda c: c.get(key, 0) == 0), 81)          # 3^4
            self.assertEqual(ways(lambda c: c.get(key, 0) == 4), 1)
        self.assertEqual(ways(lambda c: all(c.get(k, 0) == 1 for k in IDS)), 24)  # 4!

    def test_distribution_of_median_of_three_draws(self):
        # 27 outcomes. The median is the smallest value when it is drawn at least twice:
        # 3 places x 2 other values + 1 = 7. The largest likewise 7. The middle: 27 - 14 = 13.
        block = CLEAN["resampling"]["distance"]["retuned"]["accepted"]["30"]
        self.assertEqual(block["outcomes"], 27)
        self.assertEqual([(row["value_m"], row["ways"]) for row in block["recording_median_distribution"]],
                         [(7.23, 7), (25.08, 13), (25.54, 7)])

    def test_range_coverage(self):
        # 1 - 2/2^n
        for n, expected in ((1, Fraction(0)), (2, Fraction(1, 2)), (3, Fraction(3, 4)), (4, Fraction(7, 8)),
                            (5, Fraction(15, 16)), (6, Fraction(31, 32))):
            self.assertEqual(robustness.range_coverage(n), expected)
        small = CLEAN["small_sample"]
        self.assertEqual(small["recordings_needed_for_95_percent"], 6)  # 15/16 = 0.9375, 31/32 = 0.96875
        self.assertRate(small["all"]["coverage_by_recordings"], 0.875)
        self.assertRate(small["accepted"]["coverage_by_recordings"], 0.75)
        self.assertRate(small["all"]["coverage_if_windows_were_independent"], 1 - 2 / 4096)
        self.assertRate(small["accepted"]["coverage_if_windows_were_independent"], 1 - 2 / 1024)

    def test_sign_test(self):
        cases = {(0, 0): Fraction(1), (4, 4): Fraction(1, 8), (0, 4): Fraction(1, 8),  # 2 x 1/16
                 (3, 4): Fraction(5, 8), (1, 4): Fraction(5, 8),                        # 2 x (4 + 1)/16
                 (2, 4): Fraction(1),                                                    # 2 x 11/16, capped
                 (3, 3): Fraction(1, 4), (6, 6): Fraction(1, 32)}
        for (k, n), expected in cases.items():
            self.assertEqual(robustness.sign_test(k, n), expected, (k, n))
        # Rejection falls in all four recordings.
        rejection = CLEAN["paired"]["rejection"]
        self.assertEqual((rejection["lower_after_retuning"], rejection["of"]), (4, 4))
        self.assertRate(rejection["p_two_sided"], 0.125)
        # Medians fall in A, B and D and rise in C: at 30 s from 4732.68 to 12302.08.
        for horizon in HORIZONS:
            row = CLEAN["paired"]["distance"][horizon]
            self.assertEqual((row["lower_after_retuning"], row["of"], row["higher"]), (3, 4, [C]))
            self.assertRate(row["p_two_sided"], 0.625)

    def test_all_inside_lower_limit(self):
        # ln 0.025 = -3.688879. exp(-0.3688879) = 0.691503, exp(-1.229626) = 0.292402.
        self.assertAlmostEqual(robustness.all_inside_lower(1), 0.025, places=12)
        self.assertAlmostEqual(robustness.all_inside_lower(10), 0.691503, places=6)
        self.assertAlmostEqual(robustness.all_inside_lower(3), 0.292402, places=6)
        got = CLEAN["small_sample"]["all_inside_radius"]
        self.assertEqual(got["seconds"], 30)
        self.assertEqual((got["windows"]["inside"], got["windows"]["of"]), (10, 10))
        self.assertEqual((got["recordings"]["inside"], got["recordings"]["of"]), (3, 3))
        self.assertAlmostEqual(got["windows"]["lower"], 0.691503, delta=1.1e-6)
        self.assertAlmostEqual(got["recordings"]["lower"], 0.292402, delta=1.1e-6)

    def test_one_window_outside_removes_both_lower_limits(self):
        # 2 of 3 windows is published as 0.667, 9 of 10 as 0.9 and 11 of 12 as 0.917: all whole counts.
        result = analyse_with(log(1, "retuned", "after", "30", "inside_claim", 0.667),
                              log(1, "retuned", "accepted_at_start", "after", "30", "inside_claim", 0.667),
                              real("retuned", "after", "30", "inside_claim", 0.917),
                              real("retuned", "accepted_at_start", "after", "30", "inside_claim", 0.9))
        self.assertEqual(flags(result, "inconsistent"), set())
        got = result["small_sample"]["all_inside_radius"]
        self.assertEqual(got["windows"], {"inside": 9, "of": 10, "lower": None})
        self.assertEqual(got["recordings"], {"inside": 2, "of": 3, "lower": None})


class BruteForce(Case):
    def test_quantile(self):
        self.assertAlmostEqual(robustness.quantile([4, 1, 3, 2], 0.5), 2.5)
        self.assertAlmostEqual(robustness.quantile([30, 10, 20], 0.9), 28)  # rank 1.8: 20 + 0.8 x 10
        rng = random.Random(1)
        for size in range(1, 13):
            values = [rng.uniform(0, 100) for _ in range(size)]
            for fraction in (0, 0.1, 0.5, 0.9, 1):
                got = robustness.quantile(values, fraction)
                self.assertAlmostEqual(got, oracle_quantile(values, fraction), places=9)

    def test_resamples(self):
        for n in range(1, 6):
            got = [(tuple(counts), ways) for counts, ways in robustness.resamples(n)]
            self.assertEqual(len(got), len(dict(got)), "a multiset is listed twice")
            self.assertEqual(dict(got), dict(oracle_draws(n)))

    def test_rejection_for_every_draw(self):
        for name, key in FILTERS.items():
            counts = [(entry[key]["fixes_refused"], entry[key]["fixes"]) for entry in COMPARISON["logs"]]
            block = CLEAN["resampling"]["rejection"][name]
            got = {tuple(d["counts"].get(k, 0) for k in IDS): d for d in block["draws"]}
            self.assertEqual(block["outcomes"], 256)
            self.assertEqual({drawn: d["ways"] for drawn, d in got.items()}, dict(oracle_draws(4)))
            for drawn, row in got.items():
                picked = [pair for pair, copies in zip(counts, drawn) for _ in range(copies)]
                self.assertRate(row["pooled_rate"], Fraction(sum(r for r, _ in picked), sum(f for _, f in picked)))
                self.assertRate(row["mean_rate"], sum(Fraction(r, f) for r, f in picked) / 4)

    def test_recording_median_for_every_draw(self):
        for name, group, horizon in groups():
            with self.subTest(filter=name, group=group, horizon=horizon):
                medians = published_medians(name, group, horizon)
                block = CLEAN["resampling"]["distance"][name][group][horizon]
                expected, distribution = oracle_draws(len(medians)), Counter()
                got = {tuple(d["counts"].get(k, 0) for k in medians): d for d in block["draws"]}
                self.assertEqual({drawn: d["ways"] for drawn, d in got.items()}, dict(expected))
                self.assertEqual(block["outcomes"], len(medians) ** len(medians))
                for drawn, ways in expected.items():
                    picked = [m for m, copies in zip(medians.values(), drawn) for _ in range(copies)]
                    value = oracle_quantile(picked, 0.5)
                    distribution[value] += ways
                    self.assertMetres(got[drawn]["recording_median_m"], value)
                rows = block["recording_median_distribution"]
                self.assertEqual([r["ways"] for r in rows], [distribution[v] for v in sorted(distribution)])
                for row, value in zip(rows, sorted(distribution)):
                    self.assertMetres(row["value_m"], value)
                got = CLEAN["leave_one_out"]["distance"][name][group][horizon]["recording_median_m"]
                for key in medians:
                    rest = [value for other, value in medians.items() if other != key]
                    self.assertMetres(got["without"][key], oracle_quantile(rest, 0.5))


def invent(rng, sizes):
    """Made-up window distances, spread over a few orders of magnitude so the pooled order varies."""
    return {key: sorted(rng.lognormvariate(3, 1) * rng.choice([1, 1, 1, 100]) for _ in range(size))
            for key, size in sizes.items()}


def pool(windows, copies=None):
    return [v for key, values in windows.items() for v in values * (1 if copies is None else copies.get(key, 0))]


def publish(values):
    return {"median_m": round(oracle_quantile(values, 0.5), 2), "p90_m": round(oracle_quantile(values, 0.9), 2)}


def facts_for(blocks):
    """rank_bounds facts from [(ids, published figures)]."""
    return [(ids, f, block[k]) for ids, block in blocks for f, k in ((0.5, "median_m"), (0.9, "p90_m"))]


class ConditionalBounds(Case):
    def test_two_and_three_windows_by_hand(self):
        # Two windows, median 10 and p90 14: 10 -/+ 4/0.8 = 5 and 15.
        # Three windows, median 10 and p90 14: the largest is (14 - 0.2 x 10)/0.8 = 15.
        got = robustness.rank_bounds({"a": 2, "b": 3}, facts_for(
            [(("a",), {"median_m": 10.0, "p90_m": 14.0}), (("b",), {"median_m": 10.0, "p90_m": 14.0})]))
        for bounds, exact in ((got["a"][0], 5), (got["a"][1], 15), (got["b"][1], 10), (got["b"][2], 15)):
            self.assertInside(exact, bounds)
            self.assertLess(bounds[1] - bounds[0], 0.06)  # rounding alone gives at most about 0.035
        self.assertLessEqual(got["b"][0][1], 10.03)  # the smallest of three is only bounded by the median
        unbounded = robustness.rank_bounds({"a": 3}, [(("a",), 0.5, 10.0)])
        self.assertEqual(unbounded["a"][2][1], math.inf)

    def test_impossible_summaries(self):
        low = {"median_m": 1.0, "p90_m": 1.5}
        for name, sizes, facts in (
                ("90th percentile below the median", {"a": 2}, [(("a",), 0.5, 10.0), (("a",), 0.9, 5.0)]),
                ("pooled median above every window", {"a": 2, "b": 2},
                 facts_for([(("a",), low), (("b",), low)]) + [(("a", "b"), 0.5, 50.0)])):
            with self.subTest(name), self.assertRaises(robustness.Impossible):
                robustness.rank_bounds(sizes, facts)

    def test_every_invented_rank_is_inside_its_bounds(self):
        rng, sizes = random.Random(20), {"a": 5, "b": 3, "c": 2, "d": 2}
        for trial in range(60):
            windows = invent(rng, sizes)
            blocks = [((key,), publish(values)) for key, values in windows.items()]
            if trial % 2:  # with and without the pooled figures
                blocks.append((tuple(sizes), publish(pool(windows))))
            got = robustness.rank_bounds(sizes, facts_for(blocks))
            for key, values in windows.items():
                self.assertEqual(len(got[key]), len(values))
                for value, bounds in zip(values, got[key]):
                    self.assertInside(value, bounds)

    def test_invented_pooled_medians_are_inside_the_published_bounds(self):
        rng = random.Random(21)
        for _ in range(6):
            files, truth = copy.deepcopy(COMPARISON), {}
            for name, key in FILTERS.items():
                for horizon in HORIZONS:
                    windows = invent(rng, dict(zip(IDS, (5, 3, 2, 2))))
                    accepted = {k: v for k, v in windows.items() if k != C} if name == "retuned" else {}
                    for group, chosen in (("all", windows), ("accepted", accepted)):
                        if not chosen:
                            continue
                        truth[name, group, horizon] = chosen
                        blocks = [(files["real"][POOLED[name]], pool(chosen))]
                        blocks += [(files["logs"][IDS.index(k)][key], values) for k, values in chosen.items()]
                        for block, values in blocks:
                            block = block if group == "all" else block["accepted_at_start"]
                            block["after"][horizon].update(publish(values))
            result = robustness.analyse(files, copy.deepcopy(SOURCES))
            self.assertEqual(flags(result, "inconsistent"), set(), "a possible summary was called inconsistent")
            for (name, group, horizon), windows in truth.items():
                bounds = result["leave_one_out"]["distance"][name][group][horizon]["pooled_window_median_bounds_m"]
                for key in windows:
                    rest = pool({k: v for k, v in windows.items() if k != key})
                    self.assertInside(oracle_quantile(rest, 0.5), bounds[key])
                for row in result["resampling"]["distance"][name][group][horizon]["draws"]:
                    self.assertInside(oracle_quantile(pool(windows, row["counts"]), 0.5),
                                      row["pooled_window_median_bounds_m"])

    def test_real_pooled_median_of_ten_falls_between_two_ranks(self):
        # Five accepted values are at least 25.08 (A ranks 3 to 5, B ranks 2 and 3), so the 6th smallest
        # is 25.08 and the 5th must be 2 x 20.11 - 25.08 = 15.14. No window needs to be at 20.11.
        blocks = [((key,), COMPARISON["logs"][IDS.index(key)]["retuned"]["accepted_at_start"]["after"]["30"])
                  for key in (A, B, D)]
        blocks.append(((A, B, D), COMPARISON["real"][POOLED["retuned"]]["accepted_at_start"]["after"]["30"]))
        bounds = robustness.rank_bounds({A: 5, B: 3, D: 2}, facts_for(blocks))
        ranks = [pair for rows in bounds.values() for pair in rows]
        lows, highs = sorted(low for low, _ in ranks), sorted(high for _, high in ranks)
        self.assertInside(15.14, (lows[4], highs[4]), 0.015)
        self.assertInside(25.08, (lows[5], highs[5]), 0.005)
        self.assertInside(20.11, ((lows[4] + lows[5]) / 2, (highs[4] + highs[5]) / 2), 0.005)

    def test_real_leave_one_out_bounds(self):
        block = CLEAN["leave_one_out"]["distance"]["retuned"]
        # Leaving C out of all twelve windows leaves the ten accepted ones, whose median is published.
        for horizon, median in (("5", 0.46), ("10", 1.74), ("20", 8.75), ("30", 20.11)):
            self.assertInside(median, block["all"][horizon]["pooled_window_median_bounds_m"][C], 0.005)
        bounds = block["accepted"]["30"]["pooled_window_median_bounds_m"]
        # Without A or B the median is the larger of D's 13.255 and a value of at most 15.14 that is not fixed.
        for key in (A, B):
            self.assertInside(13.26, bounds[key], 0.01)
            self.assertInside(15.14, bounds[key], 0.02)
        self.assertInside(25.31, bounds[D], 0.005)  # the 4th and 5th of eight are 25.08 and 25.54


class Flags(Case):
    def test_clean_data_is_consistent(self):
        self.assertEqual(flags(CLEAN, "inconsistent"), set())
        self.assertIs(CLEAN["source"]["pinned"], True)
        self.assertLessEqual({f["kind"] for f in CLEAN["flags"]}, {"missing", "inconsistent", "caution"})

    def test_each_inconsistency_is_flagged(self):
        accepted = ("accepted_at_start", "after", "30")
        faults = {
            "recording rate": [log(1, "retuned", "good_fixes_refused", 0.0837)],        # 83/994 = 0.0835
            "pooled rate": [real("retuned", "good_fixes_refused", 0.1642)],             # 870/5306 = 0.1640
            "pooled windows": [real("default", "windows", 13)],
            "pooled fixes": [real("retuned", "fixes", 5300),                            # 870/5300 = 0.1642
                             real("retuned", "good_fixes_refused", 0.1642)],
            "pooled refused": [real("retuned", "fixes_refused", 880),                   # 880/5306 = 0.1658
                               real("retuned", "good_fixes_refused", 0.1658)],
            "pooled already rejecting": [real("retuned", "already_coasting", 3)],
            "windows_per_log order": [real("retuned", "windows_per_log", [3, 5, 2, 2])],
            "accepted windows": [log(2, "retuned", "already_coasting", 1),              # 0 accepted, not 2 - 1
                                 real("retuned", "already_coasting", 1)],               # 0 + 0 + 1 + 0 still adds up
            "recording inside fraction": [log(0, "retuned", "after", "30", "inside_claim", 0.5)],  # 2.5 of 5
            "pooled inside fraction": [real("retuned", "after", "30", "inside_claim", 0.95)],      # 11.4 of 12
            "median above 90th percentile": [log(1, "retuned", "after", "30", "p90_m", 20.0)],     # median 25.08
            "pooled median, all": [real("retuned", "after", "30", "median_m", 40.0)],              # at most 25.54
            "pooled median, accepted": [real("retuned", *accepted, "median_m", 30.0)],             # at most 25.54
            "pooled 90th percentile": [real("retuned", *accepted, "p90_m", 60.0)],                 # at most 45.6
            "analysed recording not listed as included": [("sources", "logs", 2, "status", "not analysed")],
            "listed recording not analysed": [("sources", "logs", 0, "status", "included")],
            "different hash": [log(0, "sha256", "0" * 64)],
            "listed twice": [("sources", "logs", lambda logs: logs + [copy.deepcopy(logs[2])])],
            "analysed twice": [("comparison", "logs", lambda logs: logs + [copy.deepcopy(logs[3])])]}
        for name, edits in faults.items():
            with self.subTest(name):
                self.assertTrue(flags(analyse_with(*edits), "inconsistent"))

    def test_unpinned_input_is_inconsistent(self):
        result = robustness.analyse(copy.deepcopy(COMPARISON), copy.deepcopy(SOURCES), pinned=False)
        self.assertIs(result["source"]["pinned"], False)
        self.assertEqual(len(flags(result, "inconsistent")), 1)

    def test_known_gaps_are_flagged_missing(self):
        text = [" ".join(flag) for flag in flags(CLEAN, "missing")]
        mentions = lambda *words: any(all(w in line for w in words) for line in text)  # noqa: E731
        self.assertTrue(mentions("missing vehicle_gps_position"))
        self.assertTrue(mentions("exceeded 70000000 byte per-file limit"))
        self.assertTrue(mentions("row"), "no flag says that window rows are unpublished")
        self.assertTrue(mentions(C), "C has no accepted window")
        self.assertTrue(mentions(D), "D has (180.0 - 90)/30 = 3 slots but 2 windows")

    def test_missing_flags_follow_the_data(self):
        no_excluded = analyse_with(("sources", "logs", lambda logs: [e for e in logs if e["status"] == "included"]))
        self.assertTrue(changed_flags(no_excluded, "missing")[1])
        full = analyse_with(log(3, "seconds", 179.9))                      # 2.997 slots, 2 windows
        self.assertTrue(changed_flags(full, "missing")[1])
        short = analyse_with(log(0, "seconds", 271.0))                     # 6.03 slots, 5 windows
        self.assertTrue(any(A in " ".join(f) for f in changed_flags(short, "missing")[0]))
        empty = analyse_with(log(3, "retuned", "already_coasting", 2), log(3, "retuned", "accepted_at_start",
                             {"windows": 0, "windows_per_log": [0], "after": {}}))
        self.assertTrue(any(D in " ".join(f) for f in changed_flags(empty, "missing")[0]))
        self.assertEqual(empty["leave_one_out"]["distance"]["retuned"]["accepted"]["30"]["recordings"], [A, B])

    def test_missing_distance_only_affects_what_needs_it(self):
        path = ("retuned", "after", "30")
        without = lambda key: lambda block: {k: v for k, v in block.items() if k != key}  # noqa: E731
        for name, edit in (("removed", log(1, *path, without("median_m"))), ("null", log(1, *path, "median_m", None)),
                           ("no horizon", log(1, "retuned", "after", without("30")))):
            with self.subTest(name):
                result = analyse_with(edit)
                self.assertTrue(any(B in " ".join(f) for f in changed_flags(result, "missing")[0]))
                json.dumps(result, allow_nan=False)
                left_out = result["leave_one_out"]["distance"]["retuned"]["all"]["30"]
                self.assertIsNone(left_out["recording_median_m"]["all"])
                self.assertIsNone(left_out["recording_range_m"])
                for key in (A, C, D):
                    self.assertIsNone(left_out["recording_median_m"]["without"][key])
                self.assertEqual(left_out["recording_median_m"]["without"][B], 25.54)  # needs only A, C and D
                drawn = result["resampling"]["distance"]["retuned"]["all"]["30"]
                self.assertIsNone(drawn["recording_median_distribution"])
                for row in drawn["draws"]:
                    self.assertEqual(row["recording_median_m"] is None, row["counts"].get(B, 0) > 0)
                self.assertIsNone(result["paired"]["distance"]["30"]["p_two_sided"])
                for part in ("leave_one_out", "resampling"):
                    self.assertEqual(result[part]["rejection"], CLEAN[part]["rejection"])
                    self.assertEqual(result[part]["distance"]["default"], CLEAN[part]["distance"]["default"])
                    for horizon in ("5", "10", "20"):
                        self.assertEqual(result[part]["distance"]["retuned"]["all"][horizon],
                                         CLEAN[part]["distance"]["retuned"]["all"][horizon])
                self.assertEqual(result["small_sample"], CLEAN["small_sample"])
                self.assertEqual(result["paired"]["distance"]["20"], CLEAN["paired"]["distance"]["20"])

    def test_cautions_follow_the_data(self):
        self.assertGreaterEqual(len(flags(CLEAN, "caution")), 3)
        swapped = lambda logs: logs[:7] + [logs[9], logs[8], logs[7]]  # noqa: E731
        balanced = [log(0, f, k, v) for f in FILTERS.values() for k, v in (("fixes", 1000), ("fixes_refused", 0))]
        for name, edits in {"dominant recording": balanced,                    # 1000/3730 = 27%
                            "shared firmware": [log(3, "software", "f" * 40)],
                            "different order": [("sources", "logs", swapped)]}.items():
            with self.subTest(name):
                result = analyse_with(*edits)
                new, lost = changed_flags(result, "caution")
                self.assertEqual((len(new), len(lost)), (0, 1))

    def test_unusable_structure_and_untouched_input(self):
        for bad in ({}, {"logs": []}, {"logs": {}}):
            with self.assertRaises(robustness.InputError):
                robustness.analyse(bad, copy.deepcopy(SOURCES))
        comparison, sources = copy.deepcopy(COMPARISON), copy.deepcopy(SOURCES)
        robustness.analyse(comparison, sources)
        self.assertEqual((comparison, sources), (COMPARISON, SOURCES))


class CommandLine(Case):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.data = self.folder / "input"
        self.data.mkdir()
        for name in robustness.PINNED:
            shutil.copy(DATA / name, self.data / name)
        self.seen = []
        stub = types.ModuleType("dashboard")
        stub.render = lambda result: self.seen.append(result) or "<!DOCTYPE html><title>stub</title>\n"
        patch = mock.patch.dict(sys.modules, {"dashboard": stub})
        patch.start()
        self.addCleanup(patch.stop)

    def run_main(self, name="out", html=True):
        """(exit code, stdout, stderr, JSON path, HTML path)"""
        paths = self.folder / (name + ".json"), self.folder / (name + ".html")
        out, err = io.StringIO(), io.StringIO()
        arguments = ["--data", str(self.data), "--json", str(paths[0])] + (["--html", str(paths[1])] if html else [])
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = robustness.main(arguments)
        return (code, out.getvalue(), err.getvalue()) + paths

    def test_archived_data_exits_0_with_the_same_bytes_twice(self):
        code, out, err, as_json, as_html = self.run_main("first")
        self.assertEqual((code, err), (0, ""))
        self.assertTrue(out.strip())
        self.assertEqual(json.loads(as_json.read_text()), json.loads(json.dumps(CLEAN)))
        self.assertEqual(self.seen[0]["units"], CLEAN["units"])
        self.assertIn("stub", as_html.read_text())
        _, again, _, second_json, second_html = self.run_main("second")
        self.assertEqual(as_json.read_bytes(), second_json.read_bytes())
        self.assertEqual(as_html.read_bytes(), second_html.read_bytes())
        self.assertEqual(out.replace("first", ""), again.replace("second", ""))

    def test_dashboard_is_imported_only_for_html(self):
        with mock.patch.dict(sys.modules, {"dashboard": None}):  # importing it would raise ImportError
            self.assertEqual(self.run_main(html=False)[0], 0)

    def test_new_process_and_hash_seed_give_the_same_json(self):
        written = []
        for seed in ("1", "2"):
            target = self.folder / ("seed" + seed + ".json")
            subprocess.run([sys.executable, "-B", robustness.__file__, "--data", str(DATA), "--json", str(target)],
                           check=True, stdout=subprocess.DEVNULL, env=dict(os.environ, PYTHONHASHSEED=seed))
            written.append(target.read_bytes())
        self.assertEqual(written[0], written[1])

    def test_inconsistent_data_exits_1_without_html(self):
        path = self.data / "flight-comparison.json"
        path.write_text(path.read_text().replace('"fixes_refused": 957', '"fixes_refused": 900'))
        code, _, err, _, as_html = self.run_main()
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", err)
        self.assertFalse(as_html.exists())

    def test_aliases_cannot_replace_inputs_or_each_other(self):
        source = self.data / "flight-sources.json"
        alias = self.folder / "alias"
        os.link(source, alias)
        original = source.read_bytes()
        for target in (source, alias, self.folder / "shared"):
            with self.subTest(target=target), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(robustness.main(["--data", str(self.data), "--json", str(target),
                                                 "--html", str(self.folder / "shared")]), 2)
                self.assertEqual(source.read_bytes(), original)
                self.assertFalse((self.folder / "shared").exists())

    def test_large_input_refused_before_exhaustive_resampling(self):
        comparison = dict(COMPARISON, logs=COMPARISON["logs"] * 3)
        with self.assertRaisesRegex(robustness.InputError, "too many recordings"):
            robustness.analyse(comparison, SOURCES)

    def test_malformed_input_exits_2_with_one_line(self):
        good = (DATA / "flight-comparison.json").read_text()
        contents = {"empty": "", "list": "[]", "no recordings": "{}", "cut short": good[:500],
                    "duplicate key": good.replace('"kind":', '"kind": "x", "kind":', 1),
                    "NaN": good.replace("25.54", "NaN", 1), "Infinity": good.replace("25.54", "Infinity", 1),
                    "missing file": None}
        for name in ("flight-comparison.json", "flight-sources.json"):
            for fault, text in contents.items():
                if name == "flight-sources.json" and fault in ("NaN", "Infinity", "duplicate key"):
                    text = '{"logs": [], "logs": []}' if fault == "duplicate key" else '{"logs": [%s]}' % fault
                with self.subTest(file=name, fault=fault):
                    path = self.data / name
                    path.unlink() if text is None else path.write_text(text)
                    code, _, err, as_json, as_html = self.run_main()
                    shutil.copy(DATA / name, path)
                    self.assertEqual(code, 2)
                    self.assertEqual(len(err.strip().splitlines()), 1, err)
                    self.assertNotIn("Traceback", err)
                    self.assertFalse(as_json.exists() or as_html.exists())


def strings_in(value):
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in [k] + strings_in(v)]
    if isinstance(value, list):
        return [s for v in value for s in strings_in(v)]
    return [value] if isinstance(value, str) else []


class Wording(Case):
    CLAIMS = re.compile(r"confidence interval|credible interval|chronolog|time order|order in time|"
                        r"\b(un)?safe(ty|ly)?\b|airworth|flightworth", re.I)
    DENIALS = re.compile(r"\b(no|not|never|cannot|nothing|neither|nor|without)\b|n't\b", re.I)

    def affirmative_claims(self, texts):
        sentences = [s for text in texts for s in re.split(r"(?<=[.;!?])\s+|\n(?!\s*[a-z])", text)]
        return [s for s in sentences if self.CLAIMS.search(s) and not self.DENIALS.search(s)]

    def test_no_affirmative_claims(self):
        self.assertTrue(self.affirmative_claims(["This is safe. It is not a guess."]))  # the check itself works
        self.assertFalse(self.affirmative_claims(["This is not a confidence interval."]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(robustness.main(["--data", str(DATA)]), 0)
        self.assertEqual(self.affirmative_claims(strings_in(CLEAN) + [out.getvalue()]), [])

    def test_limits_say_what_the_result_is_not(self):
        limits = " ".join(CLEAN["limits"]).lower()
        for phrase in ("confidence interval", "safe", "independen", "bound"):
            self.assertIn(phrase, limits)


if __name__ == "__main__":
    unittest.main()
