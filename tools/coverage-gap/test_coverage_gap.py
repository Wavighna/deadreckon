"""Black-box tests for coverage_gap.py, written from METHOD.md alone.

    python3 test_coverage_gap.py

World makes a small campaign with receipts, Recount is a second implementation of METHOD.md, and the
tests compare it with what the program writes. The program is only ever run as a command. With
GAP_CAMPAIGN and GAP_ACCEPTANCE set to the real folders, the real archive is recounted as well.
"""
import collections
import copy
import csv
import hashlib
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from bisect import bisect_left, bisect_right
from fractions import Fraction
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
PROGRAM = HERE / "coverage_gap.py"

OUTPUTS = ("coverage.json", "coverage-matrix.csv", "next-sample.json", "next-sample.csv", "report.html")

ESTIMATORS = ["monitored_ekf", "loose_ekf", "dead_reckoning"]
STRENGTH = {"drift": ("speed", 3), "jump": ("size", 100), "replay": ("delay", 30), "loss": ("lost", 5),
            "altitude": ("accel", 0.01), "gyro_bias": ("size", 20), "accel_bias": ("size", 5),
            "gyro_scale": ("size", 1000), "gyro_stuck": ("lasts", 1), "imu_noise": ("times", 10)}
FAMILIES = list(STRENGTH)
CONDITIONS = ["control", "control_poor_imu", *FAMILIES, "two_faults", "three_faults"]
OUTCOMES = ["neither", "sideways", "height", "both"]
DETECTIONS = ["none", "detected", "missed", "alarmed_before_onset"]
MEASURES = ["sideways", "height", "overconfident", "false_alarm"]
LEVELS = collections.OrderedDict([
    ("estimator", ESTIMATORS), ("condition", CONDITIONS), ("outcome", OUTCOMES), ("family", FAMILIES),
    ("strength", [f"{family}:{third}" for family in FAMILIES for third in ("low", "middle", "high")]),
    ("overconfident", ["yes", "no"]), ("false_alarm", ["yes", "no"]), ("detection", DETECTIONS),
    ("airspeed", ["by_seed", "30-45", "45-60", "60-75"]), ("imu", ["datasheet", "to_3x", "over_3x"]),
    ("gust", ["under_0.65", "0.65-1.4", "over_1.4"]), ("start", ["60-100", "100-140", "140-180"]),
    ("length", ["20-75", "75-130", "130-185", "185-240"])])
CELLS = [(e, c, o) for e in ESTIMATORS for c in CONDITIONS for o in OUTCOMES]
MATRIX_COLUMNS = ["estimator", "condition", "outcome", "population", "sampled", "paired", "expected", "proposed", "status"]
ROW_COLUMNS = ["case", "block", "slot", "index", "run", "estimator", "condition", "outcome", "seed", "scenario",
               "replay_sha256", "clean_twin_run", "eligible_in_cell", "reason", "shares_block"]
UNSURE = type("Unsure", (), {"__repr__": lambda self: "UNSURE"})()  # METHOD.md does not settle this value


def sha(data):
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


def sealed(record, key):
    """The record with its own SHA-256 in canonical form under `key`."""
    body = {k: v for k, v in record.items() if k != key}
    return {**body, key: sha(json.dumps(body, sort_keys=True, separators=(",", ":")))}


def case_id(block, run):
    return f"{block}-{run // 25}-{run % 25}"


def receipt_name(block, run):
    return f"{block:04d}-{run // 25}-{run % 25:02d}.json"


# ---------------------------------------------------------------- the second implementation of METHOD.md

def ratio(a, b):
    return Fraction(a) / Fraction(b) if b else None


def minus(a, b):
    return None if a is None or b is None else a - b


def scenario_facts(text, mix):
    """The (dimension, level) pairs that a scenario decides, and its condition."""
    parts = {}
    for part in text.split("+"):
        family, _, settings = part.partition(":")
        parts[family] = {k: float(v) for k, v in (s.split("=") for s in settings.split(",") if s)}
    flight = parts.pop("flight")
    gust, speed, imu = (flight.get(key, default) for key, default in (("gust", 1), ("speed", 0), ("imu", 1)))
    faults = list(parts)
    condition = (["control_poor_imu" if imu > 1 else "control"] + faults[:1] + ["two_faults", "three_faults"])[len(faults)]
    pairs = [("condition", condition)] + [("family", family) for family in faults]
    if len(faults) == 1:
        setting, default = STRENGTH[faults[0]]
        value, (lo, hi, scale) = parts[faults[0]].get(setting, default), mix[faults[0]][1][setting]
        p = math.log(value / lo) / math.log(hi / lo) if scale == "log" else (value - lo) / (hi - lo)
        pairs.append(("strength", f"{faults[0]}:{('low', 'middle', 'high')[min(2, max(0, math.floor(3 * p)))]}"))
    pairs += [("airspeed", LEVELS["airspeed"][1 + bisect_right([45, 60], speed) if speed else 0]),
              ("imu", LEVELS["imu"][bisect_left([1, 3], imu)]), ("gust", LEVELS["gust"][bisect_right([0.65, 1.4], gust)]),
              ("start", LEVELS["start"][bisect_right([100, 140], flight["start"])]),
              ("length", LEVELS["length"][bisect_right([75, 130, 185], flight["length"])])]
    return condition, pairs


