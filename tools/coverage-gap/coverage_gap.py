#!/usr/bin/env python3
"""Which parts of the million-run campaign do its checked cases cover? METHOD.md defines every term and rule."""
import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
from bisect import bisect_left, bisect_right
from collections import Counter
from itertools import accumulate, islice, product
from pathlib import Path
from typing import NamedTuple

ESTIMATORS = ("monitored_ekf", "loose_ekf", "dead_reckoning")
FAULTS = {  # family: (the setting that measures its strength, its value when left out)
    "drift": ("speed", 3.0), "jump": ("size", 100.0), "replay": ("delay", 30.0), "loss": ("lost", 5.0),
    "altitude": ("accel", 0.01), "gyro_bias": ("size", 20.0), "accel_bias": ("size", 5.0),
    "gyro_scale": ("size", 1000.0), "gyro_stuck": ("lasts", 1.0), "imu_noise": ("times", 10.0)}
FLIGHT = {"gust": 1.0, "speed": 0.0, "imu": 1.0}
FLIGHT_SETTINGS = {*FLIGHT, "start", "length"}
THIRDS = ("low", "middle", "high")
YES_NO = ("no", "yes")
OUTCOMES = ("neither", "sideways", "height", "both")  # position = crossed sideways + 2 x crossed in height
DETECTIONS = ("none", "detected", "missed", "alarmed_before_onset")
RECEIPT_OUTCOMES = ("agrees", "disagrees", "did not finish")
STATUSES = ("absent", "gap", "paired_only", "thin", "covered")
MEASURES = ("sideways", "height", "overconfident", "false_alarm")  # the first four marks of a run
LEVELS = {
    "estimator": ESTIMATORS,
    "condition": ("control", "control_poor_imu", *FAULTS, "two_faults", "three_faults"),
    "outcome": OUTCOMES,
    "family": tuple(FAULTS),
    "strength": tuple(f"{family}:{third}" for family in FAULTS for third in THIRDS),
    "overconfident": ("yes", "no"),
    "false_alarm": ("yes", "no"),
    "detection": DETECTIONS,
    "airspeed": ("by_seed", "30-45", "45-60", "60-75"),
    "imu": ("datasheet", "to_3x", "over_3x"),
    "gust": ("under_0.65", "0.65-1.4", "over_1.4"),
    "start": ("60-100", "100-140", "140-180"),
    "length": ("20-75", "75-130", "130-185", "185-240")}
CELLS = tuple(product(ESTIMATORS, LEVELS["condition"], OUTCOMES))
MATRIX_COLUMNS = ("estimator", "condition", "outcome", "population", "sampled", "paired", "expected", "proposed",
                  "status")
SAMPLE_COLUMNS = ("case", "block", "slot", "index", "run", "estimator", "condition", "outcome", "seed", "scenario",
                  "replay_sha256", "clean_twin_run", "eligible_in_cell", "reason", "shares_block")
CASE_COLUMNS = ("case", "block", "slot", "index", "run", "estimator", "condition", "outcome", "scenario", "seed")
FLIGHT_FACTS = ("replay_sha256", "unsafe", "misled", "false_alarm", "detection", "vertical_at_s")
HEX64 = re.compile("[0-9a-f]{64}")
NUMBER = re.compile(r"-?[0-9]+(\.[0-9]+)?(e-?[0-9]+)?")
SHOWN = 40


class Refused(Exception):
    """An input that cannot be used at all; the text names it."""


class Campaign(NamedTuple):
    name: str
    blocks: int
    slots: int
    seeds: int
    filters: list
    ranges: dict
    settings: dict  # {family: the settings the campaign gave it}
    code_sha256: str
    limits: dict

    def case(self, block, run):
        return f"{block}-{run // self.seeds}-{run % self.seeds}"


class Traits(NamedTuple):
    """What a scenario says about every run that flies it."""
    faults: tuple
    flight: str
    condition: str
    levels: tuple


class Block(NamedTuple):
    estimator: str
    scenarios: list
    traits: list
    hashes: list
    vertical_at_s: list
    marks: tuple  # five texts, one character a run: unsafe, height, misled, false_alarm, detection

    def marks_of(self, run):
        return tuple(text[run] for text in self.marks)


class Ledger(NamedTuple):
    campaign: Campaign
    blocks: dict  # {number: Block, or None for a refused row}

    def facts(self, block, run):
        """Everything the ledger says about one run."""
        record, (slot, index) = self.blocks[block], divmod(run, self.campaign.seeds)
        marks = record.marks_of(run)
        return {"case": self.campaign.case(block, run), "block": block, "slot": slot, "index": index, "run": run,
                "estimator": record.estimator, "condition": record.traits[slot].condition,
                "outcome": outcome_of(marks), "scenario": record.scenarios[slot],
                "seed": f"{self.campaign.name}/{block}/{index}", "replay_sha256": record.hashes[run],
                "unsafe": marks[0] == "1", "misled": marks[2] == "1", "false_alarm": marks[3] == "1",
                "detection": DETECTIONS[int(marks[4])], "vertical_at_s": record.vertical_at_s[run]}


def outcome_of(marks):
    return OUTCOMES[int(marks[0]) + 2 * int(marks[1])]


