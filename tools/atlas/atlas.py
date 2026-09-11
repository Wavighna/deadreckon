#!/usr/bin/env python3
"""Turn a finished navigation-only campaign into one interactive page that works offline.

    python3 atlas.py CAMPAIGN_DIR --out DIR [--revision TEXT]

Reads campaign.json, blocks.jsonl, summary.json and replayed.json, and never writes to that folder. The ledger is
read one line at a time. Every block's checksum is recomputed, every count is compared with the summary, and every
replay check is compared with the ledger. If anything is missing, changed or does not add up, there is no atlas:
the page is replaced by the list of problems and the exit code is 1. Exit code 2 is wrong usage.

Needs Python 3.9 or later and nothing else. It shares no code with deadreckon.
"""
import argparse
import base64
import hashlib
import json
import math
import os
import re
import sys
import tempfile
from array import array
from pathlib import Path

FILES = ("campaign.json", "blocks.jsonl", "summary.json", "replayed.json")
LINE, SMALL, SHOWN = 4 << 20, 64 << 20, 40  # longest ledger line and small file read, in bytes; problems listed
FLAGS = ("unsafe", "misled", "false_alarm")
NUMBERS = ("unsafe_at_s", "worst_before_m", "worst_during_m", "worst_after_m", "end_m", "nees", "latency_s", "at_start_m",
           "at_release_m", "mean_nis", "nis_epochs", "bound_out_s", "error_out_s", "radius_start_m", "radius_release_m",
           "radius_end_m", "max_vertical_m", "vertical_at_s")
FALSE_GPS = {"jump", "drift", "altitude", "replay"}  # the faults in which detection is scored
POOR = "control, IMU worse than its datasheet"
SHARES = ("unsafe", "misled", "vertical", "unsafe_though_control_was_safe", "detected", "false_alarm", "error_out_500m", "bound_out_500m")
OUTCOMES = {"h": lambda h, v, m: h, "v": lambda h, v, m: v, "both": lambda h, v, m: h & v, "either": lambda h, v, m: h | v, "misled": lambda h, v, m: m}
NOT_CHECKED = [
    "The summary's error percentiles, NEES, NIS, median times and strength curves. The atlas does not show them.",
    "The summary's own intervals. The atlas works out its own, by another method, and atlas.json says how far apart the two are.",
    "The simulator itself. This page checks replay receipts without running a simulation.",
    "Whether each block's scenarios are the ones the campaign's random plan draws. That needs deadreckon itself.",
    "Who wrote the files. The checksums are stored beside the data, so they show damage and careless edits, not a careful forgery."]


class Refused(Exception):
    """The records cannot be used. Holds every problem found."""

    def __init__(self, problems):
        super().__init__(problems[0])
        self.problems = problems


# --- strict reading

def parse(raw, what):
    def pairs(items):
        out = dict(items)
        if len(out) != len(items):
            raise ValueError("the same key appears twice")
        return out

    def constant(x):
        raise ValueError(f"{x} is not a number JSON allows")
    try:
        x = json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)
    except (ValueError, RecursionError) as e:
        raise ValueError(f"{what} is not readable JSON: {str(e)[:120]}") from None
    if not isinstance(x, dict):
        raise ValueError(f"{what} is not a JSON object")
    return x


def number(x):
    return type(x) in (int, float) and math.isfinite(x)


def whole(x, low=0):
    return type(x) is int and x >= low


