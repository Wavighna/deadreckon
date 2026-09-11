"""python3 test_atlas.py        Needs Python 3.9 or later and nothing else.

Most tests use small made-up campaigns, whose summaries are counted here the slow way, without atlas.py. The page's
own counting is run in the JavaScript engine that comes with macOS, and skipped where there is none. The last class
reads the actual campaign: set DEADRECKON_CAMPAIGN to its folder.
"""
import contextlib
import hashlib
import io
import json
import os
import random
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import atlas

HERE = Path(__file__).resolve().parent
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"
ACTUAL = os.environ.get("DEADRECKON_CAMPAIGN")
SEEDS, SLOTS, BLOCKS = 25, 5, 60
FILTERS = ["monitored_ekf"] * 5 + ["loose_ekf"] * 4 + ["dead_reckoning"]
MIX = {"drift": [4, {"speed": [0.5, 15, "log"]}], "jump": [3, {"size": [5, 1000, "log"]}], "loss": [3, {"every": [[0, 0, 15], None, "choice"]}], "gyro_bias": [2, {"size": [1, 500, "log"]}]}
POOR = "control, IMU worse than its datasheet"


# --- a made-up campaign, and an independent count of it

def sha(x):
    return hashlib.sha256(x.encode()).hexdigest()


def seal(row):
    row = {k: v for k, v in row.items() if k != "row_sha256"}
    return {**row, "row_sha256": hashlib.sha256(json.dumps(row, sort_keys=True, separators=(",", ":")).encode()).hexdigest()}


def block(b, rng):
    flight = "flight:gust=1.2" + (f",imu={rng.uniform(1.1, 9):.3g}" if b % 7 == 3 else "") + f",start={60 + b},length=100"
    faults = [rng.sample(list(MIX), rng.choice([1, 1, 2, 3])) for _ in range(SLOTS - 1)]
    row = {"block": b, "filter": FILTERS[b % 10], "scenarios": [flight] + ["+".join(f"{f}:{next(iter(MIX[f][1]))}={i + 1}.5" for f in fs) + "+" + flight for i, fs in enumerate(faults)]}
    out = {k: [] for k in ("unsafe", "misled", "false_alarm", "detection", *atlas.NUMBERS)}
    for s in range(SLOTS):
        lies, chance = s and bool({"drift", "jump"} & set(faults[s - 1])), rng.choice([0, 0.02, 0.3, 0.9, 1])
        for _ in range(SEEDS):
            h, v = rng.random() < chance, rng.random() < chance / 2
            m, d = h and rng.random() < 0.4, rng.choice("123") if lies else "0"
            for k, x in {"unsafe": "01"[h], "misled": "01"[m], "false_alarm": rng.choice("0001"), "detection": d, "unsafe_at_s": 99.2 if h else None, "worst_before_m": 1.5, "worst_during_m": 80.25 if h else 9.0,
                         "worst_after_m": 3.0, "end_m": 2.0, "nees": 1.0, "latency_s": 4.0 if d == "1" else None, "max_vertical_m": 33.0 if v else 4.0, "vertical_at_s": 101.0 if v else None,
                         "error_out_s": 120.0 if h and rng.random() < 0.3 else None, "bound_out_s": 130.0 if rng.random() < 0.1 else None}.items():
                out[k].append(x)
    n = SEEDS * SLOTS
    for k in atlas.NUMBERS:
        out[k] = out[k] or [1.0] * n
    for k in ("unsafe", "misled", "false_alarm", "detection"):
        out[k] = "".join(out[k])
    row.update(out, replay_sha256=[sha(f"{b}/{r}") for r in range(n)], cpu_s=2.5, wall_s=2.6)
    bad = [i for i, x in enumerate(row["unsafe"]) if x == "1"]
    row["audit"] = {"run": bad[0], "replay_sha256": row["replay_sha256"][bad[0]]} if bad else None
    return seal(row)


def runs(rows):
    """Every run as plain facts: the slow, obvious way."""
    for row in rows:
        for r in range(SEEDS * SLOTS):
            s, i = divmod(r, SEEDS)
            faults = [x.split(":")[0] for x in row["scenarios"][s].split("+")][:-1]
            h, v = (lambda j: (row["unsafe"][j] == "1", row["vertical_at_s"][j] is not None))(r)
            ch, cv = row["unsafe"][i] == "1", row["vertical_at_s"][i] is not None
            poor = "imu=" in row["scenarios"][0]
            yield {"block": row["block"], "f": row["filter"], "s": s, "poor": poor, "kind": faults[0] if len(faults) == 1 else "combined" if faults else "poor" if poor else "control", "h": h, "v": v,
                   "m": row["misled"][r] == "1", "ch": ch, "cv": cv, "det": row["detection"][r], "fa": row["false_alarm"][r] == "1", "eo": row["error_out_s"][r] is not None, "bo": row["bound_out_s"][r] is not None}