# Reading and checking

def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def unique_keys(pairs):
    found = dict(pairs)
    if len(found) < len(pairs):
        raise ValueError("a key is repeated")
    return found


def refuse_constant(word):
    raise ValueError(f"{word} is not JSON")


def parse(raw, where):
    """The JSON object in these bytes, read strictly."""
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_keys, parse_constant=refuse_constant)
    except (ValueError, RecursionError) as error:
        raise Refused(f"{where}: {error}")
    if not isinstance(data, dict):
        raise Refused(f"{where}: not a JSON object")
    return data


def read_lines(path, inputs, problems, offsets=None):
    """Stream a .jsonl file as (where, object) and leave the SHA-256 of the file in inputs."""
    digest = hashlib.sha256()
    with open(path, "rb") as lines:
        offset = 0
        for number, line in enumerate(lines, 1):
            if offsets is not None:
                offsets.append((offset, len(line), hashlib.sha256(line).digest()))
                offset += len(line)
            digest.update(line)
            where = f"{path.name} line {number}"
            try:
                yield where, parse(line, where)
            except Refused as error:
                problems.append(str(error))
    inputs[path.name] = digest.hexdigest()


def is_sealed(data, key):
    """Whether data[key] is the SHA-256 of the canonical form of everything else in data."""
    rest = {name: value for name, value in data.items() if name != key}
    try:
        text = json.dumps(rest, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, RecursionError):
        return False
    return data.get(key) == sha256(text.encode("utf-8"))


def is_whole(value, limit):
    return type(value) is int and 0 <= value < limit


def is_number(value):
    return type(value) in (int, float) and abs(value) <= sys.float_info.max


def is_text(value):
    return isinstance(value, str) and value.isprintable()


def is_list(value, size, test):
    return isinstance(value, list) and len(value) == size and all(map(test, value))


def shown(value):
    """A value from an input, short enough for a message."""
    return str(value)[:SHOWN] if value is None or isinstance(value, (int, float, str)) else f"a {type(value).__name__}"


def as_dict(value):
    return value if isinstance(value, dict) else {}


def failures(*checks):
    return [text for holds, text in checks if not holds]


def mismatches(data, truth):
    """Say which values of truth data does not hold. 1 is not true, and a missing key is not null."""
    return [f"{key} is not {json.dumps(value)}" for key, value in truth.items()
            if key not in data or data[key] != value or isinstance(data[key], bool) != isinstance(value, bool)]


def read_ranges(mix):
    """{family: (low, high, scale)} for the setting that measures its strength, and {family: its settings}."""
    ranges, settings = {}, {"flight": FLIGHT_SETTINGS}
    for family, (setting, _) in FAULTS.items():
        try:
            low, high, scale = ranges[family] = mix[family][1][setting]
            settings[family] = set(mix[family][1])
            usable = is_number(low) and is_number(high) and low < high and (
                scale == "even" or scale == "log" and low > 0)
        except (KeyError, IndexError, TypeError, ValueError):
            usable = False
        if not usable:
            raise Refused(f"campaign.json: mix has no usable range for {family} {setting}")
    return ranges, settings


def read_campaign(raw, problems):
    data = parse(raw, "campaign.json")
    blocks, faults, seeds, runs = counts = [
        data.get(key) for key in ("target_blocks", "faults_per_seed", "seeds_per_block", "target_runs")]
    filters, limits = data.get("filters"), {"horizontal": data.get("limit_m"), "vertical": data.get("vertical_limit_m")}
    whole = all(type(count) is int and count > 0 for count in counts)
    wrong = mismatches(data, {"kind": "navigation-only", "state": "complete"}) + failures(
        (whole, "target_blocks, faults_per_seed, seeds_per_block and target_runs are not whole numbers above 0"),
        (not whole or blocks * (faults + 1) * seeds == runs,
         "target_blocks x (faults_per_seed + 1) x seeds_per_block is not target_runs"),
        (isinstance(filters, list) and filters and all(name in ESTIMATORS for name in filters),
         "filters is not a list of known estimators"),
        (is_text(data.get("name")) and data["name"], "name is not a plain text"),
        (is_text(data.get("code_sha256")), "code_sha256 is not a plain text"),
        (all(map(is_number, limits.values())), "limit_m and vertical_limit_m are not numbers"))
    problems.extend(f"campaign.json: {text}" for text in wrong)
    ranges, settings = read_ranges(data.get("mix"))
    if wrong:
        return None
    return Campaign(data["name"], blocks, faults + 1, seeds, filters, ranges, settings, data["code_sha256"], limits)


def read_part(part, known):
    """'family:setting=value,...' as (family, {setting: number})."""
    family, colon, rest = part.partition(":")
    if family != "flight" and family not in FAULTS:
        raise ValueError("unknown fault family")
    settings = {}
    for item in rest.split(",") if colon else ():
        setting, _, text = item.partition("=")
        if setting in settings:
            raise ValueError(f"{family} repeats a setting")
        if setting not in known[family]:
            raise ValueError(f"{family} has an unknown setting")
        settings[setting] = float(text) if NUMBER.fullmatch(text) else math.nan
        if not math.isfinite(settings[setting]):
            raise ValueError(f"{family} has a value that is not a finite number")
    return family, settings