def ways(whole, part, drawn):
    """How many draws of `drawn` out of `whole` hold k = 0..drawn members of `part`."""
    def choose(n):
        row = [1]
        for k in range(drawn):
            row.append(row[-1] * (n - k) // (k + 1) if n > k else 0)
        return row
    inside, outside = choose(part), choose(whole - part)
    return [inside[k] * outside[drawn - k] for k in range(drawn + 1)]


def interval(U, U_l, u, S, S_l, s):
    a, b, total, so_far, low = ways(U, U_l, u), ways(S, S_l, s), math.comb(U, u) * math.comb(S, s), 0, None
    for n in range(u + s + 1):
        so_far += sum(a[k] * b[n - k] for k in range(max(0, n - s), min(u, n) + 1))
        if low is None and 40 * so_far >= total:
            low = n
        if 40 * so_far >= 39 * total:
            return [low, n]


class Recount:
    """Everything METHOD.md says about valid inputs, counted again. It checks nothing."""

    def __init__(self, campaign, acceptance, target=3, label="coverage-gap-1"):
        self.config, self.target, self.label = json.loads((campaign / "campaign.json").read_bytes()), target, label
        listed = json.loads((campaign / "replayed.json").read_bytes())["runs"]
        files = {p.name: p.read_bytes() for p in (acceptance / "receipts").glob("*.json")}
        outcome_of = {}
        for data in files.values():
            receipt = json.loads(data)
            outcome_of[receipt["case"]["block"], receipt["case"]["run"]] = receipt["outcome"]
        self.receipt = {(r["block"], r["run"]): outcome_of.get((r["block"], r["run"]), "missing")
                        for r in sorted(listed, key=lambda r: (r["block"], r["run"]))}
        self.agreeing = [case for case, outcome in self.receipt.items() if outcome == "agrees"]
        self.inputs = {name: sha((folder / name).read_bytes()) for folder, name in (
            (campaign, "campaign.json"), (campaign, "blocks.jsonl"), (campaign, "replayed.json"), (acceptance, "journal.jsonl"))}
        self.inputs["receipts"] = sha("".join(f"{name} {sha(files[name])}\n" for name in sorted(files)))
        self.blocks = {}
        with open(campaign / "blocks.jsonl", encoding="utf-8") as ledger:
            for row in map(json.loads, ledger):
                self.blocks[row["block"]] = {
                    "filter": row["filter"], "scenarios": row["scenarios"], "hashes": row["replay_sha256"],
                    "facts": [scenario_facts(text, self.config["mix"]) for text in row["scenarios"]],
                    "runs": [((u == "1") + 2 * (v is not None), m == "1", f == "1", int(d)) for u, v, m, f, d in zip(
                        row["unsafe"], row["vertical_at_s"], row["misled"], row["false_alarm"], row["detection"])]}
        self.count()
        self.propose()

    def keys(self, block, slot, details):
        """Everything one run is counted under: its cell, its levels, and its rates."""
        outcome, misled, alarm, detection = details
        estimator, (condition, pairs) = self.blocks[block]["filter"], self.blocks[block]["facts"][slot]
        found = [("cell", (estimator, condition, OUTCOMES[outcome])), ("estimator", estimator), ("outcome", OUTCOMES[outcome]),
                 ("overconfident", "yes" if misled else "no"), ("false_alarm", "yes" if alarm else "no"),
                 ("detection", DETECTIONS[detection]), *pairs]
        for who in ("all", estimator):
            found += [("rate", (measure, who)) for measure, on in zip(
                [*MEASURES, "cases"], (outcome & 1, outcome & 2, misled, alarm, True)) if on]
        return found

    def cell(self, block, run):
        return self.keys(block, run // 25, self.blocks[block]["runs"][run])[0][1]

    def count(self):
        """population[key] and sample[key] are [did not cross sideways, crossed sideways]."""
        self.population, self.sample = (collections.defaultdict(lambda: [0, 0]) for _ in range(2))
        for block, row in self.blocks.items():
            for slot in range(5):
                for details, number in collections.Counter(row["runs"][slot * 25:slot * 25 + 25]).items():
                    for key in self.keys(block, slot, details):
                        self.population[key][details[0] & 1] += number
        for block, run in self.agreeing:
            details = self.blocks[block]["runs"][run]
            for key in self.keys(block, run // 25, details):
                self.sample[key][details[0] & 1] += 1
        self.S, self.U = self.population["rate", ("cases", "all")]
        self.s, self.u = self.sample["rate", ("cases", "all")]
        self.T, self.n = self.U + self.S, self.u + self.s
        self.blind = bool((self.U and not self.u) or (self.S and not self.s))
        self.twins = {(block, run % 25) for block, run in self.agreeing if run >= 25}
        self.paired = collections.Counter(self.cell(*twin) for twin in self.twins - set(self.agreeing))
        self.hashes = collections.Counter(h for row in self.blocks.values() for h in row["hashes"])

    def expected(self, key):
        S_l, U_l = self.population[key]
        return (ratio(self.u * U_l, self.U) or 0) + (ratio(self.s * S_l, self.S) or 0)

    def weigh(self, counts):
        """Cases weighed by U/u and S/s. Only meaningful when the sample is not blind."""
        return (ratio(counts[1] * self.U, self.u) or 0) + (ratio(counts[0] * self.S, self.s) or 0)

    def level(self, dimension, name):
        (S_l, U_l), (s_l, u_l) = self.population[dimension, name], self.sample[dimension, name]
        expected, share, seen = self.expected((dimension, name)), Fraction(U_l + S_l, self.T), ratio(u_l + s_l, self.n)
        low, high = interval(self.U, U_l, self.u, self.S, S_l, self.s)
        return {"level": name, "population": U_l + S_l, "sampled": u_l + s_l, "population_share": share, "sample_share": seen,
                "expected": expected + Fraction(0), "expected_share": ratio(expected, self.n),
                "design_shift": minus(ratio(expected, self.n), share), "chance_shift": minus(seen, ratio(expected, self.n)),
                "representation": None if seen is None else ratio(seen, share), "interval": [low, high],
                "unusual": not low <= u_l + s_l <= high,
                "weighted_share": None if self.blind else self.weigh((s_l, u_l)) / Fraction(self.T)}

    def stratum(self, dimension):
        levels = [self.level(dimension, name) for name in LEVELS[dimension]]

        def distance(share):
            if dimension == "family" or not self.n:
                return None
            others = (1 - sum(l[share] for l in levels)) - (1 - sum(l["population_share"] for l in levels))
            return (sum(abs(l[share] - l["population_share"]) for l in levels) + abs(others)) / 2
        return {"dimension": dimension, "distance": distance("sample_share"), "design_distance": distance("expected_share"),
                "levels": levels}

    def rate(self, measure, who):
        population, sample = (table["rate", (measure, who)] for table in (self.population, self.sample))
        of, seen = self.population["rate", ("cases", who)], self.sample["rate", ("cases", who)]
        weighted = None if not sum(seen) else UNSURE if self.blind else self.weigh(sample) / self.weigh(seen)
        return {"measure": measure, "estimator": who, "population": ratio(sum(population), sum(of)),
                "raw": ratio(sum(sample), sum(seen)), "weighted": weighted, "sampled": sum(seen)}

    def propose(self):
        order = {cell: i for i, cell in enumerate(CELLS)}
        published = set(self.receipt)
        taken = published | {(block, run % 25) for block, run in published}
        seeds = {(block, run % 25) for block, run in published}
        hashes = {self.blocks[block]["hashes"][run] for block, run in taken}
        blocks, met = {block for block, _ in published}, set()
        eligible = collections.defaultdict(list)
        for block in sorted(self.blocks):
            for run, value in enumerate(self.blocks[block]["hashes"]):
                if value not in met and value not in hashes and (block, run % 25) not in seeds:
                    eligible[self.cell(block, run)].append((block, run))
                met.add(value)
        self.rows, self.shortfalls, self.chosen = [], [], collections.Counter()
        self.checked = {c: sum(self.sample["cell", c]) + self.paired[c] for c in CELLS}
        self.wanted = {c: min(self.target, sum(self.population["cell", c])) for c in CELLS}
        needy = [c for c in CELLS if self.wanted[c] > self.checked[c]]
        for cell in sorted(needy, key=lambda c: (len(eligible[c]), order[c])):
            queue = sorted(eligible[cell], key=lambda run: sha(f"{self.label}/{run[0]}/{run[1]}"))
            for shares in (False, True):
                for block, run in queue:
                    if self.chosen[cell] == self.wanted[cell] - self.checked[cell]:
                        break
                    if (block, run % 25) in seeds or (block in blocks and not shares):
                        continue
                    seeds.add((block, run % 25))
                    blocks.add(block)
                    self.chosen[cell] += 1
                    self.rows.append({**self.facts(block, run), "replay_sha256": self.blocks[block]["hashes"][run],
                                      "clean_twin_run": run % 25 if run >= 25 else None, "shares_block": shares,
                                      "eligible_in_cell": len(queue), "reason": f"{sum(self.sample['cell', cell])} sampled, "
                                      f"{self.paired[cell]} paired, {self.wanted[cell]} wanted"})
        self.rows.sort(key=lambda row: (row["block"], row["run"]))
        for cell in needy:
            short = self.wanted[cell] - self.checked[cell] - self.chosen[cell]
            if short:
                self.shortfalls.append({**dict(zip(MATRIX_COLUMNS, cell)), "population": sum(self.population["cell", cell]),
                                        "checked": self.checked[cell], "wanted": self.wanted[cell],
                                        "proposed": self.chosen[cell], "short": short})

    def facts(self, block, run):
        return {"case": case_id(block, run), "block": block, "slot": run // 25, "index": run % 25, "run": run,
                **dict(zip(MATRIX_COLUMNS, self.cell(block, run))), "seed": f"{self.config['name']}/{block}/{run % 25}",
                "scenario": self.blocks[block]["scenarios"][run // 25]}

    def matrix(self):
        cells = []
        for cell in CELLS:
            population, sampled, paired = sum(self.population["cell", cell]), sum(self.sample["cell", cell]), self.paired[cell]
            status = ("absent" if not population else "covered" if sampled + paired == population else
                      "gap" if not sampled + paired else "paired_only" if not sampled else
                      "thin" if sampled + paired < self.target else "covered")
            cells.append(dict(zip(MATRIX_COLUMNS, (*cell, population, sampled, paired, self.expected(("cell", cell)) + Fraction(0),
                                                   self.chosen[cell], status))))
        return cells

    def identity(self):
        cases, runs = self.agreeing, set(self.agreeing) | self.twins
        hash_of = lambda case: self.blocks[case[0]]["hashes"][case[1]]
        several = sum(n > 1 for n in collections.Counter(block for block, _ in cases).values())
        repeated = sum(self.hashes[hash_of(case)] > 1 for case in self.receipt)
        whole, status = len(cases) == len(self.receipt), collections.Counter(self.receipt.values())
        controls, size = sum(run < 25 for _, run in self.receipt), len(self.blocks)
        squares = (ratio(self.U ** 2, self.u) or 0) + (ratio(self.S ** 2, self.s) or 0)
        return {
            "population": {"runs": self.T, "blocks": size, "controls": size * 25, "faulty": size * 100, "seeds": size * 25,
                           "fault_settings": size * 4, "distinct_inputs": len(self.hashes),
                           "repeated_inputs": self.T - len(self.hashes)},
            "evidence": {
                "published": len(self.receipt), "published_controls": controls, "published_faulty": len(self.receipt) - controls,
                "receipts_agree": status["agrees"], "receipts_disagree": status["disagrees"],
                "receipts_unfinished": status["did not finish"], "receipts_missing": status["missing"],
                "paired_checks": sum(run >= 25 for _, run in cases), "paired_also_published": len(self.twins & set(cases)),
                "paired_shared": sum(run >= 25 for _, run in cases) - len(self.twins), "distinct_runs_checked": len(runs),
                "distinct_inputs_checked": len({hash_of(run) for run in runs}),
                "distinct_seeds": len({(block, run % 25) for block, run in cases}),
                "distinct_blocks": len({block for block, _ in cases}), "blocks_with_several": several if whole else UNSURE,
                "published_with_repeated_inputs": repeated if whole else UNSURE,
                "already_replayed_by_campaign": len(runs & set(self.receipt)),
                "effective_size": None if not self.n else UNSURE if self.blind else Fraction(self.T ** 2) / squares}}

    def coverage(self):
        cells, by_status = self.matrix(), collections.Counter()
        for cell in cells:
            by_status[cell["status"]] += cell["population"]
        sides = {name: {"population": whole, "sampled": drawn, "weight": ratio(whole, drawn)}
                 for name, whole, drawn in (("failures", self.U, self.u), ("others", self.S, self.s))}
        oversampling = Fraction(self.u * self.S, self.U * self.s) if self.U and self.S and self.s else None
        return {
            "format": 1, "kind": "coverage-gap", "campaign": self.config["name"], "target": self.target, "label": self.label,
            "inputs": self.inputs, "limits_m": {"horizontal": Fraction(self.config["limit_m"]),
                                                "vertical": Fraction(self.config["vertical_limit_m"])},
            "identity": self.identity(), "design": {**sides, "oversampling": oversampling},
            "matrix": {"estimators": ESTIMATORS, "conditions": CONDITIONS, "outcomes": OUTCOMES, "cells": cells,
                       "counts": {name: sum(c["status"] == name for c in cells)
                                  for name in ("absent", "gap", "paired_only", "thin", "covered")},
                       "runs_in": {name: by_status[name] for name in ("gap", "paired_only", "thin", "covered")}},
            "strata": [self.stratum(dimension) for dimension in LEVELS],
            "rates": [self.rate(measure, who) for measure in MEASURES for who in ("all", *ESTIMATORS)],
            "cases": [{**self.facts(*case), "receipt": outcome,
                       "repeated_input": self.hashes[self.blocks[case[0]]["hashes"][case[1]]] > 1}
                      for case, outcome in self.receipt.items()],
            "next_sample": {"count": len(self.rows), "rows": self.rows, "shortfalls": self.shortfalls}}

    def next_sample(self):
        return {"format": 1, "kind": "proposed-sample", "status": "proposal: nothing here has been run",
                "campaign": self.config["name"], "label": self.label, "target": self.target, "inputs": self.inputs,
                "count": len(self.rows), "rows": self.rows, "shortfalls": self.shortfalls}


def differences(expected, got, where="$"):
    """Where two JSON values differ. Fractions are compared as floats rounded to 9 decimals."""
    if expected is UNSURE:
        return
    if isinstance(expected, dict) and isinstance(got, dict) and set(expected) == set(got):
        for key in expected:
            yield from differences(expected[key], got[key], f"{where}.{key}")
    elif isinstance(expected, list) and isinstance(got, list) and len(expected) == len(got):
        for i, (a, b) in enumerate(zip(expected, got)):
            yield from differences(a, b, f"{where}[{i}]")
    elif isinstance(expected, Fraction) and type(got) in (int, float) and abs(got - float(expected)) <= 2e-9:
        return
    elif type(expected) is not type(got) or expected != got:
        yield f"{where}: expected {str(expected)[:200]}, got {str(got)[:200]}"


# ---------------------------------------------------------------- small synthetic campaigns

def setting_text(value):
    return format(float(f"{value:.3g}"), "g")


class World:
    """A campaign and its receipts in memory. write() puts them on disk; one stage of that can be changed."""
    MIX = {"drift": {"speed": [0.5, 15, "log"], "heading": [0, 360, "even"]}, "jump": {"size": [5, 1000, "log"]},
           "replay": {"delay": [1, 85, "even"]}, "loss": {"lost": [1, 60, "log"], "every": [[0, 15], None, "choice"]},
           "altitude": {"accel": [0.002, 0.2, "log"], "speed": [-5, 5, "even"]}, "gyro_bias": {"size": [1, 500, "log"], "axis": [[0, 1, 2], None, "choice"]},
           "accel_bias": {"size": [0.5, 100, "log"]}, "gyro_scale": {"size": [100, 20000, "log"]},
           "gyro_stuck": {"lasts": [0.02, 10, "log"]}, "imu_noise": {"times": [2, 50, "log"]}}
    EXTRA = {"drift": "heading=202", "loss": "every=30", "altitude": "speed=-3.47", "gyro_bias": "axis=1"}

    def __init__(self, seed, blocks=12, filters=(*ESTIMATORS, "monitored_ekf"), families=FAMILIES, crossed=12, safe=9,
                 can_cross=True, can_stay=True, can_climb=True, name="tiny-1"):
        self.rng, self.families = random.Random(seed), families
        self.can_cross, self.can_stay, self.can_climb = can_cross, can_stay, can_climb
        self.config = {
            "format": 2, "kind": "navigation-only", "name": name, "limit_m": 50.0, "vertical_limit_m": 20, "seeds_per_block": 25,
            "faults_per_seed": 4, "filters": list(filters), "mix": {family: [1, self.MIX[family]] for family in FAMILIES},
            "code_sha256": sha("code"), "target_runs": blocks * 125, "target_blocks": blocks, "state": "complete"}
        self.rows = [self.block(number) for number in range(blocks)]
        # One seed with two published faults (a shared twin), another case in the same block, and a published control that
        # is the clean twin of a published fault. No other control may be the one that only climbs.
        (a, b), i, j, k = self.rng.sample(range(blocks), 2), 3, 11, 7
        planted = [(a, 25 + i), (a, 50 + i), (a, 75 + j), (b, k), (b, 100 + k)]
        for (block, run), crosses in zip(planted, (True, False, True, False, True)):
            self.set_outcome(block, run, crosses=crossed > 0 and (crosses or not safe))
        if can_climb and can_stay:
            self.set_outcome(a, i, crosses=False, climbs=True)
        self.published = list(planted)
        for wanted, flag in ((crossed, "1"), (safe, "0")):
            of_kind = lambda runs: [(b, r) for b, r in runs if self.rows[b]["unsafe"][r] == flag]
            pool = of_kind((b, r) for b in range(blocks) for r in range(125) if (b, r) not in planted)
            self.published += self.rng.sample(pool, min(len(pool), max(0, wanted - len(of_kind(planted)))))
        self.rng.shuffle(self.published)
        self.fault, self.other_fault, self.control = planted[0], planted[2], planted[3]
        self.receipt = {case: "agrees" for case in self.published}
        self.order = self.rng.sample(range(blocks), blocks)

    def flight(self):
        rng, parts = self.rng, []
        for key, odds, usual, span in (("gust", 0.7, (0.65, 1.4, 1), (0.2, 2.5)), ("speed", 0.6, (0, 10, 30, 45, 60, 75, 80), (30, 75)),
                                       ("imu", 0.6, (0.5, 1, 3), (1, 9)), ("start", 1, (55, 60, 100, 140, 180), (60, 180)),
                                       ("length", 1, (20, 75, 130, 185, 240, 250), (20, 240))):
            if rng.random() < odds:
                parts.append(f"{key}={setting_text(rng.choice(usual) if rng.random() < 0.4 else rng.uniform(*span))}")
        rng.shuffle(parts)
        return "flight:" + ",".join(parts)

    def fault_part(self, family):
        rng, (setting, _) = self.rng, STRENGTH[family]
        lo, hi, scale = self.MIX[family][setting]
        p, parts = rng.uniform(-0.1, 1.1) if scale == "log" else rng.random(), []
        if rng.random() < 0.8:
            parts.append(f"{setting}={setting_text(lo * (hi / lo) ** p if scale == 'log' else lo + p * (hi - lo))}")
        if family in self.EXTRA and rng.random() < 0.5:
            parts.append(self.EXTRA[family])
        return family + (":" + ",".join(parts) if parts else "")

    def block(self, number):
        rng, flight = self.rng, self.flight()
        most = min(3, len(self.families))
        faults = [rng.sample(self.families, min(most, rng.choice((1, 1, 1, 2, 3)))) for _ in range(4)]
        row = {"block": number, "filter": self.config["filters"][number % len(self.config["filters"])],
               "scenarios": [flight] + ["+".join([*map(self.fault_part, names), flight]) for names in faults],
               "replay_sha256": [sha(f"{number}/{run}/{rng.random()}") for run in range(125)],
               "misled": "".join(rng.choice("0001") for _ in range(125)), "worst_m": [1.25] * 125,
               "false_alarm": "".join(rng.choice("00001") for _ in range(125)),
               "detection": "0" * 25 + "".join(rng.choice("00112223") for _ in range(100))}
        unsafe, vertical = [], []
        for slot in range(5):
            cross, climb = rng.choice((0, 0.03, 0.3, 0.9)), rng.choice((0, 0.03, 0.3))
            for _ in range(25):
                crosses = not self.can_stay or (self.can_cross and rng.random() < cross)
                climbs = self.can_climb and (slot > 0 or crosses) and rng.random() < climb
                unsafe.append("01"[crosses])
                vertical.append(rng.choice((0.0, 91.4, round(rng.uniform(60, 300), 1))) if climbs else None)
        for run in range(25, 125):  # a fault that never acted repeats its twin's input; a few repeat across blocks
            chance = rng.random()
            if chance < 0.15:
                row["replay_sha256"][run] = row["replay_sha256"][run % 25]
            elif chance < 0.2 and number:
                row["replay_sha256"][run] = rng.choice(self.rows_so_far)["replay_sha256"][rng.randrange(125)]
        self.rows_so_far = getattr(self, "rows_so_far", []) + [row]
        return {**row, "unsafe": "".join(unsafe), "vertical_at_s": vertical}

    def set_outcome(self, block, run, crosses, climbs=False):
        row = self.rows[block]
        crosses = (crosses and self.can_cross) or not self.can_stay
        row["unsafe"] = row["unsafe"][:run] + "01"[crosses] + row["unsafe"][run + 1:]
        row["vertical_at_s"][run] = 0.0 if climbs else None

    def listed(self, block, run):
        row = self.rows[block]
        return {"filter": row["filter"], "scenario": row["scenarios"][run // 25], "seed": f"{self.config['name']}/{block}/{run % 25}",
                "replay_sha256": row["replay_sha256"][run], "block": block, "run": run, "agrees": True,
                "unsafe": [row["unsafe"][run] == "1"] * 2, "misled": [row["misled"][run] == "1"] * 2}

    def flown(self, block, run):
        row = self.rows[block]
        recorded = {"replay_sha256": row["replay_sha256"][run], "vertical_at_s": row["vertical_at_s"][run], "end_m": 1.5,
                    "detection": DETECTIONS[int(row["detection"][run])],
                    **{key: row[key][run] == "1" for key in ("unsafe", "misled", "false_alarm")}}
        return {"run": run, "recorded": recorded, "command": dict(recorded), "samples": 2250}

    def receipt_for(self, case, bound_to):
        (block, run), outcome, listed = case, self.receipt[case], self.listed(*case)
        flights = {"control": self.flown(block, run % 25), **({"fault": self.flown(block, run)} if run >= 25 else {})}
        return {"format": 1, "outcome": outcome, "bound_to": {**bound_to, "machine": "arm64"}, "started": "2026-12-29T00:33:59Z",
                "case": {"id": case_id(block, run), "block": block, "slot": run // 25, "index": run % 25, "run": run,
                         "estimator": listed["filter"], "seed": listed["seed"], "scenario": listed["scenario"]},
                "error": "stopped after 900 s" if outcome == "did not finish" else None,
                "problems": ["control: replay_sha256 differs"] if outcome == "disagrees" else [],
                "flights": {} if outcome == "did not finish" else flights}

    def write(self, folder, stage=None, change=None):
        """Write campaign/ and acceptance/. change() edits (or replaces) the named stage; later stages follow from it."""
        def pass_through(name, thing):
            changed = change(thing) if name == stage else None
            return thing if changed is None else changed
        campaign, receipts = folder / "campaign", folder / "acceptance" / "receipts"
        campaign.mkdir(parents=True), receipts.mkdir(parents=True)
        compact = lambda record: json.dumps(record, separators=(",", ":")).encode()
        rows = pass_through("rows", [copy.deepcopy(self.rows[number]) for number in self.order])
        lines = pass_through("ledger lines", [compact(sealed(row, "row_sha256")) for row in rows])
        crossed = sum(self.rows[block]["unsafe"][run] == "1" for block, run in self.published)
        replayed = pass_through("replayed", {
            "failures_replayed": crossed, "safe_runs_replayed": len(self.published) - crossed,
            "code_sha256": self.config["code_sha256"], "runs": [self.listed(*case) for case in self.published]})
        config = json.dumps(pass_through("campaign", copy.deepcopy(self.config)), indent=1).encode()
        files = {"campaign.json": pass_through("campaign bytes", config), "blocks.jsonl": b"".join(line + b"\n" for line in lines),
                 "replayed.json": pass_through("replayed bytes", json.dumps(replayed, indent=1).encode())}
        for name, data in files.items():
            (campaign / name).write_bytes(data)
        bound_to = {f"{name} SHA-256": sha(data) for name, data in files.items()}
        made = pass_through("receipts", {receipt_name(*case): self.receipt_for(case, bound_to)
                                         for case in self.published if self.receipt[case] != "missing"})
        made = {name: sealed(receipt, "sha256") for name, receipt in made.items()}
        journal, ids = [{"event": "session", "to_run": len(made)}], {receipt_name(*case): case_id(*case) for case in self.published}
        for name, receipt in made.items():
            case = ids.get(name) or receipt["case"]["id"]
            journal += [{"event": "started", "case": case}, {"event": "finished", "case": case, "outcome": receipt["outcome"],
                                                             "receipt_sha256": receipt["sha256"]}]
        journal = pass_through("journal lines", [compact(line) for line in pass_through("journal", journal)])
        (folder / "acceptance" / "journal.jsonl").write_bytes(b"".join(line + b"\n" for line in journal))
        for name, data in pass_through("receipt files", {name: compact(receipt) for name, receipt in made.items()}).items():
            (receipts / name).write_bytes(data)
        for other in (campaign / "summary.json", folder / "acceptance" / "results.json", receipts / "notes.txt"):
            other.write_bytes(b"{ not JSON, and none of the program's business")


# ---------------------------------------------------------------- running the program

def snapshot(folder):
    """Every path below a folder with its content and time of change."""
    return {str(p.relative_to(folder)): (p.stat().st_mtime_ns, sha(p.read_bytes()) if p.is_file() else None)
            for p in sorted(folder.rglob("*"))}


class GapCase(unittest.TestCase):
    maxDiff = 3000

    def setUp(self):
        self.assertTrue(PROGRAM.exists(), "coverage_gap.py is not there yet")
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.tmp), ignore_errors=True)

    def place(self, world, stage=None, change=None):
        folder = Path(tempfile.mkdtemp(dir=str(self.tmp)))
        world.write(folder, stage, change)
        (folder / "out").mkdir()
        return folder

    def run_program(self, *arguments, cwd=HERE, hash_seed="0", timeout=120):
        done = subprocess.run([sys.executable, "-B", str(PROGRAM), *map(str, arguments)], cwd=str(cwd), timeout=timeout,
                              env={**os.environ, "PYTHONHASHSEED": hash_seed}, stdin=subprocess.DEVNULL,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        done.out, done.err = done.stdout.decode("utf-8", "replace"), done.stderr.decode("utf-8", "replace")
        self.assertNotIn("Traceback", done.err)
        return done

    def report(self, folder, *more, out="out", **how):
        done = self.run_program("--campaign", folder / "campaign", "--acceptance", folder / "acceptance",
                                "--out", folder / out, *more, **how)
        self.assertNotIn(str(self.tmp), done.out + done.err, "a full path in the messages")
        return done

    def read_json(self, path):
        text = path.read_text("utf-8")
        value = json.loads(text, parse_constant=lambda word: self.fail(f"{word} in {path.name}"))
        self.assertEqual(text, json.dumps(value, indent=1, sort_keys=True) + "\n", f"form of {path.name}")
        self.assertNotRegex(text, r"-0\.0\b(?!\d)")
        for number in re.findall(r"-?\d+\.\d+(?:e-?\d+)?", re.sub(r'"(?:[^"\\]|\\.)*"', '""', text)):
            self.assertEqual(float(number), round(float(number), 9), "more than 9 decimals")
        return value

    def read_csv(self, path):
        data = path.read_bytes()
        self.assertNotIn(b"\r", data)
        rows = list(csv.reader(data.decode("utf-8").splitlines()))
        return rows[0], rows[1:]

    def check_against_recount(self, folder, target=3, label="coverage-gap-1", out="out"):
        """The heart of the suite: every number in the four data files against the recount."""
        recount = Recount(folder / "campaign", folder / "acceptance", target, label)
        got, proposal = self.read_json(folder / out / "coverage.json"), self.read_json(folder / out / "next-sample.json")
        got["rates"].sort(key=lambda r: (MEASURES.index(r["measure"]), ["all", *ESTIMATORS].index(r["estimator"])))
        self.assertEqual([], list(differences(recount.coverage(), got))[:20])
        self.assertEqual([], list(differences(recount.next_sample(), proposal))[:20])
        header, lines = self.read_csv(folder / out / "coverage-matrix.csv")
        self.assertEqual((header, len(lines)), (MATRIX_COLUMNS, 168))
        for cell, line in zip(recount.matrix(), lines):
            self.assertAlmostEqual(float(line.pop(6)), float(cell.pop("expected")), delta=2e-9)
            self.assertEqual(line, [str(value) for value in cell.values()])
        header, lines = self.read_csv(folder / out / "next-sample.csv")
        in_csv = lambda value: "" if value is None else str(value).lower() if isinstance(value, bool) else str(value)
        self.assertEqual((header, lines), (ROW_COLUMNS, [[in_csv(row[c]) for c in ROW_COLUMNS] for row in recount.rows]))
        page = (folder / out / "report.html").read_text("utf-8")
        self.assertIn("default-src 'none'", page)
        for banned in ("http:", "https:", "src=", "@import", "fetch(", "xmlhttp"):
            self.assertNotIn(banned, page.lower())
        return recount, got

    def check_refused(self, folder, *patterns):
        """Exit 1, one line that fits every pattern, and an older set of outputs left exactly as it was."""
        for name in (*OUTPUTS, "mine.txt"):
            (folder / "out" / name).write_text(f"old {name}")
        before = snapshot(folder)
        done = self.report(folder)
        lines = [line for line in done.err.splitlines() if line.strip()]
        self.assertEqual(done.returncode, 1, done.err or done.out)
        self.assertEqual(before, snapshot(folder), "something was written")
        self.assertTrue(1 <= len(lines) <= 40, f"{len(lines)} lines")
        self.assertTrue(any(all(re.search(p, line) for p in patterns) for line in lines), f"no line fits {patterns}:\n{done.err}")

    def check_table(self, world, table):
        for name, stage, change, patterns in table:
            with self.subTest(name):
                self.check_refused(self.place(world, stage, change), *patterns)


class Agreement(GapCase):
    def test_every_number_agrees_with_the_recount(self):
        seen, shares, results = collections.Counter(), set(), []
        for seed, blocks, target, label in ((1, 12, 3, "coverage-gap-1"), (2, 24, 1, "b"), (3, 8, 25, "Draw-7"), (4, 40, 3, "x")):
            with self.subTest(seed=seed):
                folder = self.place(World(seed, blocks, crossed=12 + seed * 4, safe=8 + seed))
                default = (target, label) == (3, "coverage-gap-1")
                done = self.report(folder, *([] if default else ["--target", target, "--label", label]))
                self.assertEqual((done.returncode, done.err), (0, ""))
                recount, got = self.check_against_recount(folder, target, label)
                seen.update(c["status"] for c in got["matrix"]["cells"])
                seen["small but whole"] += sum(c["status"] == "covered" and c["sampled"] + c["paired"] < target
                                               for c in got["matrix"]["cells"])
                shares |= {row["shares_block"] for row in recount.rows}
                results.append((recount, got["identity"]["evidence"]))
        # The synthetic campaigns must really hold what they are meant to exercise.
        for status in ("absent", "gap", "paired_only", "thin", "covered", "small but whole"):
            self.assertGreater(seen[status], 0, status)
        self.assertEqual(shares, {True, False})
        self.assertTrue(any(recount.shortfalls for recount, _ in results))
        self.assertTrue(any(level["unusual"] for recount, _ in results for d in LEVELS for level in recount.stratum(d)["levels"]))
        for recount, evidence in results:
            self.assertEqual({word for row in recount.blocks.values() for *_, word in row["runs"]}, {0, 1, 2, 3})
            for key in ("paired_shared", "paired_also_published", "blocks_with_several", "published_with_repeated_inputs"):
                self.assertGreater(evidence[key], 0, key)

    def test_a_small_cell_checked_only_through_twins_is_covered(self):
        world = World(5)
        folder = self.place(world)
        self.assertEqual(self.report(folder).returncode, 0)
        twin = (world.fault[0], world.fault[1] % 25)
        recount, got = self.check_against_recount(folder)
        cell = dict(got["matrix"]["cells"][CELLS.index(recount.cell(*twin))])
        self.assertEqual([cell[k] for k in ("outcome", "population", "sampled", "paired", "status")], ["height", 1, 0, 1, "covered"])


class MissingStrata(GapCase):
    def test_what_the_campaign_never_flew_is_absent_and_not_a_gap(self):
        some = [family for family in FAMILIES if family not in ("jump", "imu_noise")]
        world = World(11, filters=("monitored_ekf", "loose_ekf"), families=some, can_climb=False)
        folder = self.place(world)
        self.assertEqual(self.report(folder).returncode, 0)
        _, got = self.check_against_recount(folder)
        for cell in got["matrix"]["cells"]:
            if (cell["estimator"] == "dead_reckoning" or cell["condition"] in ("jump", "imu_noise")
                    or cell["outcome"] in ("height", "both")):
                self.assertEqual((cell["population"], cell["status"], cell["proposed"]), (0, "absent", 0))
        empty = {(s["dimension"], l["level"]) for s in got["strata"] for l in s["levels"] if not l["population"]}
        self.assertLessEqual({("estimator", "dead_reckoning"), ("family", "jump"), ("strength", "jump:low"), ("outcome", "both"),
                              ("condition", "imu_noise")}, empty)

    def test_one_sided_campaigns_and_samples_give_nulls(self):
        for name, options in (("no failure sampled", {"crossed": 0}), ("no failure at all", {"crossed": 0, "can_cross": False}),
                              ("only failures sampled", {"safe": 0}), ("only failures", {"safe": 0, "can_stay": False})):
            with self.subTest(name):
                folder = self.place(World(12, **options))
                self.assertEqual(self.report(folder).returncode, 0)
                _, got = self.check_against_recount(folder)
                side = "failures" if "crossed" in options else "others"
                self.assertEqual((got["design"][side]["sampled"], got["design"][side]["weight"]), (0, None))

    def test_receipts_that_do_not_agree_are_counted_apart(self):
        world = World(13)
        for case, outcome in zip([world.fault, *world.published], ["disagrees", "missing", "did not finish", "disagrees", "missing"]):
            world.receipt[case] = outcome
        count = collections.Counter(world.receipt.values())
        folder = self.place(world)
        done = self.report(folder)
        self.assertEqual(done.returncode, 3)
        self.assertRegex(done.out, rf"\b{len(world.published) - count['agrees']}\b")
        _, got = self.check_against_recount(folder)
        evidence = got["identity"]["evidence"]
        self.assertEqual([evidence[f"receipts_{k}"] for k in ("agree", "disagree", "unfinished", "missing")],
                         [count[k] for k in ("agrees", "disagrees", "did not finish", "missing")])
        self.assertEqual(sum(c["sampled"] for c in got["matrix"]["cells"]), count["agrees"])

    def test_no_receipts_at_all(self):
        world = World(14)
        world.receipt = dict.fromkeys(world.receipt, "missing")
        folder = self.place(world)
        self.assertEqual(self.report(folder).returncode, 3)
        _, got = self.check_against_recount(folder)
        self.assertEqual({c["status"] for c in got["matrix"]["cells"]}, {"absent", "gap"})


# ---------------------------------------------------------------- changes for the tables of refusals

WORLD = World(21)
FAULT, CONTROL = receipt_name(*WORLD.fault), receipt_name(*WORLD.control)
OF_FAULT = rf"{re.escape(FAULT)}|\b{case_id(*WORLD.fault)}\b"
OF_CONTROL = rf"{re.escape(CONTROL)}|\b{case_id(*WORLD.control)}\b"
OF_BLOCK_3 = r"(?i)\bblock\W{0,3}3\b|\b3-\d-\d+\b"
LEDGER, REPLAYED = r"blocks\.jsonl", r"replayed\.json"
DEEP = b"[" * 200000


def in_row(change):
    """Change block 3 before its checksum is made."""
    return lambda rows: change(next(row for row in rows if row["block"] == 3)) and None


def field(key, value):
    """Give block 3 another value; a function is given the old value."""
    return in_row(lambda row: row.update({key: value(row[key]) if callable(value) else value}))


def scenario(slot, value):
    return in_row(lambda row: row["scenarios"].__setitem__(slot, value(row["scenarios"]) if callable(value) else value))


def in_line(old, new):
    """Change the finished text of block 3, checksum and all."""
    def change(lines):
        at = next(i for i, line in enumerate(lines) if line.startswith(b'{"block":3,'))
        assert old in lines[at], old
        lines[at] = lines[at].replace(old, new, 1)
    return change


def item(at, value):
    return lambda old: old[:at] + (value if isinstance(old, str) else [value]) + old[at + 1:]


def flip(text):
    return text[:-1] + ("0" if text[-1] != "0" else "1")


def put(*path_and_value, name=FAULT):
    """Set one value deep inside a receipt before its checksum is made."""
    *path, last, value = path_and_value

    def change(receipts):
        at = receipts[name]
        for key in path:
            at = at[key]
        at[last] = value(at[last]) if callable(value) else value
    return change


def rename(old, new):
    return lambda receipts: receipts.update({new: receipts.pop(old)})


def reseal(files):
    """A receipt changed later, with a fresh checksum: only the journal can tell."""
    files[FAULT] = json.dumps(sealed({**json.loads(files[FAULT]), "started": "2027-01-01T00:00:00Z"}, "sha256")).encode()


def in_run(key, value):
    """Change the listed run of the planted fault in replayed.json."""
    def change(replayed):
        run = next(r for r in replayed["runs"] if (r["block"], r["run"]) == WORLD.fault)
        run[key] = value(run[key]) if callable(value) else value
    return change


def extra_run(**fields):
    def change(replayed):
        run = {**copy.deepcopy(replayed["runs"][0]), **fields}
        replayed["runs"].append(run)
        replayed["failures_replayed" if run["unsafe"][0] else "safe_runs_replayed"] += 1
    return change


def negative_run(replayed):
    """Run -1 with the facts of run 124: a careless index finds it."""
    extra_run(**{**WORLD.listed(3, 124), "run": -1})(replayed)


def finished(change):
    """Change the finished journal line of the planted fault."""
    def edit(journal):
        at = next(i for i, line in enumerate(journal) if line["event"] == "finished" and line["case"] == case_id(*WORLD.fault))
        change(journal, at)
    return edit


def unpublished(receipts):
    free = next((3, run) for run in range(25, 125) if (3, run) not in WORLD.published)
    WORLD.receipt[free] = "agrees"
    receipts[receipt_name(*free)] = WORLD.receipt_for(free, receipts[FAULT]["bound_to"])
    del WORLD.receipt[free]


class Joins(GapCase):
    def test_receipts_that_belong_to_something_else(self):
        block, run = WORLD.fault
        table = [("unpublished case", "receipts", unpublished, [r"0003-\d-\d\d\.json|\b3-\d-\d+\b"]),
                 ("wrong file name", "receipts", rename(FAULT, "9999-1-01.json"), [rf"9999-1-01\.json|{OF_FAULT}"]),
                 ("name without zeros", "receipts", rename(FAULT, case_id(block, run) + ".json"), [OF_FAULT]),
                 ("control with a fault flight", "receipts", put("flights", "fault", WORLD.flown(*WORLD.fault), name=CONTROL), [OF_CONTROL]),
                 ("format 2", "receipts", put("format", 2), [OF_FAULT]),
                 ("format true", "receipts", put("format", True), [OF_FAULT]),
                 ("unknown outcome", "receipts", put("outcome", "fine"), [OF_FAULT]),
                 ("agrees with an error", "receipts", put("error", "stopped"), [OF_FAULT]),
                 ("agrees with a problem", "receipts", put("problems", ["nees differs"]), [OF_FAULT]),
                 ("extra flight", "receipts", put("flights", "third", WORLD.flown(block, run)), [OF_FAULT]),
                 ("wrong twin run", "receipts", put("flights", "control", "run", (run + 1) % 25), [OF_FAULT]),
                 ("wrong fault run", "receipts", put("flights", "fault", "run", run + 25), [OF_FAULT])]
        for key, wrong in (("id", "3-3-3"), ("block", block + 1), ("slot", 2), ("slot", True), ("index", 4), ("run", run + 1),
                           ("estimator", "ekf"), ("seed", f"tiny-1/{block}/4"), ("scenario", WORLD.rows[block]["scenarios"][0])):
            table.append((f"case {key} {wrong}", "receipts", put("case", key, wrong), [FAULT]))
        for name in ("blocks.jsonl", "campaign.json", "replayed.json"):
            table.append((f"other {name}", "receipts", put("bound_to", f"{name} SHA-256", sha("other")), [OF_FAULT]))
        for flight in ("control", "fault"):
            table.append((f"no {flight} flight", "receipts",
                          lambda receipts, flight=flight: receipts[FAULT]["flights"].pop(flight) and None, [OF_FAULT]))
            for path, wrong in ((("recorded", "unsafe"), lambda v: not v), (("recorded", "misled"), lambda v: not v),
                                (("recorded", "false_alarm"), lambda v: not v), (("recorded", "unsafe"), int),
                                (("recorded", "detection"), lambda v: "missed" if v == "none" else "none"),
                                (("recorded", "vertical_at_s"), lambda v: 91.5), (("recorded", "vertical_at_s"), lambda v: False),
                                (("recorded", "replay_sha256"), flip), (("command", "replay_sha256"), flip)):
                table.append((f"{flight} {path}", "receipts", put("flights", flight, *path, wrong), [OF_FAULT]))
        self.check_table(WORLD, table)

    def test_journal_and_receipt_must_tell_the_same(self):
        repeat_changed = lambda **new: finished(lambda journal, at: journal.append({**journal[at], **new}))
        self.check_table(WORLD, [
            ("no finished line", "journal", finished(lambda journal, at: journal.pop(at) and None), [OF_FAULT]),
            ("another checksum", "journal", finished(lambda j, at: j[at].update(receipt_sha256=sha("x"))), [OF_FAULT]),
            ("another outcome", "journal", finished(lambda j, at: j[at].update(outcome="disagrees")), [OF_FAULT]),
            ("a later line with another checksum", "journal", repeat_changed(receipt_sha256=sha("x")), [OF_FAULT]),
            ("a later line with another outcome", "journal", repeat_changed(outcome="did not finish"), [OF_FAULT]),
            ("finished, not published", "journal", repeat_changed(case="3-0-99"), [r"journal\.jsonl", "3-0-99"]),
            ("finished, case is a list", "journal", repeat_changed(case=[3]), [r"journal\.jsonl"])])

    def test_the_last_finished_line_wins(self):
        earlier = finished(lambda journal, at: journal.insert(1, {**journal[at], "outcome": "disagrees", "receipt_sha256": sha("x")}))
        folder = self.place(WORLD, "journal", earlier)
        self.assertEqual(self.report(folder).returncode, 0)
        self.check_against_recount(folder)

    def test_replayed_runs_must_be_those_of_the_ledger(self):
        again = lambda replayed: extra_run(**next(r for r in replayed["runs"] if (r["block"], r["run"]) == WORLD.fault))(replayed)
        named = [REPLAYED, OF_FAULT]
        table = [("listed twice", "replayed", again, named),
                 ("unknown block", "replayed", extra_run(block=999, run=3), [REPLAYED, "999"]),
                 ("unknown run", "replayed", extra_run(block=3, run=125), [REPLAYED, r"\b3\b"]),
                 ("negative run", "replayed", negative_run, [REPLAYED, r"\b3\b"]),
                 ("run is text", "replayed", in_run("run", str), [REPLAYED]),
                 ("block is a list", "replayed", in_run("block", []), [REPLAYED]),
                 ("wrong hash", "replayed", in_run("replay_sha256", flip), named),
                 ("wrong estimator", "replayed", in_run("filter", "ekf"), named),
                 ("wrong scenario", "replayed", in_run("scenario", "flight:start=60,length=20"), named),
                 ("wrong seed", "replayed", in_run("seed", "tiny-1/0/0"), named),
                 ("wrong misled", "replayed", in_run("misled", lambda v: [not v[0], v[1]]), named),
                 ("wrong unsafe", "replayed", in_run("unsafe", lambda v: [not v[0], v[1]]), named),
                 ("unsafe is no list", "replayed", in_run("unsafe", True), named),
                 ("mismatched ledger fingerprint", "replayed", lambda r: r.update(blocks_sha256=sha("other")), [REPLAYED, "blocks_sha256"]),
                 ("wrong code", "replayed", lambda r: r.update(code_sha256=sha("other")), [REPLAYED]),
                 ("wrong failures", "replayed", lambda r: r.update(failures_replayed=r["failures_replayed"] + 1), [REPLAYED]),
                 ("wrong safe runs", "replayed", lambda r: r.update(safe_runs_replayed=0), [REPLAYED]),
                 ("runs is a dict", "replayed", lambda r: r.update(runs={}), [REPLAYED]),
                 ("no runs", "replayed", lambda r: r.pop("runs") and None, [REPLAYED]),
                 ("a list", "replayed", lambda r: [r], [REPLAYED]),
                 ("cut off", "replayed bytes", lambda data: data[:-20], [REPLAYED]),
                 ("a repeated key", "replayed bytes", lambda data: data.replace(b"{", b'{"runs": [],', 1), [REPLAYED])]
        self.check_table(WORLD, table)

    def test_at_most_forty_lines(self):
        world = World(22, crossed=30, safe=30)
        change = lambda receipts: [r["bound_to"].update({"blocks.jsonl SHA-256": sha("other")}) for r in receipts.values()] and None
        self.check_refused(self.place(world, "receipts", change), r"\d{4}-\d-\d\d\.json|\d+-\d-\d+")


class CorruptRecords(GapCase):
    def test_ledger(self):
        block_3, only_file, nan = [LEDGER, OF_BLOCK_3], [LEDGER], float("nan")
        drop = lambda rows: [row for row in rows if row["block"] != 3]
        flight = lambda texts: texts[0]
        table = [
            ("last line cut off", "ledger lines", lambda lines: lines[:-1] + [lines[-1][:-40]], only_file),
            ("a flag turned, old checksum", "ledger lines", in_line(b'"misled":"', b'"misled":"1'), block_3),
            ("a value changed, old checksum", "ledger lines", in_line(b"1.25", b"1.26"), block_3),
            ("a repeated key", "ledger lines", in_line(b'{"block":3,', b'{"block":3,"block":3,'), only_file),
            ("invalid UTF-8", "ledger lines", in_line(b'"scenarios":["', b'"scenarios":["\xff'), only_file),
            ("no checksum", "ledger lines", in_line(b'"row_sha256"', b'"row_sha255"'), block_3),
            ("a list", "ledger lines", lambda lines: lines + [b"[]"], only_file),
            ("a number", "ledger lines", lambda lines: lines + [b"7"], only_file),
            ("very deep", "ledger lines", lambda lines: lines + [DEEP], only_file),
            ("a repeated block", "rows", lambda rows: rows + [r for r in rows if r["block"] == 3], block_3),
            ("a missing block", "rows", drop, block_3),
            ("block out of range", "rows", lambda rows: rows + [{**rows[0], "block": 12}], [LEDGER, r"\b12\b"]),
            ("block below 0", "rows", lambda rows: rows + [{**rows[0], "block": -1}], [LEDGER, r"-1\b"]),
            ("block is text", "rows", field("block", "3"), only_file), ("block is a list", "rows", field("block", [3]), only_file),
            ("block is true", "rows", lambda rows: [{**r, "block": True} if r["block"] == 1 else r for r in rows], only_file),
            ("another estimator", "rows", field("filter", "loose_ekf"), block_3), ("filter is a dict", "rows", field("filter", {}), block_3),
            ("no fault in slot 1", "rows", scenario(1, flight), block_3),
            ("a fault in slot 0", "rows", scenario(0, lambda t: "jump:size=9+" + t[0]), block_3),
            ("another flight", "rows", scenario(2, "jump:size=9+flight:start=61.5,length=21.5"), block_3),
            ("flight is not last", "rows", scenario(1, lambda t: t[0] + "+jump:size=9"), block_3),
            ("no flight", "rows", scenario(1, "jump:size=9"), block_3),
            ("a setting no flight has", "rows", in_row(lambda row: row.update(scenarios=[t + ",wind=3" for t in row["scenarios"]])), block_3),
            ("no start", "rows", in_row(lambda row: row.update(scenarios=[re.sub("start=[0-9.]+,?", "", t).rstrip(",") for t in row["scenarios"]])), block_3),
            ("four families", "rows", scenario(1, lambda t: "jump+drift+loss+replay+" + t[0]), block_3)]
        for part in ("wind", "", "jump+jump:size=9", "jump:size=9,size=9", "jump:size=nan", "jump:size=inf", "jump:size=1e999",
                     "jump:size=", "jump:size", "jump:size=big", "jump:size=1_0", "jump:size= 9", "jump:size=\uff19", "jump:colour=3", "loss:size=9"):
            table.append((f"part {part!r}", "rows", scenario(1, lambda t, part=part: f"{part}+{t[0]}"), block_3))
        for key, wrong in (
                ("scenarios", "abcde"), ("scenarios", {}), ("scenarios", lambda v: v[:4]), ("scenarios", item(1, 5)), ("scenarios", 5),
                ("unsafe", lambda v: v[:-1]), ("unsafe", item(4, "2")), ("unsafe", item(4, "\uff11")), ("unsafe", list), ("unsafe", 0),
                ("misled", lambda v: v + "0"), ("misled", None), ("false_alarm", item(0, " ")), ("detection", item(9, "4")),
                ("detection", item(9, "\u00b2")), ("detection", 3), ("replay_sha256", lambda v: v[:-1]), ("replay_sha256", item(0, 5)),
                ("replay_sha256", item(0, "A" * 64)), ("replay_sha256", item(0, "a" * 63)), ("replay_sha256", item(0, "a" * 64 + "\n")),
                ("replay_sha256", {}), ("vertical_at_s", lambda v: v[:-1]), ("vertical_at_s", item(5, "91.4")),
                ("vertical_at_s", item(5, True)), ("vertical_at_s", "x" * 125), ("vertical_at_s", None)):
            table.append((f"{key} {str(wrong)[:12]}", "rows", field(key, wrong), block_3))
        for word in (nan, float("inf"), -float("inf")):
            table.append((f"{word}", "rows", field("vertical_at_s", item(5, word)), only_file))
        table += [(f"no {key}", "rows", in_row(lambda row, key=key: row.pop(key) and None), block_3) for key in (
            "filter", "scenarios", "unsafe", "misled", "false_alarm", "detection", "replay_sha256", "vertical_at_s")]
        self.check_table(WORLD, table)

    def test_a_number_too_large_to_be_finite(self):
        """1e999 is valid JSON that Python reads as infinity, so only the finite check can refuse it."""
        def change(lines):
            at = next(i for i, line in enumerate(lines) if line.startswith(b'{"block":3,'))
            row = json.loads(lines[at])
            row["vertical_at_s"][5] = float("inf")
            lines[at] = json.dumps(sealed(row, "row_sha256"), separators=(",", ":")).encode().replace(b"Infinity", b"1e999")
        self.check_refused(self.place(WORLD, "ledger lines", change), LEDGER, OF_BLOCK_3)

    def test_campaign(self):
        only_file = [r"campaign\.json"]
        table = [(f"{key} = {wrong!r}", "campaign", lambda config, key=key, wrong=wrong: config.update({key: wrong}), only_file)
                 for key, wrong in (("kind", "gps"), ("state", "running"), ("target_runs", 1501), ("target_blocks", "12"),
                                    ("target_blocks", 12.5), ("seeds_per_block", None), ("faults_per_seed", [4]))]
        table += [(f"no {key}", "campaign", lambda config, key=key: config.pop(key) and None, only_file)
                  for key in ("kind", "state", "target_runs", "target_blocks")]
        table += [(name, "campaign bytes", change, only_file) for name, change in (
            ("cut off", lambda data: data[:-5]), ("empty", lambda data: b" "), ("a list", lambda data: b"[]"),
            ("very deep", lambda data: DEEP), ("NaN", lambda data: data.replace(b"50.0", b"NaN")),
            ("invalid UTF-8", lambda data: data.replace(b"tiny", b"t\xffny")),
            ("a repeated key", lambda data: data.replace(b"{", b'{"state": "complete",', 1)))]
        self.check_table(WORLD, table)

    def test_receipts_and_journal(self):
        change_receipt = lambda change: lambda files: files.update({FAULT: change(files[FAULT])})
        table = [("changed, old checksum", "receipt files", change_receipt(lambda d: d.replace(b"2250", b"2251", 1)), [OF_FAULT]),
                 ("changed, new checksum", "receipt files", reseal, [OF_FAULT]),
                 ("cut off", "receipt files", change_receipt(lambda d: d[:-9]), [OF_FAULT]),
                 ("empty", "receipt files", change_receipt(lambda d: b""), [OF_FAULT]),
                 ("a list", "receipt files", change_receipt(lambda d: b"[]"), [OF_FAULT]),
                 ("no case", "receipt files", change_receipt(lambda d: b"{}"), [OF_FAULT]),
                 ("very deep", "receipt files", change_receipt(lambda d: DEEP), [OF_FAULT]),
                 ("invalid UTF-8", "receipt files", change_receipt(lambda d: d.replace(b"arm64", b"arm\xff4")), [OF_FAULT]),
                 ("a repeated key", "receipt files", change_receipt(lambda d: d.replace(b"{", b'{"format":1,', 1)), [OF_FAULT]),
                 ("NaN", "receipts", put("flights", "control", "samples", float("nan")), [OF_FAULT]),
                 ("bad line", "journal lines", lambda lines: lines + [b'{"event":"fin'], [r"journal\.jsonl"]),
                 ("bad UTF-8 line", "journal lines", lambda lines: lines + [b'{"event":"\xff"}'], [r"journal\.jsonl"]),
                 ("repeated key in a line", "journal lines", lambda lines: lines + [b'{"event":"a","event":"a"}'], [r"journal\.jsonl"])]
        table += [(f"{path} = {wrong!r}", "receipts", put(*path, wrong), [OF_FAULT]) for path, wrong in (
            (("case",), []), (("case",), None), (("bound_to",), "x"), (("flights",), []), (("flights", "fault"), None),
            (("flights", "control", "recorded"), []), (("flights", "control", "command"), 5), (("outcome",), ["agrees"]),
            (("problems",), None))]
        self.check_table(WORLD, table)

    def test_unreadable_receipts(self):
        folder = self.place(WORLD)
        path = folder / "acceptance" / "receipts" / FAULT
        path.unlink()
        path.mkdir()
        self.check_refused(folder, OF_FAULT)
        if hasattr(os, "geteuid") and os.geteuid():
            folder = self.place(WORLD)
            path = folder / "acceptance" / "receipts" / FAULT
            path.chmod(0)
            done = self.report(folder)
            path.chmod(0o600)
            self.assertEqual((done.returncode, os.listdir(str(folder / "out"))), (1, []), done.err)
            self.assertRegex(done.err, OF_FAULT)

    def test_odd_inputs_never_crash(self):
        """METHOD.md does not say what these give, so only: a tidy end, and nothing half-written."""
        config = lambda **new: lambda config: config.update(new)
        table = [("no filters", "campaign", config(filters=[])), ("filters is text", "campaign", config(filters="ekf")),
                 ("unknown estimator", "campaign", config(filters=["ekf"])), ("no mix", "campaign", config(mix={})),
                 ("mix is a list", "campaign", config(mix=[])), ("name is a number", "campaign", config(name=5)),
                 ("half a character in the name", "campaign", config(name="a\ud800")), ("no limit", "campaign", config(limit_m=None)),
                 ("strength 0 on a log scale", "rows", scenario(1, lambda t: "jump:size=0+" + t[0])),
                 ("strength below 0 on a log scale", "rows", scenario(1, lambda t: "altitude:accel=-1+" + t[0])),
                 ("a journal line that is a number", "journal lines", lambda lines: lines + [b"5"])]
        for name, stage, change in table:
            with self.subTest(name):
                folder = self.place(WORLD, stage, change)
                code, written = self.report(folder).returncode, sorted(os.listdir(str(folder / "out")))
                self.assertIn((code, written), [(1, []), (2, []), (0, sorted(OUTPUTS)), (3, sorted(OUTPUTS))])
        for name in ("campaign/campaign.json", "campaign/blocks.jsonl", "campaign/replayed.json", "acceptance/journal.jsonl"):
            with self.subTest(f"no {name}"):
                folder = self.place(WORLD)
                (folder / name).unlink()
                self.assertIn(self.report(folder).returncode, (1, 2))
                self.assertEqual(os.listdir(str(folder / "out")), [])


class Proposal(GapCase):
    def test_rules_hold_row_by_row(self):
        """The rules of the draw checked one by one, without the recount's own selection."""
        world = World(31, blocks=20)
        world.receipt[world.other_fault] = "missing"  # still taken
        folder, draws = self.place(world), {}
        for target, label in ((3, "one"), (3, "two"), (12, "one")):
            self.assertEqual(self.report(folder, "--target", target, "--label", label).returncode, 3)
            recount, got = self.check_against_recount(folder, target, label)
            rows = self.read_json(folder / "out" / "next-sample.json")["rows"]
            draws[target, label] = [row["case"] for row in rows]
            taken = {(b, r) for b, run in world.published for r in (run, run % 25)}
            hashes = [world.rows[r["block"]]["replay_sha256"][r["run"]] for r in rows]
            seeds = [(r["block"], r["index"]) for r in rows]
            self.assertEqual((len(set(seeds)), len(set(hashes))), (len(rows), len(rows)))
            self.assertFalse(set(seeds) & {(b, r % 25) for b, r in taken})
            self.assertFalse(set(hashes) & {world.rows[b]["replay_sha256"][r] for b, r in taken})
            first = {}
            for row in world.rows:
                for run, value in enumerate(row["replay_sha256"]):
                    first.setdefault(value, (row["block"], run))
            for row, value in zip(rows, hashes):
                b, run, ledger = row["block"], row["run"], world.rows[row["block"]]
                self.assertEqual(first[value], (b, run))
                self.assertEqual((row["replay_sha256"], row["estimator"], row["scenario"], row["seed"], run, row["case"]),
                                 (value, ledger["filter"], ledger["scenarios"][row["slot"]], f"tiny-1/{b}/{row['index']}",
                                  row["slot"] * 25 + row["index"], case_id(b, run)))
                self.assertEqual(row["outcome"], OUTCOMES[(ledger["unsafe"][run] == "1") + 2 * (ledger["vertical_at_s"][run] is not None)])
            fresh = [row["block"] for row in rows if not row["shares_block"]]
            self.assertEqual(len(set(fresh)), len(fresh))
            self.assertFalse(set(fresh) & {b for b, _ in world.published})
            short = {tuple(s[k] for k in MATRIX_COLUMNS[:3]): s["short"] for s in got["next_sample"]["shortfalls"]}
            for cell in got["matrix"]["cells"]:
                key, checked = tuple(cell[k] for k in MATRIX_COLUMNS[:3]), cell["sampled"] + cell["paired"]
                need = max(0, min(target, cell["population"]) - checked)
                self.assertEqual(cell["proposed"] + short.get(key, 0), need, key)
        self.assertNotEqual(draws[3, "one"], draws[3, "two"])


class DeterminismAndSafety(GapCase):
    def test_same_bytes_again_and_inputs_untouched(self):
        folder = self.place(World(41))
        before = snapshot(folder / "campaign"), snapshot(folder / "acceptance")
        (folder / "out" / "mine.txt").write_text("mine")
        victim = folder / "victim.txt"
        victim.write_text("not an output")
        (folder / "out" / "coverage.json").symlink_to(victim)  # a new file must take its place
        self.assertEqual(self.report(folder, hash_seed="1").returncode, 0)
        first = {name: (folder / "out" / name).read_bytes() for name in OUTPUTS}
        self.assertEqual((victim.read_text(), (folder / "out" / "mine.txt").read_text()), ("not an output", "mine"))
        self.assertEqual(sorted(os.listdir(str(folder / "out"))), sorted([*OUTPUTS, "mine.txt"]))
        self.assertEqual(self.report(folder, hash_seed="2").returncode, 0)
        (folder / "again").mkdir()
        done = self.run_program("--campaign", "campaign", "--acceptance", "acceptance", "--out", "again", cwd=folder)
        self.assertEqual(done.returncode, 0)
        for out in ("out", "again"):
            self.assertEqual(first, {name: (folder / out / name).read_bytes() for name in OUTPUTS})
        self.assertEqual(before, (snapshot(folder / "campaign"), snapshot(folder / "acceptance")))
        for name, data in first.items():
            self.assertNotIn(str(folder).encode(), data, name)
            self.assertNotIn(str(Path.home()).encode(), data, name)

    def test_order_of_ledger_lines_does_not_matter(self):
        world, results = World(42), []
        for order in (sorted(world.order), sorted(world.order, reverse=True), world.order):
            world.order = order
            folder = self.place(world)
            self.assertEqual(self.report(folder).returncode, 0)
            data = [self.read_json(folder / "out" / name) for name in ("coverage.json", "next-sample.json")]
            hashes = [part.pop("inputs")["blocks.jsonl"] for part in data]
            results.append((data, [(folder / "out" / name).read_bytes() for name in OUTPUTS if name.endswith("csv")], hashes))
        self.assertEqual(results[0][:2], results[1][:2])
        self.assertEqual(results[0][:2], results[2][:2])
        self.assertNotEqual(results[0][2], results[1][2])

    def test_out_must_not_touch_the_inputs(self):
        folder = self.place(World(43))
        (folder / "link").symlink_to(folder / "campaign")
        outs = ["campaign", "acceptance", "campaign/new", "acceptance/receipts", "acceptance/receipts/new/deeper", "link", "link/new",
                "out/../campaign"]
        if (folder / "CAMPAIGN").exists():  # a file system that ignores case
            outs.append("CAMPAIGN")
        before = snapshot(folder)
        for out in outs:
            with self.subTest(out):
                self.assertEqual(self.report(folder, out=out).returncode, 2)
                self.assertEqual(before, snapshot(folder))

    def test_wrong_usage(self):
        folder = self.place(World(43))
        for more in (["--target", "0"], ["--target", "101"], ["--target", "-3"], ["--target", "three"], ["--target", "2.5"],
                     ["--label", ""], ["--label", "a b"], ["--label", "a/b"], ["--label", "a\n"], ["--label", "<b>"], ["--nonsense"]):
            with self.subTest(more):
                done = self.report(folder, *more)
                self.assertEqual((done.returncode, os.listdir(str(folder / "out"))), (2, []))
                self.assertTrue(done.err.strip())
        self.assertEqual(self.run_program().returncode, 2)
        for target in ("1", "100"):
            self.assertEqual(self.report(folder, "--target", target).returncode, 0)
            self.check_against_recount(folder, int(target))


class Page(GapCase):
    def shared_leaves(self, page, coverage):
        """Pairs of values that sit at the same place in a part of the page's data and of coverage.json."""
        if isinstance(page, dict) and isinstance(coverage, dict):
            for key in set(page) & set(coverage):
                yield from self.shared_leaves(page[key], coverage[key])
        elif isinstance(page, list) and isinstance(coverage, list):
            self.assertEqual(len(page), len(coverage))
            for pair in zip(page, coverage):
                yield from self.shared_leaves(*pair)
        elif not isinstance(page, (dict, list)) and not isinstance(coverage, (dict, list)):
            yield page, coverage

    def test_the_page_shows_the_numbers_of_coverage_json(self):
        folder = self.place(World(51))
        self.assertEqual(self.report(folder).returncode, 0)
        page, coverage = (folder / "out" / "report.html").read_text("utf-8"), self.read_json(folder / "out" / "coverage.json")
        parts = {**coverage["matrix"], **coverage["identity"], **coverage["next_sample"], **coverage}

        def walk(value):
            for key, inner in value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ():
                if key in ("cells", "counts", "runs_in", "strata", "rates", "design", "evidence", "cases", "rows", "shortfalls"):
                    for shown, known in self.shared_leaves(inner, parts[key]):
                        self.assertEqual(shown, known, key)
                walk(inner)
        for script in re.findall(r"<script[^>]*>(.*?)</script>", page, re.S):
            try:
                data = json.loads(script)
            except ValueError:
                continue  # code, not data
            walk(data)
        text = re.sub(r"<[^>]+>", " ", re.sub(r"(?s)<(script|style).*?</\1>", " ", page)).replace(",", "")
        for number in (coverage["identity"]["population"]["runs"], coverage["identity"]["evidence"]["published"],
                       coverage["matrix"]["counts"]["gap"], coverage["matrix"]["runs_in"]["gap"], coverage["next_sample"]["count"]):
            self.assertRegex(text, rf"\b{number}\b")

    def test_a_hostile_campaign_name_stays_text(self):
        folder = self.place(World(52, name="</script><img src=x onerror=alert(1)>"))
        if self.report(folder).returncode == 0:  # refusing such a name would be fine too
            self.assertNotIn("<img", (folder / "out" / "report.html").read_text("utf-8"))


@unittest.skipUnless(os.environ.get("GAP_CAMPAIGN") and os.environ.get("GAP_ACCEPTANCE"), "GAP_CAMPAIGN and GAP_ACCEPTANCE are not set")
class RealArchive(GapCase):
    def test_the_real_campaign_agrees_with_the_recount(self):
        folder = self.tmp / "real"
        folder.mkdir()
        (folder / "out").mkdir()
        for name in ("campaign", "acceptance"):
            (folder / name).symlink_to(Path(os.environ[f"GAP_{name.upper()}"]).resolve())
        state = lambda: [(p.name, p.stat().st_mtime_ns, p.stat().st_size) for name in ("campaign", "acceptance", "acceptance/receipts")
                         for p in sorted((folder / name).iterdir())]
        before = state()
        self.assertIn(self.report(folder, timeout=600).returncode, (0, 3))
        self.assertEqual(before, state())
        self.check_against_recount(folder)


if __name__ == "__main__":
    unittest.main()