def digest(row):
    """The campaign's checksum of one block."""
    return hashlib.sha256(json.dumps(row, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def canonical(row):
    """What the results fingerprint is taken over: a block without its timings."""
    return json.dumps({k: v for k, v in row.items() if k not in ("cpu_s", "wall_s")}, separators=(",", ":"), sort_keys=True).encode()


def small(folder, name):
    try:
        with open(folder / name, "rb") as f:
            raw = f.read(SMALL + 1)
    except FileNotFoundError:
        raise Refused([f"{name} is missing"]) from None
    except OSError as e:
        raise Refused([f"{name} cannot be read: {e.strerror}"]) from None
    if len(raw) > SMALL:
        raise Refused([f"{name} is larger than {SMALL >> 20} MB"])
    try:
        return parse(raw, name), hashlib.sha256(raw).hexdigest()
    except ValueError as e:
        raise Refused([str(e)]) from None


def plan(m):
    """The parts of campaign.json this program relies on."""
    bad = [f"campaign.json: {k} is {m.get(k)!r}, and this program only reads {v!r}" for k, v in (("format", 2), ("kind", "navigation-only")) if m.get(k) != v]
    ok = {"name": isinstance(m.get("name"), str) and bool(m.get("name")), "limit_m": number(m.get("limit_m")) and m["limit_m"] > 0,
          "vertical_limit_m": number(m.get("vertical_limit_m")) and m["vertical_limit_m"] > 0,
          "seeds_per_block": whole(m.get("seeds_per_block"), 1) and m["seeds_per_block"] <= 30, "faults_per_seed": whole(m.get("faults_per_seed"), 1) and m["faults_per_seed"] <= 50,
          "filters": isinstance(m.get("filters"), list) and bool(m["filters"]) and all(isinstance(f, str) for f in m["filters"]),
          "mix": isinstance(m.get("mix"), dict) and bool(m["mix"]) and not {"control", "combined", "flight"} & set(m["mix"]),
          "target_blocks": whole(m.get("target_blocks"), 1) and m["target_blocks"] <= 10 ** 6, "target_runs": whole(m.get("target_runs"), 1),
          "committed_blocks": whole(m.get("committed_blocks")), **{k: isinstance(m.get(k), str) for k in ("code_sha256", "sim_version")}, "sessions": isinstance(m.get("sessions"), list) and all(isinstance(s, dict) for s in m["sessions"])}
    bad += [f"campaign.json: {k} is missing or malformed" for k, good in ok.items() if not good]
    if bad:
        raise Refused(bad)
    return m


# --- one block

class Shape:
    def __init__(self, m):
        self.m, self.seeds, self.slots = m, m["seeds_per_block"], 1 + m["faults_per_seed"]
        self.runs = self.seeds * self.slots
        self.filters, self.families = list(dict.fromkeys(m["filters"])), list(m["mix"])
        self.kinds = ["control", *self.families, "combined"]


def scenario(text, families):
    """(the faults in it, its flight conditions) for one scenario, or ValueError."""
    *faults, flight = text.split("+") if isinstance(text, str) else [""]
    names = [f.partition(":")[0] for f in faults]
    if flight.partition(":")[0] != "flight" or any(n not in families for n in names) or len(set(names)) != len(names):
        raise ValueError(f"scenario {text!r:.80} is not one this campaign can draw")
    return names, flight


def check(r, shape):
    """Every rule a block must keep by itself. Returns (kind of each slot, whether its IMU is worse than the datasheet)."""
    m, n = shape.m, shape.runs
    for k in ("filter", "scenarios", "audit", "replay_sha256", "detection", "cpu_s", *FLAGS, *NUMBERS):
        if k not in r:
            raise ValueError(f"{k} is missing")
    if r["filter"] != m["filters"][r["block"] % len(m["filters"])]:
        raise ValueError(f"the plan gives this block to {m['filters'][r['block'] % len(m['filters'])]}, not {r['filter']!r:.40}")
    if not isinstance(r["scenarios"], list) or len(r["scenarios"]) != shape.slots:
        raise ValueError(f"it does not have {shape.slots} scenarios")
    drawn = [scenario(x, shape.families) for x in r["scenarios"]]
    if drawn[0][0] or not all(f for f, _ in drawn[1:]) or len({c for _, c in drawn}) != 1:
        raise ValueError("its scenarios are not one clean control and faults on the same flight")
    for k, letters in (*((k, "01") for k in FLAGS), ("detection", "0123")):
        if not isinstance(r[k], str) or len(r[k]) != n or r[k].strip(letters):
            raise ValueError(f"{k} is not {n} characters from {letters}")
    for k in NUMBERS:
        if not isinstance(r[k], list) or len(r[k]) != n or not all(x is None or number(x) for x in r[k]):
            raise ValueError(f"{k} is not {n} numbers")
    if any(None in r[k] for k in ("worst_before_m", "worst_during_m", "worst_after_m", "max_vertical_m")):
        raise ValueError("a worst error is missing")
    h = r["replay_sha256"]
    if not isinstance(h, list) or len(h) != n or not all(isinstance(x, str) and re.fullmatch("[0-9a-f]{64}", x) for x in h):
        raise ValueError(f"replay_sha256 is not {n} SHA-256 values")
    if not number(r["cpu_s"]) or r["cpu_s"] < 0:
        raise ValueError("cpu_s is not a time")
    for i in range(n):  # the recorded outcomes must follow from the recorded numbers beside them
        crossed = r["unsafe"][i] == "1"
        worst = max(r["worst_before_m"][i], r["worst_during_m"][i], r["worst_after_m"][i])
        lies = bool(FALSE_GPS & set(drawn[i // shape.seeds][0]))
        for wrong, why in ((crossed != (r["unsafe_at_s"][i] is not None), "unsafe and unsafe_at_s disagree"), (crossed and worst <= m["limit_m"], "it is unsafe but its worst error is inside the limit"),
                           (r["misled"][i] == "1" and not crossed, "it is misled but not unsafe"),
                           (r["vertical_at_s"][i] is not None and r["max_vertical_m"][i] <= m["vertical_limit_m"], "its vertical crossing is inside the limit"),
                           ((r["detection"][i] == "1") != (r["latency_s"][i] is not None), "detection and latency_s disagree"),
                           ((r["detection"][i] != "0") != lies, "detection is scored only when the GPS signal is false")):
            if wrong:
                raise ValueError(f"run {i}: {why}")
    a, unsafe = r["audit"], "1" in r["unsafe"]
    if (a is not None) != unsafe or unsafe and not (isinstance(a, dict) and whole(a.get("run")) and a["run"] < n and r["unsafe"][a["run"]] == "1" and a.get("replay_sha256") == h[a["run"]]):
        raise ValueError("its audit pick is not one of its own failures")
    imu = re.search(r"[:,]imu=([^,]+)", drawn[0][1])
    try:
        poor = bool(imu) and float(imu.group(1)) > 1
    except ValueError:
        raise ValueError("its IMU setting is not a number") from None
    return ["control"] + [f[0] if len(f) == 1 else "combined" for f, _ in drawn[1:]], poor


# --- the ledger

class Facts:
    """Keep block offsets, packed outcomes, totals and digest prefixes. Memory scales with run count."""

    def __init__(self, shape):
        self.shape, n = shape, shape.m["target_blocks"]
        self.where, self.meta = {}, bytearray(n * (1 + shape.slots))  # block: (offset, length, SHA-256); IMU, then the kind of each slot
        self.bits = {k: array("I", bytes(4 * n * shape.slots)) for k in "hvm"}  # one bit for each seed of each slot
        self.totals, self.settings, self.inputs, self.cpu, self.repeats, self.file = {}, set(), array("Q"), [], [0, 0], None

    def add(self, r, kinds, poor):
        s, b = self.shape, r["block"]
        self.meta[b * (1 + s.slots)] = poor
        mask = lambda flags: sum(1 << i for i, x in enumerate(flags) if x)
        up, det = [x is not None for x in r["vertical_at_s"]], r["detection"]
        h, v, m = ([mask(x[k * s.seeds:(k + 1) * s.seeds]) for k in range(s.slots)] for x in ([c == "1" for c in r["unsafe"]], up, [c == "1" for c in r["misled"]]))
        for name, x in (("h", h), ("v", v), ("m", m)):
            self.bits[name][b * s.slots:(b + 1) * s.slots] = array("I", x)
        every, seen = (1 << s.seeds) - 1, {}
        for k, kind in enumerate(kinds):
            self.meta[b * (1 + s.slots) + 1 + k] = s.kinds.index(kind)
            at = slice(k * s.seeds, (k + 1) * s.seeds)
            scored = mask(c != "0" for c in det[at])
            crossed = {"unsafe": (h[k], every), "misled": (m[k], every), "vertical": (v[k], every), "unsafe_though_control_was_safe": (h[k], every & ~h[0]),
                       "detected": (mask(c == "1" for c in det[at]), scored), "false_alarm": (mask(c == "1" for c in r["false_alarm"][at]), every),
                       "error_out_500m": (mask(x is not None for x in r["error_out_s"][at]), every), "bound_out_500m": (mask(x is not None for x in r["bound_out_s"][at]), every)}
            for name in [POOR if poor and not k else kind] + ["all"] * bool(k):
                for share, (x, use) in crossed.items():
                    t = seen.setdefault((name, share), [0, 0])
                    t[0] += bin(x & use).count("1")
                    t[1] += bin(use).count("1")
                for share, c in (("missed", "2"), ("already_alarmed", "3")):
                    seen.setdefault((name, share), [0, 0])[0] += det[at].count(c)
        for (name, share), (k, n) in seen.items():
            t = self.totals.setdefault((r["filter"], name, share), [0, 0, 0])
            t[0], t[1], t[2] = t[0] + k, t[1] + n, t[2] + (n > 0)
        self.settings.update(r["scenarios"][1:])
        self.cpu.append((b, r["cpu_s"]))
        given = [tuple(r["replay_sha256"][k * s.seeds:(k + 1) * s.seeds]) for k in range(s.slots)]
        self.repeats[0] += s.slots - len(set(given))
        self.inputs.extend(int(x[:16], 16) for x in r["replay_sha256"])


def scan(path, shape, wanted):
    """Reads the ledger once, line by line. `wanted` maps a block to the replay checks of it, which get the ledger's side of the story."""
    facts, problems, whole_file, offset, target = Facts(shape), [], hashlib.sha256(), 0, shape.m["target_blocks"]
    try:
        f = open(path, "rb")
    except FileNotFoundError:
        raise Refused(["blocks.jsonl is missing"]) from None
    except OSError as e:
        raise Refused([f"blocks.jsonl cannot be read: {e.strerror}"]) from None
    lineno, damaged = 0, 0
    with f:
        while line := f.readline(LINE + 1):
            lineno += 1
            whole_file.update(line)
            here, offset, block = offset, offset + len(line), None
            try:
                if len(line) > LINE:
                    problems.append(f"line {lineno} is longer than {LINE >> 20} MB, so the rest was not read")
                    break
                if not line.endswith(b"\n"):
                    raise ValueError("the line is cut off")
                r = parse(line, "it")
                if not whole(r.get("block")) or r["block"] >= target:
                    raise ValueError(f"{r.get('block')!r:.40} is not a block of this campaign")
                block = r["block"]
                if block in facts.where:
                    raise ValueError("this block is in the ledger twice")
                said = r.pop("row_sha256", None)
                if said != digest(r):
                    raise ValueError("its checksum does not match, so it was changed after it was written")
                kinds, poor = check(r, shape)
                facts.where[block] = (here, len(line), hashlib.sha256(line).digest())
                facts.add(r, kinds, poor)
                for x in wanted.get(block, ()):
                    x["ledger"] = {k: r[k][x["run"]] for k in ("replay_sha256", "unsafe", "misled")}
                    x["ledger"].update(filter=r["filter"], scenario=r["scenarios"][x["run"] // shape.seeds],
                                       worst=max(r[k][x["run"]] for k in ("worst_before_m", "worst_during_m", "worst_after_m")))
            except ValueError as e:
                damaged += 1
                if damaged <= SHOWN:
                    problems.append(f"ledger line {lineno}" + (f", block {block}" if block is not None else "") + f": {e}")
    if damaged > SHOWN:
        problems.append(f"and {damaged - SHOWN} more damaged lines")
    gone = [b for b in range(target) if b not in facts.where]
    if gone:
        problems.append(f"{len(gone)} of {target} blocks have no usable record: {runs_of(gone)}")
    facts.file = whole_file.hexdigest()
    if problems:
        raise Refused(problems)
    # Prefixes only identify candidates. Check every full digest on the
    # second pass before counting a repeated measurement stream.
    last = None
    facts.candidates = set()
    for x in sorted(facts.inputs):
        if x == last:
            facts.candidates.add(x)
        last = x
    facts.inputs = array("Q")
    return facts


def runs_of(blocks, most=12):
    """3, 7 to 9, 12"""
    spans = []
    for b in blocks:
        if spans and spans[-1][1] == b - 1:
            spans[-1][1] = b
        else:
            spans.append([b, b])
    return ", ".join(str(a) if a == b else f"{a} to {b}" for a, b in spans[:most]) + (f" and {len(spans) - most} more ranges" if len(spans) > most else "")


def fingerprint(path, facts):
    """The results fingerprint needs the blocks in order and the ledger is in completion order, so this reads it again by position."""
    h = hashlib.sha256()
    seen = set()
    facts.repeats[1] = 0
    with open(path, "rb") as f:
        for block in sorted(facts.where):
            at, length, was = facts.where[block]
            f.seek(at)
            line = f.read(length)
            if hashlib.sha256(line).digest() != was:
                raise Refused([f"blocks.jsonl changed while it was being read, at block {block}"])
            r = json.loads(line)
            for digest_hex in r["replay_sha256"]:
                if int(digest_hex[:16], 16) in facts.candidates:
                    facts.repeats[1] += digest_hex in seen
                    seen.add(digest_hex)
            del r["row_sha256"]
            h.update(canonical(r))
    return h.hexdigest()


# --- do the four files tell the same story?

def reconcile(m, facts, s, replayed, prints):
    checks, notes, shape = [], [], facts.shape
    blocks, runs = len(facts.where), len(facts.where) * shape.runs

    def same(what, said, found):
        checks.append({"check": what, "recorded": said, "found": found, "ok": type(said) is not bool and said == found or said is found})
    total = lambda share, *names: [sum(t[i] for (f, n, x), t in facts.totals.items() if x == share and n in names) for i in range(3)]
    same("campaign.json: the campaign is complete", m.get("state"), "complete")
    same("campaign.json: committed blocks", m["committed_blocks"], blocks)
    same("campaign.json: blocks needed for the runs requested", m["target_blocks"], -(-m["target_runs"] // shape.runs))
    controls = blocks * shape.seeds
    cpu, wall = sum(x for _, x in sorted(facts.cpu)), [x.get("wall_s") for x in m["sessions"]]
    for k, found in (("kind", m["kind"]), ("name", m["name"]), ("limit_m", m["limit_m"]), ("code_sha256", m.get("code_sha256")), ("sim_version", m.get("sim_version")), ("requested", m["target_runs"]),
                     ("complete", True), ("missing_blocks", []), ("blocks", blocks), ("runs", runs), ("seeds", controls), ("controls", controls), ("fault_settings", len(facts.settings)),
                     ("unsafe", total("unsafe", "all", "control", POOR)[0]), ("misled", total("misled", "all", "control", POOR)[0]), ("unsafe_controls", total("unsafe", "control", POOR)[0]),
                     ("errored_attempts", sum(len(x.get("errors", [])) for x in m["sessions"])), ("cpu_hours", round(cpu / 3600, 3)), ("cpu_s_per_run", round(cpu / runs, 5)),
                     ("wall_hours", round(sum(wall) / 3600, 3) if all(map(number, wall)) else None), ("blocks_sha256", prints)):
        same(f"summary.json: {k}", s.get(k), found)
    same("summary.json: sessions are those in campaign.json", s.get("sessions") == m["sessions"], True)

    # Every share in the summary: count, runs, blocks and rate.
    filters = s.get("filters") if isinstance(s.get("filters"), dict) else {}
    same("summary.json: estimators", sorted(filters), sorted(shape.filters))
    apart = []
    for f in shape.filters:
        told = filters.get(f) if isinstance(filters.get(f), dict) else {}
        same(f"summary.json: {f}: runs", told.get("runs"), sum(facts.totals.get((f, n, "unsafe"), [0, 0])[1] for n in ("all", "control", POOR)))
        kinds = told.get("kinds") if isinstance(told.get("kinds"), dict) else {}
        have = [n for n in ("control", POOR, *shape.families, "combined") if (f, n, "unsafe") in facts.totals]
        same(f"summary.json: {f}: conditions", sorted(kinds), sorted(have))
        for name, x, shares in [(n, kinds.get(n), SHARES) for n in have] + [("all", told.get("all_faults"), ("unsafe", "misled", "unsafe_though_control_was_safe"))]:
            x, wrong, figures = x if isinstance(x, dict) else {}, [], 0
            for share in shares:
                k, n, b = facts.totals[f, name, share]
                want = {"count": k, "runs": n, "rate": k / n if n else None, **({"blocks": b} if n else {})}
                got = x.get(share) if isinstance(x.get(share), dict) else {}
                figures += len(want)
                wrong += [f"{share} {q} is {got.get(q)!r}, the ledger gives {want[q]!r}" for q in want if got.get(q) != want[q]]
                if share in ("unsafe", "misled", "vertical") and n and isinstance(got.get("ci95"), list):
                    apart.append((f, name, {"unsafe": "h", "vertical": "v", "misled": "misled"}[share], got["ci95"]))
            if name != "all":
                for q in ("missed", "already_alarmed"):
                    figures += 1
                    wrong += [f"{q} is {x.get(q)!r}, the ledger gives {facts.totals[f, name, q][0]}"] * (x.get(q) != facts.totals[f, name, q][0])
            same(f"summary.json: {f}, {name}: {figures} figures", "; ".join(wrong[:4]) or "all equal", "all equal")

    did = [x.get("blocks") for x in m["sessions"]]
    if not all(map(whole, did)) or sum(did) > blocks or sum(did) < blocks and all(x.get("state") == "finished" for x in m["sessions"]):
        same("campaign.json: blocks flown by its sessions", did, f"a total of {blocks}")
    elif sum(did) < blocks:
        notes.append(f"The sessions in campaign.json account for {sum(did):,} blocks and the ledger holds {blocks:,}. An interruption can leave the session checkpoint behind the ledger by "
                     f"{blocks - sum(did)} blocks. Those blocks are in the ledger and pass every check. Treat saved wall time as a lower bound.")

    # The replay checks.
    rows = replayed["runs"]
    same("replayed.json: fingerprint of the ledger it replayed", replayed.get("blocks_sha256"), prints)
    same("replayed.json: code_sha256", replayed.get("code_sha256"), m.get("code_sha256"))
    for k, found in (("failures_replayed", sum(x["unsafe"][0] is True for x in rows)), ("safe_runs_replayed", sum(x["unsafe"][0] is False for x in rows)),
                     ("hashes_checked", sum(x.get("hash_matches") is not None for x in rows)), ("agreed", sum(x["agrees"] for x in rows))):
        same(f"replayed.json: {k}", replayed.get(k), found)
    same("replayed.json: its list of disagreements", replayed.get("disagreed") == [{k: v for k, v in x.items() if k != "ledger"} for x in rows if not x["agrees"]], True)
    wrong = [w for x in rows for w in replay_problems(x, m, shape, replayed)]
    same(f"replayed.json: all {len(rows)} checks match the ledger", "; ".join(wrong[:4]) or "yes", "yes")
    return checks, notes, apart


def replay_problems(x, m, shape, replayed):
    """What one replay check says, against the ledger and against itself."""
    told, i = x["ledger"], f"block {x['block']}, run {x['run']}"
    pairs = [("filter", x.get("filter"), told["filter"]), ("seed", x.get("seed"), f"{m['name']}/{x['block']}/{x['run'] % shape.seeds}"), ("unsafe", x["unsafe"][0], told["unsafe"] == "1")]
    if "error" not in x:  # a replay that crashed records no more than this
        pairs += [("scenario", x.get("scenario"), told["scenario"]), ("misled", x["misled"][0], told["misled"] == "1"), ("worst_m", x["worst_m"][0], round(told["worst"], 3)),
                  ("hash_matches", x.get("hash_matches"), x.get("replay_sha256") == told["replay_sha256"]), ("agrees", x["agrees"], not x.get("mismatches"))]
    out = [f"{i}: {k} is {a!r:.60}, the ledger gives {b!r:.60}" for k, a, b in pairs if a != b]
    if x["agrees"]:
        if "error" in x or x.get("hash_matches") is not True or x["unsafe"][0] is not x["unsafe"][1] or x["misled"][0] is not x["misled"][1]:
            out.append(f"{i}: it says it agrees, and its own values do not")
        elif abs(x["worst_m"][0] - x["worst_m"][1]) > max(replayed["tolerance_m"], replayed["tolerance_relative"] * abs(x["worst_m"][0])) + 0.0011:
            out.append(f"{i}: it says it agrees, and its worst errors are further apart than the tolerance")
    return out


def replay_rows(x, shape):
    """The list in replayed.json, once each entry is well formed."""
    bad, seen, rows = [], set(), x.get("runs")
    if not isinstance(rows, list) or not all(number(x.get(k)) and x[k] >= 0 for k in ("tolerance_m", "tolerance_relative")):
        raise Refused(["replayed.json: its list of runs or its tolerance is missing"])
    pair = lambda v, ok: isinstance(v, list) and len(v) == 2 and all(map(ok, v))
    truth = lambda v: type(v) is bool
    for i, r in enumerate(rows):
        fine = isinstance(r, dict) and whole(r.get("block")) and r["block"] < shape.m["target_blocks"] and whole(r.get("run")) and r["run"] < shape.runs and truth(r.get("agrees"))
        if fine and "error" in r:
            fine = isinstance(r["error"], str) and isinstance(r.get("unsafe"), list) and len(r["unsafe"]) == 2 and truth(r["unsafe"][0])
        elif fine:
            fine = pair(r.get("unsafe"), truth) and pair(r.get("misled"), truth) and pair(r.get("worst_m"), number) and isinstance(r.get("mismatches"), list) and all(isinstance(q, str) for q in r["mismatches"])
        if not fine:
            bad.append(f"replayed.json: entry {i + 1} is malformed")
        elif (r["block"], r["run"]) in seen:
            bad.append(f"replayed.json: block {r['block']}, run {r['run']} is listed twice")
        else:
            seen.add((r["block"], r["run"]))
    if bad:
        raise Refused(bad[:SHOWN])
    return rows


# --- rates and their uncertainty

def t95(df):
    """The two-sided 95% point of Student's t, close enough from four degrees of freedom up."""
    z = 1.959963985
    return z + (z ** 3 + z) / (4 * df) + (5 * z ** 5 + 16 * z ** 3 + 3 * z) / (96 * df ** 2) + (3 * z ** 7 + 19 * z ** 5 + 17 * z ** 3 - 15 * z) / (384 * df ** 3)


def interval(ks, ns):
    """A 95% interval for sum(ks) / sum(ns) in which blocks, not runs, are the independent trials. None below five blocks.

    The spread between blocks says how many independent runs the sample is worth. A Wilson interval is then taken for
    that many. When no run or every run failed there is no spread to measure, and each block counts as one trial.
    """
    use = [(k, n) for k, n in zip(ks, ns) if n]
    b, k, n = len(use), sum(k for k, _ in use), sum(n for _, n in use)
    if b < 5:
        return None
    p, worth = k / n, float(b)
    if 0 < k < n:
        spread = sum((x - p * y) ** 2 for x, y in use) * b / (b - 1) / n ** 2
        worth = min(float(n), p * (1 - p) / spread) if spread else float(n)
    t = t95(b - 1)
    middle, wide = (p + t * t / (2 * worth)) / (1 + t * t / worth), t * math.sqrt(p * (1 - p) / worth + t * t / (4 * worth ** 2)) / (1 + t * t / worth)
    return [0.0 if k == 0 else max(0.0, middle - wide), 1.0 if k == n else min(1.0, middle + wide)]


def tally(facts):
    """{(estimator, condition, outcome): share} with every run counted and no other filter applied."""
    s, per = facts.shape, {}
    count = lambda x: bin(x).count("1")
    for b in range(s.m["target_blocks"]):
        f, at, mine = s.m["filters"][b % len(s.m["filters"])], b * (1 + s.slots), {}
        for k in range(s.slots):
            kind = s.kinds[facts.meta[at + 1 + k]]
            h, v, m = (facts.bits[q][b * s.slots + k] for q in "hvm")
            for name in [POOR if not k and facts.meta[at] else kind] + ["all"] * bool(k):
                for o, hit in OUTCOMES.items():
                    t = mine.setdefault((f, name, o), [0, 0])
                    t[0] += count(hit(h, v, m))
                    t[1] += s.seeds
        for key, (k, n) in mine.items():
            ks, ns = per.setdefault(key, (array("H"), array("H")))
            ks.append(k)
            ns.append(n)
    return {key: {"count": sum(ks), "runs": sum(ns), "blocks": len(ks), "rate": sum(ks) / sum(ns), "ci95": interval(ks, ns)} for key, (ks, ns) in per.items()}


# --- putting it together

def command(x, seeds):
    slot, index = divmod(x["run"], seeds)
    return (f"python -m deadreckon.bench.cli campaign replay --out \"$CAMPAIGN\" --block {x['block']} --slot {slot} --index {index} "
            f"--save replay-{x['block']}-{slot}-{index}")


def build(folder, revision=None):
    """(the facts for atlas.json, the data for the page). Raises Refused."""
    folder = Path(folder)
    before = {n: stamp(folder / n) for n in FILES}
    gone = [n for n in FILES if before[n] is None]
    if gone:
        raise Refused([f"{n} is missing" for n in gone])
    (m, a), (s, b), (replayed, c) = (small(folder, n) for n in ("campaign.json", "summary.json", "replayed.json"))
    shape = Shape(plan(m))
    rows, wanted = replay_rows(replayed, shape), {}
    for x in rows:
        wanted.setdefault(x["block"], []).append(x)
    facts = scan(folder / "blocks.jsonl", shape, wanted)
    prints = fingerprint(folder / "blocks.jsonl", facts)
    try:
        checks, notes, apart = reconcile(m, facts, s, replayed, prints)
    except (TypeError, AttributeError, KeyError) as e:
        raise Refused([f"summary.json, campaign.json or replayed.json is malformed: {type(e).__name__} {e}"]) from None
    wrong = [f"{x['check']}: recorded {json.dumps(x['recorded']):.300}, found {json.dumps(x['found']):.200}" for x in checks if not x["ok"]]
    if {n: stamp(folder / n) for n in FILES} != before:
        wrong.append("a file changed while it was being read")
    if wrong:
        raise Refused(wrong)
    shares = tally(facts)
    gap = max((abs(p - q) for f, name, o, ci in apart for p, q in zip(shares[f, name, o]["ci95"] or ci, ci)), default=0.0)
    same_inputs, repeated = facts.repeats
    if repeated:
        notes.append(f"{repeated:,} runs repeated a full input hash seen earlier. "
                     + (f"All repeats are accounted for by {same_inputs:,} duplicate scenario slots within blocks. "
                        if repeated == same_inputs * shape.seeds else "")
                     + "Different configured faults can produce the same measurements. Counts include repeats. "
                       "Intervals group the runs by block.")
    hashes = {"campaign.json": a, "blocks.jsonl": facts.file, "summary.json": b, "replayed.json": c}
    state = lambda x: "agrees" if x["agrees"] else "did not finish" if "error" in x else "disagrees"
    told = sorted(rows, key=lambda x: (x["block"], x["run"]))
    out = {"format": 1, "kind": "campaign-atlas", "ok": True, "campaign": m["name"], "inputs": hashes, "results_fingerprint": prints, "code_sha256": m.get("code_sha256"), "revision_supplied": revision,
           "limits_m": {"horizontal": m["limit_m"], "vertical": m["vertical_limit_m"]}, "runs": len(facts.where) * shape.runs, "blocks": len(facts.where), "checks": checks, "notes": notes,
           "not_checked": NOT_CHECKED, "largest_gap_to_summary_interval": round(gap, 5),
           "results": [{"estimator": f, "condition": n, "outcome": o, **x} for (f, n, o), x in sorted(shares.items(), key=lambda q: (shape.filters.index(q[0][0]), ["control", POOR, *shape.families, "combined", "all"].index(q[0][1])))],
           "replays": [{"block": x["block"], "slot": x["run"] // shape.seeds, "index": x["run"] % shape.seeds, "estimator": x["filter"], "seed": x["seed"], "scenario": x["ledger"]["scenario"], "result": state(x),
                        "command": command(x, shape.seeds)} for x in told]}
    little = lambda x: (x if sys.byteorder == "little" else (lambda y: (y.byteswap(), y)[1])(array("I", x))).tobytes()
    text = lambda raw: base64.b64encode(raw).decode()
    page = {"name": m["name"], "revision": revision, "code": m.get("code_sha256"), "limits": [m["limit_m"], m["vertical_limit_m"]], "blocks": out["blocks"], "seeds": shape.seeds, "slots": shape.slots,
            "filters": shape.filters, "turns": [shape.filters.index(f) for f in m["filters"]], "kinds": shape.kinds, "mix": m["mix"], "meta": text(bytes(facts.meta)), **{k: text(little(facts.bits[k])) for k in "hvm"},
            "tolerance": [replayed["tolerance_m"], replayed["tolerance_relative"]], "inputs": hashes, "fingerprint": prints, "checks": checks, "notes": notes, "not_checked": NOT_CHECKED,
            "replays": [{"b": x["block"], "r": x["run"], "s": x["ledger"]["scenario"], "sha": x["ledger"]["replay_sha256"], "state": state(x), "worst": x.get("worst_m"), "why": x.get("error") or ", ".join(x.get("mismatches", [])),
                         "c": command(x, shape.seeds)} for x in told]}
    return out, page


def stamp(path):
    try:
        s = os.stat(path)
        return s.st_size, s.st_mtime_ns, s.st_ino
    except OSError:
        return None


def esc(x):
    return str(x).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;")


def refusal(problems):
    """What replaces the atlas when the records cannot be trusted, so that an earlier one is not mistaken for it."""
    return shell("No atlas", f"<h1>No atlas: the campaign's records do not add up</h1><p>Nothing is plotted, because {'a problem was' if len(problems) == 1 else f'{len(problems)} problems were'} found.</p><ul>"
                 + "".join(f"<li>{esc(x)}</li>" for x in problems) + "</ul><p>Restore the original files and run atlas.py again.</p>", "")


def shell(title, body, script):
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:">
<title>{esc(title)}</title><style>{CSS}</style></head><body><main>
{body}
</main>{script}</body></html>
"""


def render(page):
    data = json.dumps(page, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    return shell(f"Campaign atlas: {page['name']}", BODY, f"<script type='application/json' id='data'>{data}</script><script>{CORE}</script><script>{UI}</script>")


# --- the page

CSS = r"""
:root{color-scheme:light;--ink:#172d32;--soft:#46615f;--green:#006d62;--red:#a94222;--line:#cfdbd7;--paper:#f4f7f5;--mark:#2a6fc0;--pale:#bcd4ee}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.5 -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1120px;margin:auto;padding:24px 32px 56px}header{display:flex;justify-content:space-between;align-items:baseline;gap:16px;padding:8px 0 14px;border-bottom:2px solid var(--ink)}
header b{font-size:21px;letter-spacing:-.6px}header span{color:var(--green);font-size:14px}
h1{font-size:clamp(30px,4.4vw,50px);line-height:1.08;letter-spacing:-.035em;margin:34px 0 12px;max-width:900px;text-wrap:balance}h2{font-size:24px;letter-spacing:-.02em;margin:44px 0 8px}h3{font-size:17px;margin:0 0 6px}
p,li{max-width:78ch}p{margin:8px 0 14px}ul{padding-left:20px}li{margin:6px 0}.deck{font-size:18px;color:var(--soft)}.small{font-size:14px;color:var(--soft)}
.controls{position:sticky;top:0;z-index:2;background:var(--paper);border-bottom:1px solid var(--line);padding:12px 0;margin:22px 0 0;display:grid;grid-template-columns:auto auto 1fr;gap:12px 20px;align-items:end}
fieldset{border:0;padding:0;margin:0;min-width:0}legend,.selects label>span,.find label>span{display:block;font-size:13px;color:var(--soft);padding:0;margin-bottom:4px}
.seg{display:flex;flex-wrap:wrap;border:1px solid #91a7a1;border-radius:7px;overflow:hidden;background:#fff;width:fit-content}.seg label{position:relative;cursor:pointer}.seg input{position:absolute;opacity:0;inset:0;margin:0;cursor:pointer}
.seg span{display:block;padding:7px 12px;font-size:14px;border-right:1px solid #d5dfdc}.seg label:last-child span{border-right:0}.seg input:checked+span{background:var(--ink);color:#fff}.seg input:focus-visible+span{outline:3px solid var(--mark);outline-offset:-3px}
.selects{grid-column:1/-1;display:flex;flex-wrap:wrap;gap:12px 20px;align-items:end}
select,button,input[type=search]{font:inherit;font-size:14px;color:var(--ink);background:#fff;border:1px solid #91a7a1;border-radius:7px;padding:7px 11px;max-width:100%}button{cursor:pointer}button:hover{background:#e7eeeb}:focus-visible{outline:3px solid var(--mark);outline-offset:1px}
.answer{background:#fff;border:1px solid var(--line);border-radius:10px;padding:18px 22px;margin:22px 0 10px}.answer b{display:block;font-size:34px;letter-spacing:-.02em;line-height:1.2}.answer p{margin:4px 0 0}
.scroll{overflow-x:auto;background:#fff;border:1px solid var(--line);border-radius:10px}table{border-collapse:collapse;width:100%;font-size:14px}th,td{padding:8px 14px;text-align:right;border-bottom:1px solid #e5eae8;white-space:nowrap}
th{font-size:13px;font-weight:600;background:#e9efed}th:first-child,td:first-child{text-align:left}tbody tr:last-child td{border-bottom:0}tbody th{background:none;font-weight:400}td.wrap{white-space:normal;text-align:left;overflow-wrap:anywhere}
#rates td:first-child button{border:0;background:none;padding:2px 0;text-align:left;text-decoration:underline;text-decoration-color:#91a7a1;text-underline-offset:3px}#rates tr.on{background:#e8f0f9}#rates tr.on td:first-child button{font-weight:600}#rates tr.gap td{border-top:2px solid #c6d3cf}
.track{position:relative;height:18px;min-width:230px;background:linear-gradient(90deg,#d5dfdc 1px,transparent 1px) 0 0/25% 100%;border-right:1px solid #d5dfdc}.track i{position:absolute;top:2px;height:14px;min-width:2px;background:var(--pale);border-radius:2px}
.track u{position:absolute;top:5px;width:8px;height:8px;margin-left:-4px;border-radius:50%;background:var(--mark)}.ends{display:flex;justify-content:space-between;min-width:230px;font-weight:400}
.pair{display:grid;grid-template-columns:minmax(0,5fr) minmax(0,6fr);gap:14px;margin-top:12px}.card{background:#fff;border:1px solid var(--line);border-radius:10px;padding:16px 18px;min-width:0}
.bars{display:grid;grid-template-columns:repeat(7,1fr);gap:6px;align-items:end;height:170px;margin-top:10px}.bars div{display:flex;flex-direction:column;justify-content:flex-end;height:100%;text-align:center;font-size:13px}.bars i{display:block;background:var(--mark);border-radius:4px 4px 0 0;min-height:1px}
.under{display:grid;grid-template-columns:repeat(7,1fr);gap:6px;border-top:1px solid #91a7a1;font-size:12px;text-align:center;color:var(--soft);padding-top:4px}
.fit{overflow-x:auto}.card table{font-size:13px}.card th,.card td{padding:7px 8px}.card th{white-space:normal}.none{color:var(--soft);background:#fff;border:1px dashed #91a7a1;border-radius:10px;padding:18px 20px;max-width:none}
.find{display:flex;flex-wrap:wrap;gap:12px 16px;align-items:end;margin:14px 0}.find label{flex:0 1 auto}.find input{width:270px}
#replays{border:1px solid var(--line);border-radius:10px;background:#fff;overflow:hidden}#replays details{border-bottom:1px solid #e5eae8}#replays details:last-child{border:0}#replays summary{cursor:pointer;padding:9px 14px;display:grid;grid-template-columns:210px 150px 1fr 200px 80px;gap:10px;font-size:14px}
#replays summary:hover{background:#f0f5f3}#replays summary::marker{content:""}#replays summary span:first-child::before{content:"+";display:inline-block;width:16px;color:var(--soft)}#replays details[open] summary span:first-child::before{content:"\2212"}
.inside{padding:4px 14px 14px 30px;font-size:14px}.inside dl{display:grid;grid-template-columns:190px 1fr;gap:4px 12px;margin:0 0 10px}.inside dt{color:var(--soft)}.inside dd{margin:0;overflow-wrap:anywhere}
code,pre{font:13px/1.55 ui-monospace,SFMono-Regular,Menlo,monospace}pre{background:var(--ink);color:#e6f8ee;border-radius:8px;padding:12px 14px;margin:0 0 8px;white-space:pre-wrap;overflow-wrap:anywhere}.good{color:var(--green)}.bad{color:var(--red);font-weight:600}
details>summary{cursor:pointer}.more{margin:12px 0}.more>summary{font-weight:600}
@media(max-width:820px){main{padding:14px 15px 40px}.controls{position:static;grid-template-columns:1fr}.pair{grid-template-columns:1fr}#replays summary{grid-template-columns:1fr 1fr;gap:2px 10px}.inside{padding-left:14px}.inside dl{grid-template-columns:1fr;gap:0}.inside dd{margin-bottom:6px}.find label,.find input{width:100%}.selects label{width:100%}.selects select{width:100%}}
@media print{.controls{position:static}}
"""

BODY = r"""
<header><b>deadreckon</b><span>Campaign atlas</span></header>
<h1 id="title">Campaign atlas</h1>
<p class="deck">How often each reference estimator strayed too far under each fault, and what the same flights did without it. These are fast navigation-only simulations. None is an autopilot or a real aircraft.</p>
<noscript><p class="none">This page needs JavaScript to draw its tables. The same numbers are in atlas.json beside it.</p></noscript>
<form class="controls" id="controls" onsubmit="return false">
<fieldset><legend>Estimator</legend><div class="seg" id="f"></div></fieldset>
<fieldset><legend>Counted when a flight crossed, for a full second</legend><div class="seg" id="o"></div></fieldset>
<div class="selects">
<label><span>Fault</span><select id="k"></select></label>
<label><span>The same flight without the fault</span><select id="c"></select></label>
<label><span>IMU</span><select id="i"></select></label>
<button type="button" id="reset">Reset</button></div>
</form>
<section aria-live="polite"><div class="answer" id="answer"></div></section>
<p class="small" id="order"></p>
<div class="scroll" id="rates" tabindex="0" role="region" aria-label="Share of runs that crossed, by condition"></div>
<h2 id="detailtitle"></h2><p id="detailtext"></p><div class="pair" id="detail"></div>
<h2>Why there is no ranking</h2><p id="unmatched"></p><div class="scroll" id="flown" tabindex="0" role="region" aria-label="What each estimator flew"></div>
<h2 id="replaytitle">Replay checks</h2><p id="replaytext"></p>
<details class="more" open><summary>Before running a command</summary><p id="setup"></p><pre id="setupcode"></pre></details>
<div class="find"><label><span>Show</span><select id="show"></select></label><label><span>Find a block, seed, setting or hash</span><input type="search" id="find" autocomplete="off"></label><button type="button" id="copyall"></button></div>
<p class="small" id="found" aria-live="polite"></p><div id="replays"></div>
<h2>Before using a number from this page</h2><ul id="caveats"></ul>
<h2>What was checked</h2><p id="checked"></p>
<details class="more"><summary>Every comparison</summary><div class="scroll" id="checks" tabindex="0" role="region" aria-label="Every comparison"></div></details>
<details class="more"><summary>Files this page was made from</summary><div class="scroll" id="files" tabindex="0" role="region" aria-label="Files"></div></details>
<details class="more"><summary>Not checked</summary><ul id="unchecked"></ul></details>
"""

CORE = r"""
/* Counting only: no page in here, so it can be tested on its own. */
function atlas(d){
const raw=s=>{const b=atob(s),a=new Uint8Array(b.length);for(let i=0;i<b.length;i++)a[i]=b.charCodeAt(i);return a},
words=s=>{const a=raw(s),v=new DataView(a.buffer),o=new Uint32Array(a.length/4);for(let i=0;i<o.length;i++)o[i]=v.getUint32(4*i,true);return o},
meta=raw(d.meta),H=words(d.h),V=words(d.v),M=words(d.m),S=d.slots,every=2**d.seeds-1,
pop=x=>{x-=x>>>1&0x55555555;x=(x&0x33333333)+(x>>>2&0x33333333);x=x+(x>>>4)&0x0f0f0f0f;return Math.imul(x,0x01010101)>>>24},
hit={h:(h,v,m)=>h,v:(h,v,m)=>v,both:(h,v,m)=>h&v,either:(h,v,m)=>h|v,misled:(h,v,m)=>m},
clean={any:()=>every,both:(h,v)=>every&~(h|v),h:(h,v)=>every&~h,v:(h,v)=>every&~v,fail:(h,v)=>h|v},
rows=["control","poor",...d.kinds.slice(1),"all"],
filter=b=>d.turns[b%d.turns.length],poor=b=>meta[b*(1+S)]===1,
row=(b,s)=>s?d.kinds[meta[b*(1+S)+1+s]]:poor(b)?"poor":"control",
wanted=(b,q)=>filter(b)===q.f&&(q.i==="any"||(q.i==="poor")===poor(b)),
allowed=(b,q)=>clean[q.c](H[b*S],V[b*S])&every;
/* For every condition, the failures and eligible runs of each block. */
function select(q){const out={};for(const r of rows)out[r]={ks:[],ns:[]};
 for(let b=0;b<d.blocks;b++){if(!wanted(b,q))continue;const use=allowed(b,q),n=pop(use);if(!n)continue;const mine={};
  for(let s=0;s<S;s++){const j=b*S+s,k=pop(hit[q.o](H[j],V[j],M[j])&use),r=row(b,s);for(const x of s?[r,"all"]:[r]){const t=mine[x]||(mine[x]=[0,0]);t[0]+=k;t[1]+=n}}
  for(const r in mine){out[r].ks.push(mine[r][0]);out[r].ns.push(mine[r][1])}}
 for(const r of rows)Object.assign(out[r],total(out[r].ks,out[r].ns));return out}
function total(ks,ns){let k=0,n=0,b=0;for(let i=0;i<ns.length;i++)if(ns[i]){k+=ks[i];n+=ns[i];b++}return{k,n,blocks:b,rate:n?k/n:null,ci:interval(ks,ns)}}
/* The two-sided 95% point of Student's t, close enough from four degrees of freedom up. */
function t95(f){const z=1.959963985;return z+(z**3+z)/(4*f)+(5*z**5+16*z**3+3*z)/(96*f*f)+(3*z**7+19*z**5+17*z**3-15*z)/(384*f**3)}
/* A Wilson interval for as many independent runs as the spread between blocks says the sample is worth. */
function interval(ks,ns){let b=0,k=0,n=0;for(let i=0;i<ns.length;i++)if(ns[i]){b++;k+=ks[i];n+=ns[i]}if(b<5)return null;
 const p=k/n;let worth=b;if(k>0&&k<n){let s=0;for(let i=0;i<ns.length;i++)if(ns[i])s+=(ks[i]-p*ns[i])**2;s=s*b/(b-1)/n**2;worth=s?Math.min(n,p*(1-p)/s):n}
 const t=t95(b-1),q=1+t*t/worth,mid=(p+t*t/(2*worth))/q,wide=t*Math.sqrt(p*(1-p)/worth+t*t/(4*worth**2))/q;return[k?Math.max(0,mid-wide):0,k===n?1:Math.min(1,mid+wide)]}
/* Blocks by the share of their eligible runs that failed: none, five ranges, all. */
function spread(x){const o=[0,0,0,0,0,0,0];for(let i=0;i<x.ns.length;i++)if(x.ns[i]){const k=x.ks[i],n=x.ns[i];o[k===0?0:k===n?6:Math.min(5,Math.ceil(5*k/n))]++}return o}
/* Same seed, without and with the fault: [clean state][fault state], states being inside both, horizontal only, vertical only, both. */
function pairs(q,r){const o=[0,1,2,3].map(()=>[0,0,0,0]),part=(h,v)=>[every&~(h|v),h&~v,v&~h,h&v];
 for(let b=0;b<d.blocks;b++){if(!wanted(b,q))continue;const use=allowed(b,q);if(!use)continue;const was=part(H[b*S],V[b*S]);
  for(let s=1;s<S;s++){if(r!=="all"&&row(b,s)!==r)continue;const now=part(H[b*S+s],V[b*S+s]);for(let i=0;i<4;i++)for(let j=0;j<4;j++)o[i][j]+=pop(was[i]&now[j]&use)}}return o}
/* One run, as the ledger has it. */
function run(b,r){const s=Math.floor(r/d.seeds),i=r%d.seeds,j=b*S+s,bit=(x,k)=>x[k]>>>i&1;return{b,r,s,i,f:filter(b),row:row(b,s),poor:poor(b),h:bit(H,j),v:bit(V,j),m:bit(M,j),ch:bit(H,b*S),cv:bit(V,b*S)}}
function matches(x,q){return x.f===q.f&&(q.i==="any"||(q.i==="poor")===x.poor)&&(q.k==="all"?x.s>0:x.row===q.k)&&(clean[q.c](x.ch,x.cv)&1)===1}
function flown(f){let n=0,p=0;const kinds={};for(let b=0;b<d.blocks;b++)if(filter(b)===f){n++;p+=poor(b);for(let s=1;s<S;s++){const r=row(b,s);kinds[r]=(kinds[r]||0)+1}}return{blocks:n,poor:p,kinds}}
return{rows,select,interval,t95,spread,pairs,run,matches,flown,crossed:(x,o)=>(hit[o](x.h,x.v,x.m)&1)===1}}
"""

UI = r"""
(()=>{"use strict";
const d=JSON.parse(document.getElementById("data").textContent),A=atlas(d),$=id=>document.getElementById(id),
el=(tag,props,...kids)=>{const e=Object.assign(document.createElement(tag),props||{});e.append(...kids.filter(k=>k!=null));return e},
fill=(id,...kids)=>$(id).replaceChildren(...kids),num=x=>x.toLocaleString("en-US"),many=(n,one,more)=>`${num(n)} ${n===1?one:more}`,
runs=d.blocks*d.slots*d.seeds,[LH,LV]=d.limits,
EST={monitored_ekf:"Monitored EKF",loose_ekf:"Standard EKF",dead_reckoning:"No GPS at all"},est=f=>EST[d.filters[f]]||d.filters[f],
NAME={control:"No fault, IMU within its datasheet",poor:"No fault, IMU worse than its datasheet",drift:"Gradual spoof",jump:"Sudden jump",replay:"Replayed signal",loss:"GPS loss",altitude:"Altitude spoof",gyro_bias:"Gyro bias",accel_bias:"Accelerometer bias",gyro_scale:"Gyro scale error",gyro_stuck:"Gyro stuck",imu_noise:"IMU vibration",combined:"Two or three faults at once",all:"All faults, as mixed in this campaign"},name=k=>NAME[k]||k,
UNIT={drift:{accel:"m/s²",speed:"m/s",cap:"m",heading:"°"},jump:{size:"m",heading:"°"},replay:{delay:"s"},loss:{every:"s",lost:"s"},altitude:{accel:"m/s²",speed:"m/s",cap:"m"},gyro_bias:{size:"°/h"},accel_bias:{size:"mg"},gyro_scale:{size:"ppm"},gyro_stuck:{lasts:"s"},imu_noise:{times:"times normal"}},
ZERO={cap:"no cap",every:"lost throughout"},
OUT={h:["Horizontal",`${LH} m sideways`],v:["Vertical",`${LV} m up or down`],both:["Both",`both ${LH} m sideways and ${LV} m up or down`],either:["Either",`${LH} m sideways or ${LV} m up or down`],misled:["Overconfident",`${LH} m sideways while claiming to be inside it`]},
CLEAN={any:["Any outcome",""],both:["Stayed inside both limits","whose clean flight stayed inside both limits"],h:[`Stayed inside ${LH} m sideways`,`whose clean flight stayed inside ${LH} m sideways`],v:[`Stayed inside ${LV} m up or down`,`whose clean flight stayed inside ${LV} m up or down`],fail:["Crossed a limit even so","whose clean flight crossed a limit too"]},
IMU={any:"Any",ok:"Within its datasheet",poor:"Worse than its datasheet"},SHOW={all:"All replay checks",sel:"Those in the selection above",hit:"Those in the selection that crossed"},
pct=p=>{if(p===null)return"—";if(p===0||p===1)return p*100+"%";const x=100*p,e=Math.min(x,100-x);return x.toFixed(Math.min(5,Math.max(1,1-Math.floor(Math.log10(e)))))+"%"},
range=c=>c?`${pct(c[0])} to ${pct(c[1])}`:"too few blocks",
start={f:0,o:"h",k:d.kinds[1],c:"any",i:"any"},q={...start};
/* The address holds the selection, so a view can be bookmarked. Anything unknown in it is ignored. */
function read(){const h=new URLSearchParams(location.hash.slice(1)),f=d.filters.indexOf(h.get("estimator"));Object.assign(q,start);if(f>=0)q.f=f;
 for(const[k,n,ok]of[["o","outcome",OUT],["c","clean",CLEAN],["i","imu",IMU]])if(Object.hasOwn(ok,h.get(n)||""))q[k]=h.get(n);if(A.rows.includes(h.get("fault")))q.k=h.get("fault")}
function write(){const h=new URLSearchParams({estimator:d.filters[q.f],outcome:q.o,fault:q.k,clean:q.c,imu:q.i});try{history.replaceState(null,"","#"+h)}catch(e){}}
function radios(id,options){fill(id,...options.map(([v,t])=>{const i=el("input",{type:"radio",name:id,value:v});i.addEventListener("change",()=>{q[id]=id==="f"?+v:v;draw()});return el("label",null,i,el("span",{textContent:t}))}))}
function options(id,list,then){fill(id,...list.map(([v,t])=>el("option",{value:v,textContent:t})));$(id).addEventListener("change",then)}
const table=(heads,body)=>el("table",null,el("thead",null,el("tr",null,...heads.map(h=>el("th",{scope:"col"},h)))),el("tbody",null,...body));
const drawn=k=>{const s=d.mix[k];if(!s)return"";return" Settings were drawn from: "+Object.entries(s[1]).map(([n,[lo,hi]])=>{const u=(UNIT[k]||{})[n]||"",unit=u&&!/^°/.test(u)?" "+u:u;return n+" "+(Array.isArray(lo)?[...new Set(lo)].map(v=>v===0&&ZERO[n]?`0 (${ZERO[n]})`:v).join(", "):`${lo} to ${hi}`)+unit}).join("; ")+"."};
const isClean=k=>k==="control"||k==="poor";

function draw(){for(const id of["f","o"])for(const i of $(id).querySelectorAll("input"))i.checked=i.value===String(q[id]);for(const id of["k","c","i"])$(id).value=q[id];write();
 const all=A.select(q);answer(all[q.k]);rates(all);detail(all[q.k]);replays()}
function answer(x){const who=`${est(q.f)}. ${name(q.k)}.`;
 if(isClean(q.k)&&q.c!=="any")return fill("answer",el("b",{textContent:"No answer"}),el("p",{textContent:`${who} A flight without a fault is its own clean flight, so this filter would decide the result. Choose “Any outcome”.`}));
 if(!x.n)return fill("answer",el("b",{textContent:"No matching runs"}),el("p",{textContent:`${who} No run fits these filters, so there is no rate to show. ${q.i!=="any"||q.c!=="any"?"Widen the clean flight or IMU filter.":""}`}));
 fill("answer",el("b",{textContent:pct(x.rate)}),el("p",{textContent:`${who} ${num(x.k)} of ${many(x.n,"run","runs")}${CLEAN[q.c][1]?" "+CLEAN[q.c][1]:""} crossed ${OUT[q.o][1]}.`}),
  el("p",{className:"small",textContent:(x.ci?`95% interval ${range(x.ci)}`:"No interval, because it needs at least five blocks")+`, from ${many(x.blocks,"block","blocks")} of ${d.seeds} seeds.${q.k==="all"?" This rate depends on the campaign's choice of faults.":""}${q.o==="both"?" The two limits need not be crossed at the same moment.":""}`}))}
function rates(all){const ends=el("div",{className:"ends"},...["0%","25%","50%","75%","100%"].map(t=>el("span",{textContent:t})));
 fill("rates",table(["Condition",ends,"Crossed","95% interval","Runs","Blocks"],A.rows.map(k=>{const x=all[k],off=isClean(k)&&q.c!=="any",b=el("button",{type:"button",textContent:name(k)});b.addEventListener("click",()=>{q.k=k;draw()});if(k===q.k)b.setAttribute("aria-current","true");
  const tr=el("tr",{className:(k===q.k?"on":"")+(k==="all"||k===d.kinds[1]?" gap":"")},el("td",null,b));
  if(off||!x.n){tr.append(el("td",{colSpan:5,className:"small",textContent:off?"Is its own clean flight, so this filter does not apply":"No matching runs"}));tr.lastChild.style.textAlign="left";return tr}
  const line=el("div",{className:"track"});line.setAttribute("aria-hidden","true");if(x.ci){const i=el("i");i.style.left=100*x.ci[0]+"%";i.style.width=100*(x.ci[1]-x.ci[0])+"%";line.append(i)}const u=el("u");u.style.left=100*x.rate+"%";line.append(u);
  tr.append(el("td",null,line),el("td",{textContent:pct(x.rate)}),el("td",{textContent:range(x.ci)}),el("td",{textContent:`${num(x.k)} of ${num(x.n)}`}),el("td",{textContent:num(x.blocks)}));return tr})))}
function detail(x){$("detailtitle").textContent=`${name(q.k)}: how it varies between blocks`;const off=isClean(q.k)&&q.c!=="any";
 if(off||!x.n){$("detailtext").textContent="";return fill("detail",el("p",{className:"none",textContent:off?"This filter does not apply to flights without a fault.":"No block has a run that fits these filters."}))}
 const s=A.spread(x),top=Math.max(...s),flat=s[0]+s[6];
 $("detailtext").textContent=`The ${d.seeds} seeds of a block share the same weather, IMU and fault settings, so they tend to succeed or fail together. ${x.blocks===1?"The only block":`In ${num(flat)} of ${num(x.blocks)} blocks`} ${x.blocks===1?(flat?"went all one way":"was split"):"the eligible runs all went the same way"}. That is why the interval counts blocks, not runs.${drawn(q.k)}`;
 const marks=["none","to 20%","to 40%","to 60%","to 80%","under 100%","all"],bars=el("div",{className:"bars"},...s.map((n,i)=>{const b=el("i");b.style.height=100*n/top*.86+"%";return el("div",{title:`${many(n,"block","blocks")}: ${marks[i]} of their runs crossed`},num(n),b)}));
 const left=el("div",{className:"card"},el("h3",{textContent:"Blocks, by the share of their runs that crossed"}),bars,el("div",{className:"under"},...marks.map(t=>el("span",{textContent:t}))));
 if(isClean(q.k))return fill("detail",left,el("div",{className:"card"},el("h3",{textContent:"The same seeds, without and with the fault"}),el("p",{className:"small",textContent:"There is no fault here to compare with. Choose a fault to see what it changed."})));
 const p=A.pairs(q,q.k),state=["Inside both","Horizontal only","Vertical only","Both limits"],sum=a=>a.reduce((x,y)=>x+y,0);
 fill("detail",left,el("div",{className:"card"},el("h3",{textContent:"The same seeds, without and with the fault"}),el("p",{className:"small",textContent:"Runs. Each row is what the clean flight crossed, and each column what the same flight crossed with the fault."}),
  el("div",{className:"fit"},table(["Clean flight",...state,"Runs"],p.map((r,i)=>el("tr",null,el("td",{textContent:state[i]}),...r.map(n=>el("td",{textContent:num(n)})),el("td",{textContent:num(sum(r))})))))))}

const seen=d.replays.map(x=>({...A.run(x.b,x.r),x}));
function chosen(){const show=$("show").value,t=$("find").value.trim().toLowerCase();return seen.filter(y=>(show==="all"||A.matches(y,q)&&!(isClean(q.k)&&q.c!=="any")&&(show==="sel"||A.crossed(y,q.o)))&&(!t||`block ${y.b} slot ${y.s} index ${y.i} ${d.name}/${y.b}/${y.i} ${y.x.s} ${y.x.sha} ${y.x.state} ${est(y.f)} ${name(y.row)}`.toLowerCase().includes(t)))}
const crossedText=y=>y.h&&y.v?"crossed both limits":y.h?"crossed horizontally":y.v?"crossed vertically":"stayed inside";
const copyName=()=>`Copy ${many(chosen().length,"command","commands")}`;
function replays(){const list=chosen();$("found").textContent=`Showing ${num(list.length)} of ${num(seen.length)} replay checks.`;$("copyall").textContent=copyName();$("copyall").disabled=!list.length;
 if(!list.length){const b=el("button",{type:"button",textContent:`Show all ${num(seen.length)}`});b.addEventListener("click",()=>{$("show").value="all";$("find").value="";replays()});
  return fill("replays",el("div",{className:"none"},el("p",{textContent:seen.length?"No replay check fits. The checks were drawn at random from the whole campaign, so a rare combination may have none. The rates above still come from the ledger.":"This campaign has no replay checks."}),seen.length?b:null))}
 fill("replays",...list.map(y=>{const box=el("details",null,el("summary",null,el("span",{textContent:`Block ${y.b}, slot ${y.s}, index ${y.i}`}),el("span",{textContent:est(y.f)}),el("span",{textContent:name(y.row)}),el("span",{textContent:crossedText(y)}),el("span",{className:y.x.state==="agrees"?"good":"bad",textContent:y.x.state})));
  box.addEventListener("toggle",()=>{if(!box.open||box.children.length>1)return;const pre=el("pre",{textContent:y.x.c}),b=el("button",{type:"button",textContent:"Copy command"});b.addEventListener("click",()=>copy(y.x.c,b,()=>"Copy command",pre));
   const w=y.x.worst,facts=[["Seed",`${d.name}/${y.b}/${y.i}`],["Run within the block",`${y.r}`],["Scenario",y.x.s],["Worst horizontal error",w?`${w[0]} m recorded, ${w[1]} m replayed`:"not replayed"],["Overconfident",y.m?"yes":"no"],["Its clean flight",crossedText({h:y.ch,v:y.cv})],["Measurements SHA-256",y.x.sha],["Result",y.x.state+(y.x.why?`: ${y.x.why}`:"")]];
   box.append(el("div",{className:"inside"},el("dl",null,...facts.flatMap(([a,b])=>[el("dt",{textContent:a}),el("dd",{textContent:b})])),pre,b))});return box}))}
async function copy(text,b,name,pre){let done=false;try{await navigator.clipboard.writeText(text);done=true}catch(e){const t=el("textarea",{value:text});document.body.append(t);t.select();try{done=document.execCommand("copy")}catch(e){}t.remove()}
 if(!done&&pre)getSelection().selectAllChildren(pre);b.textContent=done?"Copied":pre?"Selected. Press Copy on the keyboard":"Could not copy";clearTimeout(b.wait);b.wait=setTimeout(()=>{b.textContent=name()},2000)}

/* What does not depend on the selection. */
const words=runs===1e6?"One million":num(runs);$("title").textContent=`${words} simulated flights, and what went wrong in them`;
radios("f",d.filters.map((f,i)=>[i,est(i)]));radios("o",Object.entries(OUT).map(([k,v])=>[k,v[0]]));const change=id=>()=>{q[id]=$(id).value;draw()};
options("k",[["all",name("all")],...A.rows.filter(k=>k!=="all").map(k=>[k,name(k)])],change("k"));options("c",Object.entries(CLEAN).map(([k,v])=>[k,v[0]]),change("c"));options("i",Object.entries(IMU),change("i"));
options("show",Object.entries(SHOW),replays);$("find").addEventListener("input",replays);$("copyall").addEventListener("click",()=>copy(chosen().map(y=>y.x.c).join("\n")+"\n",$("copyall"),copyName));$("reset").addEventListener("click",()=>{Object.assign(q,start);draw()});addEventListener("hashchange",()=>{read();draw()});
$("order").textContent="Rows are in the campaign's own order, not from best to worst. Faults were drawn into different blocks, each at its own range of strengths, so a higher rate does not mean a worse fault. Choose a row for its blocks and its clean flights.";
const flew=d.filters.map((f,i)=>A.flown(i));
$("unmatched").textContent=`Each block belongs to one estimator, so no two estimators flew the same campaign seed. Their mixes also differ, as below. A gap between two estimators' rates here can come from the flights they drew. To compare estimators, fly both on the same recorded flights with deadreckon's release gate.`;
fill("flown",table(["Estimator","Blocks","Seeds","Blocks with a poor IMU","Fault slots with several faults","Seeds shared with another estimator"],flew.map((x,i)=>el("tr",null,el("td",{textContent:est(i)}),...[num(x.blocks),num(x.blocks*d.seeds),`${num(x.poor)} (${pct(x.poor/x.blocks)})`,`${num(x.kinds.combined||0)} (${pct((x.kinds.combined||0)/(x.blocks*(d.slots-1)))})`,"0"].map(t=>el("td",{textContent:t}))))));
const agreed=seen.filter(y=>y.x.state==="agrees").length,bad=seen.filter(y=>y.h).length,good=seen.length-bad;
$("replaytitle").textContent=`Replay checks: ${num(agreed)} of ${num(seen.length)} agree`;
$("replaytext").textContent=`After the campaign, ${num(bad)} runs that crossed ${LH} m sideways and ${num(good)} that did not were drawn at random. Each was simulated again by itself and navigated by a version of its estimator that takes one measurement at a time. To agree, the inputs' SHA-256 and every verdict had to be identical. Errors and claimed radii had to be within ${d.tolerance[0]} m, or ${100*d.tolerance[1]}% if that is larger.`;
$("setup").textContent=`Use a deadreckon checkout whose campaign code hash begins ${String(d.code).slice(0,12)}${d.revision?` (revision ${d.revision})`:""}. The command refuses any other. Run it from that checkout, with NumPy installed. It reads the campaign folder without changing it, flies the run and its clean flight again, and writes a new evidence folder only if both agree with the ledger.`;
$("setupcode").textContent='export CAMPAIGN="/path/to/the/campaign/folder"';
const bound=n=>pct(1-.05**(1/n)),every=agreed===seen.length&&bad&&good;
fill("caveats",...[`These are simulations of reference estimators under faults the campaign chose to test. No rate here is the chance of failure in the field.`,
 `An outcome covers the whole flight, including the time before the fault starts and after it ends. With a poor IMU, many flights fail without any fault. To count only what the fault changed, choose “${CLEAN.both[0]}” for the same flight without the fault.`,
 `“Both” means both limits were crossed at some time in the flight, not necessarily together. “Either” counts a flight once.`,
 `The intervals describe one row at a time. With this many rows and filters, some will miss the true value by chance.`,
 `The replay checks were drawn separately from failures and from the rest, so the share of failures in that list is not a rate.`+(every?` All of them agreed. That still leaves room, at 95% confidence, for up to ${bound(bad)} of the horizontal failures and ${bound(good)} of the other runs to disagree.`:""),
 `The replays share the campaign's simulator and its rules for judging, so they cannot show a mistake in either.`,...d.notes].map(t=>el("li",{textContent:t})));
$("checked").textContent=`The checksum of each of the ${num(d.blocks)} blocks was recomputed, the outcomes of all ${num(runs)} runs were counted again, and ${num(d.checks.length)} comparisons between the four files hold.`;
const show=x=>typeof x==="string"?x:JSON.stringify(x),cell=t=>el("td",{className:"wrap",textContent:t});
fill("checks",table(["Comparison","Recorded","Found"],d.checks.map(c=>el("tr",null,cell(c.check),cell(show(c.recorded)),cell(show(c.found))))));
fill("files",table(["File","SHA-256"],[...Object.entries(d.inputs),["results fingerprint, in block order and without timings",d.fingerprint]].map(([a,b])=>el("tr",null,cell(a),cell(b)))));
fill("unchecked",...d.not_checked.map(t=>el("li",{textContent:t})));
read();draw()})();
"""


def save(path, text):
    """All of the file or none of it."""
    with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".atlas-", delete=False, encoding="utf-8") as f:
        try:
            f.write(text)
            f.close()
            os.chmod(f.name, 0o644)
            os.replace(f.name, path)
        except BaseException:
            os.unlink(f.name)
            raise


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("campaign", metavar="CAMPAIGN_DIR")
    p.add_argument("--out", required=True, metavar="DIR", help="atlas.html and atlas.json go here")
    p.add_argument("--revision", metavar="TEXT", help="the deadreckon revision to name beside the replay commands")
    a = p.parse_args(argv)
    folder, out = Path(a.campaign), Path(a.out)
    if not folder.is_dir():
        p.error(f"{folder} is not a folder")
    if folder.resolve() in (out.resolve(), *out.resolve().parents):
        p.error("--out must be outside the campaign's folder, which is only read")
    try:
        out.mkdir(parents=True, exist_ok=True)
        try:
            facts, page = build(folder, a.revision)
        except Refused as e:
            save(out / "atlas.html", refusal(e.problems))
            save(out / "atlas.json", json.dumps({"format": 1, "kind": "campaign-atlas", "ok": False, "problems": e.problems}, indent=1) + "\n")
            print("No atlas. The records do not add up:\n  " + "\n  ".join(e.problems), file=sys.stderr)
            return 1
        save(out / "atlas.html", render(page))
        save(out / "atlas.json", json.dumps(facts, indent=1, allow_nan=False) + "\n")
    except OSError as e:
        p.error(f"cannot write to {out}: {e.strerror}")
    print(f"{facts['blocks']:,} blocks and {facts['runs']:,} runs checked. {len(facts['checks'])} comparisons hold. {len(facts['replays'])} replay checks listed.")
    for x in facts["notes"]:
        print("Note: " + x)
    print(f"Open {out / 'atlas.html'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