def third_of_range(value, low, high, scale):
    value = min(max(value, low), high)
    if scale == "log":
        position = math.log(value / low) / math.log(high / low)
    else:
        position = (value - low) / (high - low)
    return THIRDS[min(2, max(0, math.floor(3 * position)))]


def describe(scenario, campaign):
    parts = [read_part(part, campaign.settings) for part in scenario.split("+")]
    settings = dict(parts)
    if len(settings) < len(parts):
        raise ValueError("a family is repeated")
    if parts[-1][0] != "flight":
        raise ValueError("the last part is not flight")
    flight = {**FLIGHT, **settings.pop("flight")}
    if "start" not in flight or "length" not in flight:
        raise ValueError("flight has no start or no length")
    faults = tuple(settings)
    if len(faults) == 1:
        condition = faults[0]
    elif faults:
        condition = "two_faults" if len(faults) == 2 else "three_faults"
    else:
        condition = "control" if flight["imu"] <= 1 else "control_poor_imu"
    speed = flight["speed"]
    levels = [("condition", condition), *(("family", family) for family in faults),
              ("airspeed", LEVELS["airspeed"][1 + bisect_right((45, 60), speed) if speed else 0]),
              ("imu", LEVELS["imu"][bisect_left((1, 3), flight["imu"])]),
              ("gust", LEVELS["gust"][bisect_right((0.65, 1.4), flight["gust"])]),
              ("start", LEVELS["start"][bisect_right((100, 140), flight["start"])]),
              ("length", LEVELS["length"][bisect_right((75, 130, 185), flight["length"])])]
    if len(faults) == 1:
        setting, default = FAULTS[condition]
        third = third_of_range(settings[condition].get(setting, default), *campaign.ranges[condition])
        levels.append(("strength", f"{condition}:{third}"))
    return Traits(faults, scenario.rpartition("+")[2], condition, tuple(levels))


def read_traits(scenarios, campaign):
    if not is_list(scenarios, campaign.slots, is_text):
        raise ValueError(f"scenarios is not {campaign.slots} plain texts")
    traits = []
    for slot, text in enumerate(scenarios):
        try:
            traits.append(describe(text, campaign))
        except (ValueError, ArithmeticError) as error:
            raise ValueError(f"scenario of slot {slot}: {error}")
    if traits[0].faults:
        raise ValueError("slot 0 has a fault")
    if not all(1 <= len(each.faults) <= 3 for each in traits[1:]):
        raise ValueError("a slot after 0 does not have one to three faults")
    if len({each.flight for each in traits}) > 1:
        raise ValueError("the slots do not share one flight part")
    return traits


def read_row(row, campaign, problems):
    """The Block in a ledger row, or None when something in it is wrong."""
    size, hashes, times = campaign.slots * campaign.seeds, row.get("replay_sha256"), row.get("vertical_at_s")
    estimator = campaign.filters[row["block"] % len(campaign.filters)]
    wrong = mismatches(row, {"filter": estimator}) + failures(
        (is_sealed(row, "row_sha256"), "row_sha256 is not the hash of the row"),
        (is_list(hashes, size, lambda text: isinstance(text, str) and HEX64.fullmatch(text)),
         f"replay_sha256 is not {size} hashes"),
        (is_list(times, size, lambda time: time is None or is_number(time)),
         f"vertical_at_s is not {size} times or nulls"))
    for key, allowed in (("unsafe", "01"), ("misled", "01"), ("false_alarm", "01"), ("detection", "0123")):
        text = row.get(key)
        if not (isinstance(text, str) and len(text) == size and set(text) <= set(allowed)):
            wrong.append(f"{key} is not {size} characters of {allowed}")
    try:
        traits = read_traits(row.get("scenarios"), campaign)
    except ValueError as error:
        wrong.append(str(error))
    problems.extend(f"blocks.jsonl block {row['block']}: {text}" for text in wrong)
    if wrong:
        return None
    height = "".join("01"[time is not None] for time in times)
    return Block(estimator, row["scenarios"], traits, hashes, times,
                 (row["unsafe"], height, row["misled"], row["false_alarm"], row["detection"]))


def read_ledger(path, campaign, inputs, problems):
    blocks, offsets, locations = {}, [], {}
    for where, row in read_lines(path, inputs, problems, offsets):
        block = row.get("block")
        if not is_whole(block, campaign.blocks):
            problems.append(f"{where}: block {shown(block)} is not a whole number from 0 to {campaign.blocks - 1}")
        elif block in blocks:
            problems.append(f"blocks.jsonl block {block}: seen more than once")
        else:
            locations[block] = offsets[-1]
            blocks[block] = read_row(row, campaign, problems)
    missing = (block for block in range(campaign.blocks) if block not in blocks)
    problems.extend(f"blocks.jsonl block {block}: missing" for block in islice(missing, SHOWN))
    return Ledger(campaign, blocks), locations