def share(use, hit):
    k, n = sum(map(hit, use)), len(use)
    return {"count": k, "runs": n, "blocks": len({x["block"] for x in use}), "rate": k / n, "ci95": [k / n, k / n]} if n else {"count": 0, "runs": 0, "rate": None, "ci95": None}


def fingerprint(rows):
    h = hashlib.sha256()
    for r in sorted(rows, key=lambda r: r["block"]):
        h.update(json.dumps({k: v for k, v in r.items() if k not in ("cpu_s", "wall_s", "row_sha256")}, separators=(",", ":"), sort_keys=True).encode())
    return h.hexdigest()


def summary(rows, m):
    every, filters = list(runs(rows)), {}
    for f in dict.fromkeys(FILTERS):
        mine, kinds = [x for x in every if x["f"] == f], {}
        for kind in ("control", "poor", *MIX, "combined"):
            use = [x for x in mine if x["kind"] == kind]
            if use:
                kinds[POOR if kind == "poor" else kind] = {
                    "unsafe": share(use, lambda x: x["h"]), "misled": share(use, lambda x: x["m"]), "vertical": share(use, lambda x: x["v"]),
                    "unsafe_though_control_was_safe": share([x for x in use if not x["ch"]], lambda x: x["h"]), "detected": share([x for x in use if x["det"] != "0"], lambda x: x["det"] == "1"),
                    "false_alarm": share(use, lambda x: x["fa"]), "error_out_500m": share(use, lambda x: x["eo"]), "bound_out_500m": share(use, lambda x: x["bo"]),
                    "missed": sum(x["det"] == "2" for x in use), "already_alarmed": sum(x["det"] == "3" for x in use)}
        fault = [x for x in mine if x["s"]]
        filters[f] = {"runs": len(mine), "kinds": kinds, "all_faults": {"unsafe": share(fault, lambda x: x["h"]), "misled": share(fault, lambda x: x["m"]),
                                                                        "unsafe_though_control_was_safe": share([x for x in fault if not x["ch"]], lambda x: x["h"])}}
    cpu = sum(r["cpu_s"] for r in rows)
    return {"kind": "navigation-only", "name": m["name"], "runs": len(every), "blocks": len(rows), "complete": True, "requested": m["target_runs"], "missing_blocks": [], "errored_attempts": 0,
            "seeds": len(rows) * SEEDS, "controls": len(rows) * SEEDS, "fault_settings": len({x for r in rows for x in r["scenarios"][1:]}), "limit_m": 50.0, "unsafe": sum(x["h"] for x in every),
            "misled": sum(x["m"] for x in every), "unsafe_controls": sum(x["h"] for x in every if not x["s"]), "cpu_hours": round(cpu / 3600, 3), "cpu_s_per_run": round(cpu / len(every), 5),
            "wall_hours": round(sum(s["wall_s"] for s in m["sessions"]) / 3600, 3), "sessions": m["sessions"], "code_sha256": m["code_sha256"], "sim_version": "0.1.0", "blocks_sha256": fingerprint(rows), "filters": filters}