def check_fingerprint(path, locations, expected):
    """Follow the original atlas ordering without retaining the entire ledger in RAM."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in sorted(locations):
            offset, size, previous = locations[block]
            stream.seek(offset)
            raw = stream.read(size)
            if hashlib.sha256(raw).digest() != previous:
                raise Refused(f"blocks.jsonl block {block}: changed during review")
            row = json.loads(raw)
            for key in ("row_sha256", "cpu_s", "wall_s"):
                row.pop(key, None)
            digest.update(json.dumps(row, sort_keys=True, separators=(",", ":")).encode())
    if digest.hexdigest() != expected:
        raise Refused("replayed.json: blocks_sha256 does not match blocks.jsonl")


def read_published(data, ledger, problems):
    """The published cases as sorted (block, run) pairs. Runs of a refused ledger row are not compared again."""
    where, campaign = "replayed.json", ledger.campaign
    if not isinstance(data.get("runs"), list):
        raise Refused(f"{where}: runs is not a list")
    published, crossed = set(), Counter()
    for position, entry in enumerate(data["runs"]):
        block, run = as_dict(entry).get("block"), as_dict(entry).get("run")
        if not (is_whole(block, campaign.blocks) and is_whole(run, campaign.slots * campaign.seeds)):
            problems.append(f"{where} entry {position}: block {shown(block)}, run {shown(run)} is not in the ledger")
            continue
        case = f"{where} case {campaign.case(block, run)}"
        if (block, run) in published:
            problems.append(f"{case}: listed twice")
        published.add((block, run))
        if ledger.blocks.get(block) is None:
            continue
        facts = ledger.facts(block, run)
        crossed[facts["unsafe"]] += 1
        firsts = {key: entry[key][0] for key in ("unsafe", "misled") if isinstance(entry.get(key), list) and entry[key]}
        wrong = mismatches(entry, {"filter": facts["estimator"], "scenario": facts["scenario"], "seed": facts["seed"],
                                   "replay_sha256": facts["replay_sha256"]})
        wrong += mismatches(firsts, {"unsafe": facts["unsafe"], "misled": facts["misled"]})
        problems.extend(f"{case}: {text}" for text in wrong)
    truth = {"code_sha256": campaign.code_sha256}
    if sum(crossed.values()) == len(data["runs"]):
        truth.update(failures_replayed=crossed[True], safe_runs_replayed=crossed[False])
    problems.extend(f"{where}: {text}" for text in mismatches(data, truth))
    return sorted(published)


def read_journal(path, names, inputs, problems):
    """{published case: its last finished line}"""
    finished = {}
    for where, event in read_lines(path, inputs, problems):
        if event.get("event") == "finished":
            case = event.get("case")
            if isinstance(case, str) and case in names:
                finished[case] = event
            else:
                name = case[:SHOWN] if isinstance(case, str) else "without a name"
                problems.append(f"{where}: finished case {name} is not published")
    return finished


def flight_problems(flights, ledger, block, run):
    expected = {"control": run % ledger.campaign.seeds}
    if run != expected["control"]:
        expected["fault"] = run
    if set(flights) != set(expected):
        return [f"flights is not exactly {' and '.join(expected)}"]
    wrong = []
    for name, its_run in expected.items():
        flight, facts = as_dict(flights[name]), ledger.facts(block, its_run)
        found = mismatches(flight, {"run": its_run})
        found += mismatches(as_dict(flight.get("recorded")), {key: facts[key] for key in FLIGHT_FACTS})
        found += mismatches(as_dict(flight.get("command")), {"replay_sha256": facts["replay_sha256"]})
        wrong += [f"{name} flight: {text}" for text in found]
    return wrong


def receipt_problems(receipt, ledger, block, run, inputs, finished):
    facts, outcome = ledger.facts(block, run), receipt.get("outcome")
    sealed, known = is_sealed(receipt, "sha256"), outcome in RECEIPT_OUTCOMES
    wrong = mismatches(receipt, {"format": 1}) + failures(
        (sealed, "sha256 is not the hash of the receipt"),
        (known, "outcome is not agrees, disagrees or did not finish"))
    wrong += mismatches(receipt["case"], {"id": facts["case"], **{
        key: facts[key] for key in ("run", "estimator", "seed", "scenario")}})
    wrong += mismatches(as_dict(receipt.get("bound_to")), {
        f"{name} SHA-256": inputs[name] for name in ("blocks.jsonl", "campaign.json", "replayed.json")})
    if outcome == "agrees":
        wrong += mismatches(receipt, {"error": None, "problems": []})
        wrong += flight_problems(as_dict(receipt.get("flights")), ledger, block, run)
    if sealed and known:
        truth = {"receipt_sha256": receipt["sha256"], "outcome": outcome}
        wrong += [f"last finished line in journal.jsonl: {text}" for text in mismatches(
            finished.get(facts["case"], {}), truth)]
    return wrong


def read_receipts(folder, ledger, published, inputs, finished, problems):
    """{(block, run): outcome of its receipt}"""
    campaign, listing, outcomes = ledger.campaign, hashlib.sha256(), {}
    for name in sorted(name for name in os.listdir(folder) if name.endswith(".json")):
        where, raw = f"receipts/{name}", (folder / name).read_bytes()
        listing.update(os.fsencode(f"{name} {sha256(raw)}\n"))
        try:
            receipt = parse(raw, where)
        except Refused as error:
            problems.append(str(error))
            continue
        block, slot, index = (as_dict(receipt.get("case")).get(key) for key in ("block", "slot", "index"))
        if not (is_whole(block, campaign.blocks) and is_whole(slot, campaign.slots) and
                is_whole(index, campaign.seeds)):
            problems.append(f"{where}: its case is not in the ledger")
            continue
        run = slot * campaign.seeds + index
        if name != f"{block:04d}-{slot}-{index:02d}.json":
            problems.append(f"{where}: the name is not that of the case inside")
        if (block, run) not in published:
            problems.append(f"{where}: its case is not published")
        elif ledger.blocks.get(block):
            wrong = receipt_problems(receipt, ledger, block, run, inputs, finished)
            problems.extend(f"{where}: {text}" for text in wrong)
            outcomes[block, run] = receipt.get("outcome")
    inputs["receipts"] = listing.hexdigest()
    return outcomes


def examine(campaign_folder, acceptance_folder, problems):
    """Read and check every input. Returns the first four arguments of build."""
    raws = {name: (campaign_folder / name).read_bytes() for name in ("campaign.json", "replayed.json")}
    inputs = {name: sha256(raw) for name, raw in raws.items()}
    campaign = read_campaign(raws["campaign.json"], problems)
    if campaign is None:
        return None
    path = campaign_folder / "blocks.jsonl"
    ledger, locations = read_ledger(path, campaign, inputs, problems)
    replayed = parse(raws["replayed.json"], "replayed.json")
    published = read_published(replayed, ledger, problems)
    if not problems and "blocks_sha256" in replayed:
        check_fingerprint(path, locations, replayed["blocks_sha256"])
    names = {campaign.case(*pair) for pair in published}
    finished = read_journal(acceptance_folder / "journal.jsonl", names, inputs, problems)
    outcomes = read_receipts(acceptance_folder / "receipts", ledger, set(published), inputs, finished, problems)
    return ledger, published, outcomes, inputs


# Counting

class Tally(NamedTuple):
    levels: Counter  # (dimension, level, crossed sideways)
    cells: Counter   # (estimator, condition, outcome)
    marks: Counter   # (estimator, marks)


def tally(groups):
    """Count groups of like runs, each (block, slot, marks, how many)."""
    result = Tally(Counter(), Counter(), Counter())
    for block, slot, marks, count in groups:
        crossed, _, misled, false_alarm, detection = map(int, marks)
        for dimension, level in (("estimator", block.estimator), ("outcome", outcome_of(marks)),
                                 ("overconfident", YES_NO[misled]), ("false_alarm", YES_NO[false_alarm]),
                                 ("detection", DETECTIONS[detection]), *block.traits[slot].levels):
            result.levels[dimension, level, crossed] += count
        result.cells[block.estimator, block.traits[slot].condition, outcome_of(marks)] += count
        result.marks[block.estimator, marks] += count
    return result


def all_runs(ledger):
    seeds = ledger.campaign.seeds
    for block in ledger.blocks.values():
        for slot in range(len(block.traits)):
            runs = slice(slot * seeds, (slot + 1) * seeds)
            for marks, count in Counter(zip(*(text[runs] for text in block.marks))).items():
                yield block, slot, marks, count


def some_runs(ledger, pairs):
    for block, run in pairs:
        yield ledger.blocks[block], run // ledger.campaign.seeds, ledger.blocks[block].marks_of(run), 1


def ratio(top, bottom):
    return None if top is None or not bottom else top / bottom


def difference(left, right):
    return None if left is None or right is None else left - right


def ways(population, marked, draws):
    """In how many draws exactly k are marked, for k = 0 to draws, as whole numbers."""
    others = population - marked
    lowest = max(0, draws - others)
    count = math.comb(marked, lowest) * math.comb(others, draws - lowest)
    result = [0] * (draws + 1)
    for k in range(lowest, min(marked, draws) + 1):
        result[k] = count
        count = count * (marked - k) * (draws - k) // ((k + 1) * (others - draws + k + 1))
    return result


class Design(NamedTuple):
    """The campaign's rule: u of the U runs that crossed sideways were drawn, and s of the S others."""
    U: int
    S: int
    u: int
    s: int

    @property
    def weights(self):
        """(S/s, U/u): what one drawn case stands for, or None when a kind of run has no case at all."""
        if (self.U and not self.u) or (self.S and not self.s):
            return None
        return self.S / self.s if self.s else 0.0, self.U / self.u if self.u else 0.0

    def expected(self, U_l, S_l):
        return (self.u * U_l / self.U if self.U else 0.0) + (self.s * S_l / self.S if self.S else 0.0)

    def interval(self, U_l, S_l):
        """The central 95% of the exact count of drawn cases in a level."""
        crossed_up_to = list(accumulate(ways(self.U, U_l, self.u)))
        others = ways(self.S, S_l, self.s)
        everything = math.comb(self.U, self.u) * math.comb(self.S, self.s)

        def smallest(fortieths):
            low, high = 0, self.u + self.s
            while low < high:
                k = (low + high) // 2
                up_to_k = sum(count * crossed_up_to[min(k - j, self.u)] for j, count in enumerate(others[:k + 1]))
                if 40 * up_to_k >= fortieths * everything:
                    high = k
                else:
                    low = k + 1
            return low

        return [smallest(1), smallest(39)]

    def effective_size(self):
        if self.weights is None:
            return None
        others, crossed = self.weights
        return ratio((self.U + self.S) ** 2, self.u * crossed ** 2 + self.s * others ** 2)


def level_row(level, runs, cases, design):
    (S_l, U_l), (s_l, u_l) = runs, cases
    T, n = design.U + design.S, design.u + design.s
    expected, interval = design.expected(U_l, S_l), design.interval(U_l, S_l)
    population_share, sample_share, expected_share = (U_l + S_l) / T, ratio(u_l + s_l, n), ratio(expected, n)
    weighted = None
    if design.weights:
        weighted = (s_l * design.weights[0] + u_l * design.weights[1]) / T
    return {"level": level, "population": U_l + S_l, "sampled": u_l + s_l, "population_share": population_share,
            "sample_share": sample_share, "expected": expected, "expected_share": expected_share,
            "design_shift": difference(expected_share, population_share),
            "chance_shift": difference(sample_share, expected_share),
            "representation": ratio(sample_share, population_share), "interval": interval,
            "unusual": not interval[0] <= u_l + s_l <= interval[1], "weighted_share": weighted}


def distance(dimension, rows, key):
    """Half the summed gaps between a share and the campaign's, with one more term for runs in no level."""
    if dimension == "family" or any(row[key] is None for row in rows):
        return None
    gaps = [row[key] - row["population_share"] for row in rows]
    if dimension == "strength":
        gaps.append(-sum(gaps))
    return sum(map(abs, gaps)) / 2