def replays(rows, m, picks):
    out = []
    for b, r in picks:
        row = next(x for x in rows if x["block"] == b)
        w, h, s = max(row[k][r] for k in ("worst_before_m", "worst_during_m", "worst_after_m")), row["unsafe"][r] == "1", row["misled"][r] == "1"
        out.append({"filter": row["filter"], "scenario": row["scenarios"][r // SEEDS], "seed": f"{m['name']}/{b}/{r % SEEDS}", "replay_sha256": row["replay_sha256"][r], "block": b, "run": r, "mismatches": [], "hash_matches": True,
                    "unsafe": [h, h], "misled": [s, s], "worst_m": [w, w], "agrees": True})
    return recount({"tolerance_m": 0.5, "tolerance_relative": 0.001, "runs": out, "blocks_sha256": fingerprint(rows), "code_sha256": m["code_sha256"]})


def recount(x):
    rows = x["runs"]
    return {**x, "failures_replayed": sum(r["unsafe"][0] for r in rows), "safe_runs_replayed": sum(not r["unsafe"][0] for r in rows), "hashes_checked": sum(r["hash_matches"] is not None for r in rows),
            "agreed": sum(r["agrees"] for r in rows), "disagreed": [r for r in rows if not r["agrees"]]}


def manifest(blocks=BLOCKS):
    return {"format": 2, "kind": "navigation-only", "name": "made-up", "limit_m": 50.0, "vertical_limit_m": 20, "seeds_per_block": SEEDS, "faults_per_seed": SLOTS - 1, "filters": FILTERS, "mix": MIX, "code_sha256": "c" * 64,
            "sim_version": "0.1.0", "sessions": [{"state": "interrupted", "errors": [], "blocks": 20, "wall_s": 100.5}, {"state": "finished", "errors": [], "blocks": blocks - 22, "wall_s": 300.25}],
            "target_runs": blocks * SEEDS * SLOTS, "target_blocks": blocks, "state": "complete", "committed_blocks": blocks}


class Campaign:
    """The four files, held as data so that a test can change any of them before they are written."""

    def __init__(self):
        rng = random.Random(4)
        self.m, self.rows = manifest(), [block(b, rng) for b in range(BLOCKS)]
        self.order = list(range(BLOCKS))
        rng.shuffle(self.order)
        self.picks = [(b, rng.randrange(SEEDS * SLOTS)) for b in range(0, BLOCKS, 2)]
        self.recount()

    def recount(self):
        self.s, self.x = summary(self.rows, self.m), replays(self.rows, self.m, self.picks)

    def write(self, folder):
        folder.mkdir(exist_ok=True)
        (folder / "campaign.json").write_text(json.dumps(self.m))
        (folder / "blocks.jsonl").write_text("".join(json.dumps(self.rows[i], separators=(",", ":")) + "\n" for i in self.order))
        (folder / "summary.json").write_text(json.dumps(self.s))
        (folder / "replayed.json").write_text(json.dumps(self.x))
        return folder


BASE = json.dumps(Campaign().__dict__)


def campaign():
    c = Campaign.__new__(Campaign)
    c.__dict__.update(json.loads(BASE))
    return c


class Case(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.t)

    def run_atlas(self, folder, *more):
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            try:
                code = atlas.main([str(folder), "--out", str(self.t / "out"), *more])
            except SystemExit as e:
                code = e.code
        return code, said.getvalue()

    def refused(self, folder, *words):
        """No atlas, for the reason given, and an earlier one does not survive."""
        out = self.t / "out"
        out.mkdir(exist_ok=True)
        (out / "atlas.html").write_text("an earlier atlas")
        code, said = self.run_atlas(folder)
        self.assertEqual(code, 1, said)
        page, facts = (out / "atlas.html").read_text(encoding="utf-8"), json.loads((out / "atlas.json").read_text(encoding="utf-8"))
        self.assertIn("No atlas", page)
        self.assertNotIn("<script", page)
        self.assertIs(facts["ok"], False)
        for w in words:
            self.assertIn(w, said)
            self.assertIn(w, "\n".join(facts["problems"]))
        return said


# --- what a good campaign gives

class Good(Case):
    def test_it_builds_and_leaves_the_campaign_alone(self):
        folder = campaign().write(self.t / "c")
        before = {f.name: (f.read_bytes(), f.stat().st_mtime_ns) for f in folder.iterdir()}
        code, said = self.run_atlas(folder, "--revision", "abc")
        self.assertEqual(code, 0, said)
        self.assertEqual(before, {f.name: (f.read_bytes(), f.stat().st_mtime_ns) for f in folder.iterdir()})
        out = self.t / "out"
        self.assertEqual(sorted(f.name for f in out.iterdir()), ["atlas.html", "atlas.json"])
        first = [(out / n).read_bytes() for n in ("atlas.html", "atlas.json")]
        self.run_atlas(folder, "--revision", "abc")
        self.assertEqual(first, [(out / n).read_bytes() for n in ("atlas.html", "atlas.json")])
        page = first[0].decode()
        self.assertIn("default-src 'none'", page)
        self.assertFalse(re.search(r"https?:|src=|@import|url\(|fetch\(|XMLHttp|WebSocket|sendBeacon", page))
        self.assertNotIn(str(self.t), page + first[1].decode())

    def test_every_count_matches_the_slow_way(self):
        c = campaign()
        facts, _ = atlas.build(c.write(self.t / "c"))
        every = list(runs(c.rows))
        hit = {"h": lambda x: x["h"], "v": lambda x: x["v"], "both": lambda x: x["h"] and x["v"], "either": lambda x: x["h"] or x["v"], "misled": lambda x: x["m"]}
        for r in facts["results"]:
            kind = "poor" if r["condition"] == POOR else r["condition"]
            use = [x for x in every if x["f"] == r["estimator"] and (x["s"] > 0 if kind == "all" else x["kind"] == kind)]
            self.assertEqual((r["count"], r["runs"], r["blocks"]), (sum(map(hit[r["outcome"]], use)), len(use), len({x["block"] for x in use})))
        self.assertEqual(sum(r["count"] for r in facts["results"] if r["outcome"] == "h" and r["condition"] in ("all", "control", POOR)), c.s["unsafe"])

    def test_ledger_order_does_not_matter(self):
        c = campaign()
        first = atlas.build(c.write(self.t / "c"))
        c.order.sort()
        again = atlas.build(c.write(self.t / "c"))
        for facts, _ in (first, again):  # the page holds the same dictionary
            facts["inputs"].pop("blocks.jsonl")
        self.assertEqual(first, again)

    def test_an_interrupted_session_is_noted_and_other_gaps_are_not_excused(self):
        c = campaign()
        self.assertIn("account for 58 blocks and the ledger holds 60", atlas.build(c.write(self.t / "c"))[0]["notes"][0])
        c.m["sessions"][0]["state"] = "finished"
        c.recount()
        self.refused(c.write(self.t / "c"), "blocks flown by its sessions")

    def test_repeated_inputs_are_noted(self):
        c = campaign()
        c.rows[4]["replay_sha256"][50:75] = c.rows[4]["replay_sha256"][25:50]
        c.rows[4]["audit"] = None if "1" not in c.rows[4]["unsafe"] else {"run": c.rows[4]["unsafe"].index("1"), "replay_sha256": c.rows[4]["replay_sha256"][c.rows[4]["unsafe"].index("1")]}
        c.rows[4] = seal(c.rows[4])
        c.recount()
        self.assertTrue(any(n.startswith("25 runs repeated a full input hash seen earlier. All repeats are accounted for by 1 duplicate scenario slot") for n in atlas.build(c.write(self.t / "c"))[0]["notes"]))

    def test_shared_digest_prefix_is_not_a_repeat(self):
        c = campaign()
        row = c.rows[4]
        values = row["replay_sha256"]
        values[-1] = values[-2][:16] + "f" * 48
        c.rows[4] = seal(row)
        c.recount()
        notes = atlas.build(c.write(self.t / "c"))[0]["notes"]
        self.assertFalse(any("repeated a full input hash" in note for note in notes))

    def test_the_ledger_is_never_held_whole(self):
        import tracemalloc
        peaks, sizes = [], []
        for blocks in (60, 240):
            rng, path = random.Random(2), self.t / f"{blocks}.jsonl"
            with path.open("w") as f:
                for b in range(blocks):
                    f.write(json.dumps(block(b, rng), separators=(",", ":")) + "\n")
            shape = atlas.Shape(atlas.plan(manifest(blocks)))
            tracemalloc.start()
            atlas.scan(path, shape, {})
            peaks.append(tracemalloc.get_traced_memory()[1])
            tracemalloc.stop()
            sizes.append(path.stat().st_size)
        self.assertLess((peaks[1] - peaks[0]) / (180 * SEEDS * SLOTS), 80)  # bytes a run; a run takes over 150 in these short lines and 208 in the actual ledger


# --- missing, changed and damaged blocks

class Blocks(Case):
    def test_a_missing_block_is_named(self):
        for gone in (0, 31, BLOCKS - 1):
            c = campaign()
            c.order.remove(gone)
            self.refused(c.write(self.t / "c"), f"1 of {BLOCKS} blocks have no usable record: {gone}")

    def test_missing_blocks_are_refused_even_if_every_count_was_adjusted(self):
        c = campaign()
        c.rows, c.order, c.picks = c.rows[:-3], [i for i in c.order if i < BLOCKS - 3], [p for p in c.picks if p[0] < BLOCKS - 3]
        c.m["committed_blocks"] = BLOCKS - 3
        c.recount()
        self.refused(c.write(self.t / "c"), "3 of 60 blocks have no usable record: 57 to 59")

    def test_an_unfinished_campaign_is_refused(self):
        c = campaign()
        c.m["state"] = "incomplete"
        self.refused(c.write(self.t / "c"), "the campaign is complete")

    def test_a_line_cut_short(self):
        folder = campaign().write(self.t / "c")
        whole = (folder / "blocks.jsonl").read_bytes()
        for raw in (whole[:-1], whole[:-300], whole[:len(whole) // 2]):
            (folder / "blocks.jsonl").write_bytes(raw)
            self.refused(folder, "the line is cut off", "no usable record")

    def test_an_empty_ledger(self):
        folder = campaign().write(self.t / "c")
        (folder / "blocks.jsonl").write_bytes(b"")
        self.refused(folder, "60 of 60 blocks have no usable record: 0 to 59")

    def test_a_block_twice(self):
        c = campaign()
        c.order.append(7)
        self.refused(c.write(self.t / "c"), "ledger line 61, block 7: this block is in the ledger twice")

    def test_a_block_put_in_place_of_another(self):
        c = campaign()
        c.rows[8] = c.rows[7]
        self.refused(c.write(self.t / "c"), "twice", "have no usable record: 8")

    def test_any_change_to_a_block_breaks_its_checksum(self):
        for field in [k for k in campaign().rows[5] if k != "block"]:
            c = campaign()
            x = c.rows[5][field]
            c.rows[5][field] = "0" + x[1:] if isinstance(x, str) and x[0] == "1" else "1" + x[1:] if isinstance(x, str) else x[1:] if isinstance(x, list) else 1.25
            self.refused(c.write(self.t / "c"), "block 5: its checksum does not match", "no usable record: 5")

    def test_one_byte_anywhere_is_noticed(self):
        folder, rng = campaign().write(self.t / "c"), random.Random(1)
        whole = (folder / "blocks.jsonl").read_bytes()
        for _ in range(40):
            i = rng.randrange(len(whole))
            (folder / "blocks.jsonl").write_bytes(whole[:i] + bytes([whole[i] ^ rng.choice([1, 2, 4, 16])]) + whole[i + 1:])
            self.refused(folder)

    def change(self, words, **fields):
        """A block changed and given a fresh checksum, as someone hiding a result would."""
        c = campaign()
        c.rows[5].update(fields)
        c.rows[5] = seal(c.rows[5])
        self.refused(c.write(self.t / "c"), *words)

    def test_a_new_checksum_does_not_hide_a_contradiction(self):
        r = campaign().rows[5]
        i = r["unsafe"].index("1")
        flip = lambda x, at, to: x[:at] + (to if isinstance(x, str) else [to]) + x[at + 1:]
        safe = r["unsafe"].index("0")
        self.change([f"run {i}: unsafe and unsafe_at_s disagree"], unsafe=flip(r["unsafe"], i, "0"))
        self.change([f"run {i}: it is unsafe but its worst error is inside the limit"], worst_during_m=flip(r["worst_during_m"], i, 9.0))
        self.change([f"run {safe}: it is misled but not unsafe"], misled=flip(r["misled"], safe, "1"))
        up = next(j for j, x in enumerate(r["vertical_at_s"]) if x is not None)
        self.change([f"run {up}: its vertical crossing is inside the limit"], max_vertical_m=flip(r["max_vertical_m"], up, 3.0))
        self.change(["run 0: detection is scored only when"], detection=flip(r["detection"], 0, "2"))
        self.change(["its audit pick is not one of its own failures"], audit=None)
        self.change(["its audit pick is not one of its own failures"], audit={"run": safe, "replay_sha256": r["replay_sha256"][safe]})
        self.change(["the plan gives this block to loose_ekf"], filter="monitored_ekf")
        self.change(["is not one this campaign can draw"], scenarios=[*r["scenarios"][:4], "wind:size=3+" + r["scenarios"][0]])
        self.change(["not one clean control and faults on the same flight"], scenarios=[*r["scenarios"][:4], r["scenarios"][4].replace("start=65", "start=66")])
        self.change(["not one clean control and faults on the same flight"], scenarios=r["scenarios"][1:] + r["scenarios"][:1])
        self.change(["it does not have 5 scenarios"], scenarios=r["scenarios"][:4])
        self.change(["unsafe is not 125 characters"], unsafe=r["unsafe"][:-1])
        self.change(["nees is not 125 numbers"], nees=[True] * 125)
        self.change(["a worst error is missing"], worst_after_m=[None] * 125)
        self.change(["replay_sha256 is not 125 SHA-256 values"], replay_sha256=["0"] * 125)
        self.change(["is not a block of this campaign"], block=BLOCKS)
        self.change(["is not a block of this campaign"], block=True)

    def test_a_consistent_change_is_caught_by_the_other_files(self):
        c = campaign()
        r, s, x = c.rows[5], c.s, c.x
        i = next(j for j in range(125) if r["unsafe"][j] == "1" and r["misled"][j] == "0" and j != r["audit"]["run"])
        r["unsafe"] = r["unsafe"][:i] + "0" + r["unsafe"][i + 1:]
        r["unsafe_at_s"][i], r["worst_during_m"][i], r["error_out_s"][i] = None, 9.0, None
        c.rows[5] = seal(r)
        self.refused(c.write(self.t / "c"), "summary.json: unsafe", "summary.json: blocks_sha256", "replayed.json: fingerprint")
        c.recount()
        c.x = x
        self.refused(c.write(self.t / "c"), "replayed.json: fingerprint")
        c.recount()  # every file rewritten to agree: nothing inside the folder can show this, and the README says so
        self.assertEqual(self.run_atlas(c.write(self.t / "c"))[0], 0)

    def test_unreadable_lines(self):
        folder = campaign().write(self.t / "c")
        lines = (folder / "blocks.jsonl").read_bytes().splitlines(True)
        for bad, why in ((b"\n", "is not readable JSON"), (b"[]\n", "is not a JSON object"), (b"\xff\xfe\n", "is not readable JSON"), (b"[" * 100000 + b"\n", "is not readable JSON"),
                         (lines[3].replace(b'"cpu_s":2.5', b'"cpu_s":NaN'), "NaN is not a number"), (lines[3].replace(b'"cpu_s":2.5', b'"cpu_s":2.5,"cpu_s":2.5'), "the same key appears twice")):
            (folder / "blocks.jsonl").write_bytes(b"".join([*lines[:3], bad, *lines[4:]]))
            self.refused(folder, "ledger line 4", why, "1 of 60 blocks have no usable record")

    def test_an_endless_line_is_not_read_into_memory(self):
        folder = campaign().write(self.t / "c")
        with (folder / "blocks.jsonl").open("ab") as f:
            f.write(b" " * (atlas.LINE + 5))
        self.refused(folder, "line 61 is longer than 4 MB")

    def test_a_ledger_that_changes_while_it_is_read(self):
        folder, real = campaign().write(self.t / "c"), atlas.fingerprint

        def meddle(path, facts):
            raw = path.read_bytes()
            path.write_bytes(raw.replace(b'"wall_s":2.6', b'"wall_s":2.7', 1))
            return real(path, facts)
        atlas.fingerprint = meddle
        self.addCleanup(setattr, atlas, "fingerprint", real)
        self.refused(folder, "blocks.jsonl changed while it was being read")

        def touch(path, facts):
            os.utime(path.with_name("summary.json"), (1, 1))
            return real(path, facts)
        atlas.fingerprint = touch
        self.refused(campaign().write(folder), "a file changed while it was being read")


# --- the other three files

class Others(Case):
    def test_each_file_is_needed(self):
        for name in atlas.FILES:
            folder = campaign().write(self.t / "c")
            (folder / name).unlink()
            self.refused(folder, f"{name} is missing")
            for junk in (b"", b"{", b"[]", b"null"):
                (folder / name).write_bytes(junk)
                self.refused(folder)

    def test_every_number_the_summary_shares_with_the_ledger_is_compared(self):
        ignored = {"ci95", "simulated_flight_hours"}

        def places(x, path=()):
            for k, v in x.items():
                if k in ignored or path[:1] == ("sessions",):
                    continue
                if isinstance(v, dict):
                    yield from places(v, (*path, k))
                else:
                    yield (*path, k)
        n, folder, c = 0, campaign().write(self.t / "c"), campaign()
        rows, shape = c.x["runs"], atlas.Shape(atlas.plan(c.m))
        wanted = {}
        for x in rows:
            wanted.setdefault(x["block"], []).append(x)
        facts = atlas.scan(folder / "blocks.jsonl", shape, wanted)
        prints = atlas.fingerprint(folder / "blocks.jsonl", facts)
        self.assertTrue(all(x["ok"] for x in atlas.reconcile(c.m, facts, c.s, c.x, prints)[0]))
        for path in list(places(c.s)):
            for change in ("drop", "alter"):
                s = json.loads(json.dumps(c.s))
                at = s
                for k in path[:-1]:
                    at = at[k]
                v = at.pop(path[-1])
                if change == "alter":
                    at[path[-1]] = v + "x" if isinstance(v, str) else (not v) if isinstance(v, bool) else v + 1 if v is not None and not isinstance(v, list) else 0
                elif v is None:
                    continue  # a rate of nothing is null, and leaving it out says the same
                self.assertFalse(all(x["ok"] for x in atlas.reconcile(c.m, facts, s, c.x, prints)[0]), (path, change))
                n += 1
        self.assertGreater(n, 1000)

    def test_a_summary_of_another_campaign_or_with_missing_parts(self):
        c = campaign()
        c.s["filters"]["loose_ekf"]["kinds"].pop("drift")
        self.refused(c.write(self.t / "c"), "summary.json: loose_ekf: conditions")
        for junk in (None, [], {"loose_ekf": None}, {"loose_ekf": {"kinds": 3}}):
            c = campaign()
            c.s["filters"] = junk
            self.refused(c.write(self.t / "c"), "summary.json: estimators")

    def test_a_manifest_this_program_does_not_know(self):
        for k, v in (("format", 3), ("kind", "autopilot"), ("seeds_per_block", 0), ("seeds_per_block", 31), ("target_blocks", "60"), ("target_blocks", 10 ** 9), ("filters", []), ("mix", None), ("limit_m", -1), ("sessions", [1]), ("code_sha256", None)):
            c = campaign()
            c.m[k] = v
            self.refused(c.write(self.t / "c"), k)

    def test_every_replay_check_is_compared_with_the_ledger(self):
        for k, v in (("filter", "x"), ("scenario", "flight:gust=1"), ("seed", "made-up/0/99"), ("replay_sha256", "0" * 64), ("hash_matches", False), ("unsafe", None), ("misled", None), ("worst_m", [1.0, 1.0]), ("agrees", False), ("mismatches", ["unsafe"])):
            c = campaign()
            r = c.x["runs"][3]
            r[k] = [not x for x in r[k]] if v is None else v
            c.x = recount(c.x)
            self.refused(c.write(self.t / "c"), "checks match the ledger")
        c = campaign()
        c.x["runs"][3]["worst_m"][1] += 0.6
        self.refused(c.write(self.t / "c"), "further apart than the tolerance")
        for k in ("failures_replayed", "safe_runs_replayed", "hashes_checked", "agreed"):
            c = campaign()
            c.x[k] += 1
            self.refused(c.write(self.t / "c"), f"replayed.json: {k}")
        c = campaign()
        c.x["runs"].append(c.x["runs"][0])
        self.refused(c.write(self.t / "c"), "is listed twice")
        for junk in (None, {}, {"block": 1}, {**c.x["runs"][0], "run": 125}, {**c.x["runs"][0], "block": True}, {**c.x["runs"][0], "worst_m": [1]}, {**c.x["runs"][0], "mismatches": None}):
            c = campaign()
            c.x["runs"][0] = junk
            self.refused(c.write(self.t / "c"), "entry 1 is malformed")

    def test_a_replay_that_disagreed_or_crashed_is_shown_not_hidden(self):
        c = campaign()
        r, q = c.x["runs"][3:5]
        r.update(agrees=False, mismatches=["worst_after_m"], worst_m=[r["worst_m"][0], 700.0])
        c.x["runs"][4] = {**{k: q[k] for k in ("filter", "block", "run", "seed")}, "unsafe": [q["unsafe"][0], None], "agrees": False, "hash_matches": None, "error": "EstimatorFailed: it stopped"}
        c.x = recount(c.x)
        facts, page = atlas.build(c.write(self.t / "c"))
        self.assertEqual([x["result"] for x in facts["replays"]].count("agrees"), len(c.picks) - 2)
        told = {x["b"]: (x["state"], x["why"]) for x in page["replays"]}
        self.assertEqual((told[r["block"]], told[q["block"]]), (("disagrees", "worst_after_m"), ("did not finish", "EstimatorFailed: it stopped")))

    def test_the_commands_name_the_exact_run(self):
        c = campaign()
        facts, page = atlas.build(c.write(self.t / "c"))
        self.assertEqual([(x["block"], x["slot"] * SEEDS + x["index"]) for x in facts["replays"]], sorted(map(tuple, c.picks)))
        for x, p in zip(facts["replays"], page["replays"]):
            self.assertEqual(x["command"], p["c"])
            self.assertEqual(x["seed"], f"made-up/{x['block']}/{x['index']}")
            self.assertEqual(x["command"], f'python -m deadreckon.bench.cli campaign replay --out "$CAMPAIGN" --block {x["block"]} --slot {x["slot"]} --index {x["index"]} --save replay-{x["block"]}-{x["slot"]}-{x["index"]}')

    def test_usage(self):
        folder = campaign().write(self.t / "c")
        self.assertEqual(self.run_atlas(self.t / "absent")[0], 2)
        for out in (folder, folder / "atlas"):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
                atlas.main([str(folder), "--out", str(out)])
            self.assertEqual(e.exception.code, 2)
        self.assertEqual(sorted(f.name for f in folder.iterdir()), sorted(atlas.FILES))

    def test_text_from_the_files_cannot_become_markup(self):
        c = campaign()
        c.m["name"] = "</script><img src=x onerror=alert(1)>"
        c.recount()
        self.assertEqual(self.run_atlas(c.write(self.t / "c"))[0], 0)
        self.assertNotIn("<img", (self.t / "out" / "atlas.html").read_text(encoding="utf-8"))
        c.rows[3]["filter"] = "<img src=x>"
        c.rows[3] = seal(c.rows[3])
        self.refused(c.write(self.t / "c"))
        self.assertNotIn("<img", (self.t / "out" / "atlas.html").read_text(encoding="utf-8"))


# --- uncertainty

class Uncertainty(unittest.TestCase):
    def test_the_edges(self):
        self.assertIsNone(atlas.interval([1] * 4, [25] * 4))
        self.assertIsNone(atlas.interval([0] * 9, [25] * 4 + [0] * 5))
        low, high = atlas.interval([0] * 100, [25] * 100)
        self.assertEqual(low, 0)
        self.assertTrue(0.03 < high < 0.045)  # a hundred trials, not 2,500
        self.assertEqual([round(1 - x, 12) for x in atlas.interval([25] * 100, [25] * 100)][::-1], [round(x, 12) for x in (low, high)])
        for df, t in ((4, 2.7764), (9, 2.2622), (30, 2.0423), (10 ** 6, 1.96)):
            self.assertAlmostEqual(atlas.t95(df), t, delta=0.008)

    def test_blocks_that_move_together_give_a_wider_interval(self):
        wide = lambda x: x[1] - x[0]
        together, mixed = atlas.interval([0, 25] * 50, [25] * 100), atlas.interval([12, 13] * 50, [25] * 100)
        self.assertGreater(wide(together), 4 * wide(mixed))

    def test_it_covers_the_truth_about_95_times_in_100(self):
        rng = random.Random(8)
        for blocks, mean, tight in ((12, 0.4, 2.0), (60, 0.1, 1.0), (400, 0.02, 0.5)):
            hits, tries = 0, 500
            for _ in range(tries):
                ks = [(lambda p: sum(rng.random() < p for _ in range(25)))(rng.betavariate(mean * tight, (1 - mean) * tight)) for _ in range(blocks)]
                low, high = atlas.interval(ks, [25] * blocks)
                hits += low <= mean <= high
            self.assertTrue(0.91 <= hits / tries <= 0.985, (blocks, mean, hits / tries))


# --- the page's own counting

@unittest.skipUnless(os.path.exists(JSC), "this computer has no command-line JavaScript engine")
class Page(Case):
    def script(self, folder, code):
        _, page = atlas.build(folder)
        js = self.t / "x.js"
        js.write_text("const L='ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';const atob=s=>{const o=[];let b=0,n=0;for(const c of s){if(c==='=')break;b=b<<6|L.indexOf(c);n+=6;if(n>=8){n-=8;o.push(String.fromCharCode(b>>n&255));b&=(1<<n)-1}}return o.join('')};"
                      + atlas.CORE + f"const d={json.dumps(page)},A=atlas(d);" + code)
        return json.loads(subprocess.run([JSC, str(js)], capture_output=True, text=True, check=True).stdout), page

    def test_every_filter_against_the_slow_way(self):
        c = campaign()
        got, page = self.script(c.write(self.t / "c"), """
const out=[];for(let f=0;f<3;f++)for(const o of['h','v','both','either','misled'])for(const c of['any','both','h','v','fail'])for(const i of['any','ok','poor']){
 const q={f,o,c,i},x=A.select(q);for(const r of A.rows)out.push([f,o,c,i,r,x[r].k,x[r].n,x[r].blocks,x[r].ci,A.spread(x[r]),o==='h'?A.pairs(q,r):0,d.replays.filter(y=>A.matches(A.run(y.b,y.r),{...q,k:r})).map(y=>[y.b,y.r])])}
print(JSON.stringify(out))""")
        self.assertEqual(len(got), 3 * 5 * 5 * 3 * (len(MIX) + 4))
        every, names = list(runs(c.rows)), list(dict.fromkeys(FILTERS))
        hit = {"h": lambda x: x["h"], "v": lambda x: x["v"], "both": lambda x: x["h"] and x["v"], "either": lambda x: x["h"] or x["v"], "misled": lambda x: x["m"]}
        clean = {"any": lambda x: True, "both": lambda x: not (x["ch"] or x["cv"]), "h": lambda x: not x["ch"], "v": lambda x: not x["cv"], "fail": lambda x: x["ch"] or x["cv"]}
        for n, x in enumerate(every):
            x["run"] = n % 125
        empty = 0
        for f, o, cl, imu, row, k, n, blocks, ci, spread, pairs, replayed in got:
            use = [x for x in every if x["f"] == names[f] and clean[cl](x) and (imu == "any" or (imu == "poor") == x["poor"]) and (x["s"] > 0 if row == "all" else x["kind"] == row)]
            per = {}
            for x in use:
                t = per.setdefault(x["block"], [0, 0])
                t[0] += hit[o](x)
                t[1] += 1
            self.assertEqual((k, n, blocks), (sum(t[0] for t in per.values()), len(use), len(per)))
            want = atlas.interval(*zip(*per.values())) if per else None
            self.assertEqual(ci is None, want is None)
            for a, b in zip(ci or [], want or []):
                self.assertAlmostEqual(a, b, places=12)
            self.assertEqual(sum(spread), blocks)
            self.assertEqual((spread[0], spread[6]), (sum(t[0] == 0 for t in per.values()), sum(t[0] == t[1] for t in per.values())))
            self.assertEqual({tuple(x) for x in replayed}, {(x["block"], x["run"]) for x in use} & set(map(tuple, c.picks)))
            if o == "h" and row not in ("control", "poor"):
                table = [[0] * 4 for _ in range(4)]
                for x in use:
                    table[x["ch"] + 2 * x["cv"]][x["h"] + 2 * x["v"]] += 1
                self.assertEqual(pairs, table)
            empty += not n
        self.assertGreater(empty, 0)  # selections with no run at all were among them

    def test_a_copy_button_goes_back_to_what_it_would_copy_now(self):
        """The list can change while the button still says Copied, and the button can be pressed twice."""
        js = self.t / "copy.js"
        js.write_text("let due=[],listed=1,got=[];const setTimeout=f=>due.push(f)-1,clearTimeout=i=>{if(i!==undefined)due[i]=()=>{}},navigator={clipboard:{writeText:async t=>{got.push(t)}}};"
                      + re.search(r"async function copy\(.*?\n.*?\n", atlas.UI).group() + "const b={textContent:'Copy 1'},name=()=>`Copy ${listed}`;"
                      "(async()=>{await copy('x',b,name);const said=b.textContent;await copy('y',b,name);listed=400;for(const f of due)f();print(JSON.stringify([said,b.textContent,got]))})()")
        self.assertEqual(json.loads(subprocess.run([JSC, str(js)], capture_output=True, text=True).stdout), ["Copied", "Copy 400", ["x", "y"]])

    def test_the_page_script_is_well_formed(self):
        js = self.t / "ui.js"
        js.write_text("new Function(" + json.dumps(atlas.UI) + ");print('ok')")
        self.assertEqual(subprocess.run([JSC, str(js)], capture_output=True, text=True).stdout, "ok\n")


# --- the actual campaign

@unittest.skipUnless(ACTUAL, "set DEADRECKON_CAMPAIGN to the actual campaign")
class Actual(unittest.TestCase):
    def test_the_million_runs(self):
        facts, page = atlas.build(ACTUAL)
        self.assertEqual((facts["runs"], facts["blocks"], len(facts["replays"])), (1000000, 8000, 400))
        self.assertTrue(all(x["result"] == "agrees" for x in facts["replays"]))
        total = lambda o: sum(r["count"] for r in facts["results"] if r["outcome"] == o and r["condition"] in ("all", "control", POOR))
        self.assertEqual([total(o) for o in ("h", "misled", "both")], [597950, 253876, 450650])
        self.assertEqual(total("v") - total("both"), 9017)  # the campaign's own separate count of vertical-only failures
        self.assertLess(facts["largest_gap_to_summary_interval"], 0.02)


if __name__ == "__main__":
    unittest.main()