def strata(population, sample, design):
    result = []
    for dimension, levels in LEVELS.items():
        rows = [level_row(level, *([counts.levels[dimension, level, crossed] for crossed in (0, 1)]
                                   for counts in (population, sample)), design) for level in levels]
        result.append({"dimension": dimension, "distance": distance(dimension, rows, "sample_share"),
                       "design_distance": distance(dimension, rows, "expected_share"), "levels": rows})
    return result


def rate(marks, estimator, position, weights):
    """The weighted share of runs with a mark; weights are (did not cross, crossed)."""
    if weights is None:
        return None
    mine = [(text, count * weights[int(text[0])]) for (name, text), count in marks.items()
            if estimator in ("all", name)]
    return ratio(math.fsum(weight for text, weight in mine if text[position] == "1"),
                 math.fsum(weight for _, weight in mine))


def rates(population, sample, design):
    return [{"measure": measure, "estimator": estimator,
             "population": rate(population.marks, estimator, position, (1, 1)),
             "raw": rate(sample.marks, estimator, position, (1, 1)),
             "weighted": rate(sample.marks, estimator, position, design.weights),
             "sampled": sum(count for (name, _), count in sample.marks.items() if estimator in ("all", name))}
            for position, measure in enumerate(MEASURES) for estimator in ("all", *ESTIMATORS)]


def status_of(population, sampled, paired, target):
    if not population:
        return "absent"
    if sampled + paired == population:
        return "covered"
    if not sampled:
        return "paired_only" if paired else "gap"
    return "thin" if sampled + paired < target else "covered"


def matrix_cells(population, sample, paired, design, target):
    cells = {}
    for key in CELLS:
        runs, crossed = population.cells[key], key[2] in ("sideways", "both")
        cells[key] = {"estimator": key[0], "condition": key[1], "outcome": key[2], "population": runs,
                      "sampled": sample.cells[key], "paired": paired.cells[key],
                      "expected": design.expected(runs * crossed, runs * (not crossed)), "proposed": 0,
                      "status": status_of(runs, sample.cells[key], paired.cells[key], target)}
    return cells


# Proposing

def first_of_each_input(ledger):
    """{hash: its lowest (block, run)} and the hashes that more than one run has."""
    first, repeated = {}, set()
    for block in range(ledger.campaign.blocks):
        for run, digest in enumerate(ledger.blocks[block].hashes):
            if first.setdefault(digest, (block, run)) != (block, run):
                repeated.add(digest)
    return first, repeated


def eligible_runs(ledger, published, first, needs):
    """The eligible runs of each cell that needs some. A taken run always has a taken seed."""
    seeds = ledger.campaign.seeds
    taken_seeds = {(block, run % seeds) for block, run in published}
    taken_hashes = {ledger.blocks[block].hashes[each] for block, run in published for each in (run, run % seeds)}
    eligible = {key: [] for key in needs}
    for digest, (number, run) in first.items():
        block = ledger.blocks[number]
        key = block.estimator, block.traits[run // seeds].condition, outcome_of([text[run] for text in block.marks[:2]])
        if key in needs and digest not in taken_hashes and (number, run % seeds) not in taken_seeds:
            eligible[key].append((number, run))
    return eligible


def choose(published, eligible, needs, seeds, label):
    """{cell: [(block, run, shares_block)]}, the scarcest cell first, a new block before a used one."""
    used_blocks = {block for block, _ in published}
    used_seeds = {(block, run % seeds) for block, run in published}
    chosen = {key: [] for key in needs}
    for key in sorted(needs, key=lambda key: len(eligible[key])):  # a stable sort: ties stay in matrix order
        ordered = sorted(eligible[key], key=lambda pair: sha256(f"{label}/{pair[0]}/{pair[1]}".encode()))
        for shares_block in (False, True):
            for block, run in ordered:
                if len(chosen[key]) == needs[key]:
                    break
                if (block, run % seeds) not in used_seeds and (shares_block or block not in used_blocks):
                    chosen[key].append((block, run, shares_block))
                    used_blocks.add(block)
                    used_seeds.add((block, run % seeds))
    return chosen


def propose(ledger, published, first, cells, target, label):
    """The rows and shortfalls of the next sample; sets the number proposed in each cell."""
    wanted = {key: min(target, cell["population"]) for key, cell in cells.items()}
    checked = {key: cell["sampled"] + cell["paired"] for key, cell in cells.items()}
    needs = {key: wanted[key] - checked[key] for key in cells if wanted[key] > checked[key]}
    eligible = eligible_runs(ledger, published, first, needs)
    rows, shortfalls = [], []
    chosen = choose(published, eligible, needs, ledger.campaign.seeds, label)
    for key, choices in chosen.items():
        cell = cells[key]
        cell["proposed"] = len(choices)
        for block, run, shares_block in choices:
            facts = ledger.facts(block, run)
            facts.update(clean_twin_run=facts["index"] if facts["slot"] else None, eligible_in_cell=len(eligible[key]),
                         reason=f"{cell['sampled']} sampled, {cell['paired']} paired, {wanted[key]} wanted",
                         shares_block=shares_block)
            rows.append({column: facts[column] for column in SAMPLE_COLUMNS})
        if len(choices) < needs[key]:
            shortfalls.append({"estimator": key[0], "condition": key[1], "outcome": key[2],
                               "population": cell["population"], "checked": checked[key], "wanted": wanted[key],
                               "proposed": len(choices), "short": needs[key] - len(choices)})
    return sorted(rows, key=lambda row: (row["block"], row["run"])), shortfalls


# The report

def identity(ledger, first, cases, agreeing, flown_twins, design):
    campaign, twins, checked = ledger.campaign, set(flown_twins), {*agreeing, *flown_twins}
    controls, runs = campaign.blocks * campaign.seeds, campaign.blocks * campaign.slots * campaign.seeds
    published_controls = sum(case["slot"] == 0 for case in cases)
    receipts, per_block = Counter(case["receipt"] for case in cases), Counter(block for block, _ in agreeing)
    return {
        "population": {
            "runs": runs, "blocks": campaign.blocks, "controls": controls, "faulty": runs - controls, "seeds": controls,
            "fault_settings": campaign.blocks * (campaign.slots - 1), "distinct_inputs": len(first),
            "repeated_inputs": runs - len(first)},
        "evidence": {
            "published": len(cases), "published_controls": published_controls,
            "published_faulty": len(cases) - published_controls, "receipts_agree": receipts["agrees"],
            "receipts_disagree": receipts["disagrees"], "receipts_unfinished": receipts["did not finish"],
            "receipts_missing": receipts["missing"], "paired_checks": len(flown_twins),
            "paired_also_published": len(twins & set(agreeing)), "paired_shared": len(flown_twins) - len(twins),
            "distinct_runs_checked": len(checked),
            "distinct_inputs_checked": len({ledger.blocks[block].hashes[run] for block, run in checked}),
            "distinct_seeds": len({(block, run % campaign.seeds) for block, run in agreeing}),
            "distinct_blocks": len(per_block), "blocks_with_several": sum(count > 1 for count in per_block.values()),
            "published_with_repeated_inputs": sum(case["repeated_input"] for case in cases),
            "already_replayed_by_campaign": len(checked & {(case["block"], case["run"]) for case in cases}),
            "effective_size": design.effective_size()}}


def build(ledger, published, outcomes, inputs, target, label):
    """coverage.json and next-sample.json as dicts."""
    seeds = ledger.campaign.seeds
    first, repeated = first_of_each_input(ledger)
    agreeing = [pair for pair in published if outcomes.get(pair) == "agrees"]
    flown_twins = [(block, run % seeds) for block, run in agreeing if run >= seeds]
    population, sample = tally(all_runs(ledger)), tally(some_runs(ledger, agreeing))
    paired = tally(some_runs(ledger, set(flown_twins) - set(agreeing)))
    design = Design(*(sum(count for (_, marks), count in counts.marks.items() if marks[0] == crossed)
                      for counts in (population, sample) for crossed in "10"))
    cells = matrix_cells(population, sample, paired, design, target)
    rows, shortfalls = propose(ledger, published, first, cells, target, label)
    cases = []
    for block, run in published:
        facts = ledger.facts(block, run)
        cases.append({**{column: facts[column] for column in CASE_COLUMNS},
                      "receipt": outcomes.get((block, run), "missing"),
                      "repeated_input": facts["replay_sha256"] in repeated})
    counts = {status: sum(cell["status"] == status for cell in cells.values()) for status in STATUSES}
    runs_in = {status: sum(cell["population"] for cell in cells.values() if cell["status"] == status)
               for status in STATUSES[1:]}
    shared = {"format": 1, "campaign": ledger.campaign.name, "target": target, "label": label, "inputs": inputs}
    proposal = {"count": len(rows), "rows": rows, "shortfalls": shortfalls}
    coverage = {
        **shared, "kind": "coverage-gap", "limits_m": ledger.campaign.limits,
        "identity": identity(ledger, first, cases, agreeing, flown_twins, design),
        "design": {
            "failures": {"population": design.U, "sampled": design.u, "weight": ratio(design.U, design.u)},
            "others": {"population": design.S, "sampled": design.s, "weight": ratio(design.S, design.s)},
            "oversampling": ratio(ratio(design.u, design.U), ratio(design.s, design.S))},
        "matrix": {"estimators": ESTIMATORS, "conditions": LEVELS["condition"], "outcomes": OUTCOMES,
                   "cells": list(cells.values()), "counts": counts, "runs_in": runs_in},
        "strata": strata(population, sample, design), "rates": rates(population, sample, design), "cases": cases,
        "next_sample": proposal}
    next_sample = {**shared, **proposal, "kind": "proposed-sample", "status": "proposal: nothing here has been run"}
    return tidy(coverage), tidy(next_sample)


def tidy(value):
    """The same data as plain JSON types, floats rounded to 9 decimals and never -0.0."""
    if isinstance(value, dict):
        return {key: tidy(each) for key, each in value.items()}
    if isinstance(value, (list, tuple)):
        return [tidy(each) for each in value]
    return round(value, 9) + 0.0 if isinstance(value, float) else value


def to_json(data):
    return (json.dumps(data, indent=1, sort_keys=True) + "\n").encode("utf-8")


def to_csv(columns, rows):
    text = io.StringIO()
    writer = csv.writer(text, lineterminator="\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow(str(row[key]).lower() if isinstance(row[key], bool) else row[key] for key in columns)
    return text.getvalue().encode("utf-8")


def render_all(coverage, next_sample):
    import gap_page
    return {"coverage.json": to_json(coverage),
            "coverage-matrix.csv": to_csv(MATRIX_COLUMNS, coverage["matrix"]["cells"]),
            "next-sample.json": to_json(next_sample),
            "next-sample.csv": to_csv(SAMPLE_COLUMNS, next_sample["rows"]),
            "report.html": gap_page.render({**coverage, "proposed": next_sample}).encode("utf-8")}


def write_all(folder, files):
    """Write every file beside its place, then move them all in."""
    folder.mkdir(parents=True, exist_ok=True)
    waiting = {}
    try:
        for name, content in files.items():
            temporary = folder / f".{name}.{os.getpid()}.tmp"
            with open(temporary, "xb") as handle:
                waiting[temporary] = folder / name
                handle.write(content)
        for temporary, final in waiting.items():
            os.replace(temporary, final)
    finally:
        for temporary in waiting:
            temporary.unlink(missing_ok=True)


def is_inside(path, folder):
    """Whether path is folder or lies in it, by identity, so that links and letter case do not matter."""
    path = path.resolve()
    return any(each.exists() and folder.exists() and each.samefile(folder) for each in (path, *path.parents))


def read_arguments(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--campaign", type=Path, required=True, metavar="DIR")
    parser.add_argument("--acceptance", type=Path, required=True, metavar="DIR")
    parser.add_argument("--out", type=Path, required=True, metavar="DIR")
    parser.add_argument("--target", type=int, default=3, metavar="N", help="checked runs wanted in a cell, 1 to 100")
    parser.add_argument("--label", default="coverage-gap-1", help="names the draw: letters, digits and hyphens")
    arguments = parser.parse_args(argv)
    if not 1 <= arguments.target <= 100:
        parser.error("--target must be from 1 to 100")
    if not re.fullmatch("[A-Za-z0-9-]+", arguments.label):
        parser.error("--label may hold only letters, digits and hyphens")
    if any(is_inside(arguments.out, folder) for folder in (arguments.campaign, arguments.acceptance)):
        parser.error("--out must not be, or be inside, an input folder")
    if arguments.out.exists() and not arguments.out.is_dir():
        parser.error("--out is not a folder")
    return arguments


def main(argv=None):
    arguments = read_arguments(argv)
    problems = []
    try:
        evidence = examine(arguments.campaign, arguments.acceptance, problems)
    except Refused as error:
        problems.append(str(error))
    except OSError as error:
        problems.append(f"{os.path.basename(error.filename or 'an input')}: {error.strerror}")
    if problems:
        for text in problems[:SHOWN]:
            print("".join(c if c.isprintable() else "?" for c in text), file=sys.stderr)
        print("Nothing was written.", f"Only the first {SHOWN} problems are shown." if len(problems) > SHOWN else "")
        return 1
    coverage, next_sample = build(*evidence, arguments.target, arguments.label)
    write_all(arguments.out, render_all(coverage, next_sample))
    published, agree = (coverage["identity"]["evidence"][key] for key in ("published", "receipts_agree"))
    print(f"Written. {agree} of {published} published cases have an agreeing receipt, {published - agree} do not.")
    return 3 if agree < published else 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True  # importing gap_page must leave no __pycache__ behind
    sys.exit(main())
