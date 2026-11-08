"""python3 test_accept.py        Needs Python 3.9 or later on macOS or Linux, and nothing else.

Most tests replace deadreckon with a stand-in that saves made-up evidence in the same layout, so that a crash, a hang
or a wrong value can be produced at will. They start real processes, stop them with real signals and check what is
left on disk. The last class runs the pinned code itself on a one-block copy of the actual campaign with one value
altered. It needs ACCEPT_CAMPAIGN (the campaign's folder), ACCEPT_ATLAS and ACCEPT_PYTHON (one that has NumPy).
"""
import contextlib
import functools
import hashlib
import io
import json
import math
import os
import random
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import accept  # noqa: E402
import evidence  # noqa: E402
import page  # noqa: E402

TMP = HERE / "tests-tmp"
SEEDS, SECONDS, BLOCKS = 25, 120, 4
FILTERS = ("monitored_ekf", "loose_ekf", "dead_reckoning")
PICKS = [(0, 0, 3), (0, 1, 3), (1, 2, 0), (2, 4, 24), (3, 0, 7), (3, 3, 11)]
VERSIONS = {"python": "3.9.6", "build": "made-up", "numpy": "2.0.2", "blas": "made-up", "deadreckon": "0.1.0", "sim_version": "0.1.0", "code_sha256": accept.CODE,
            "system": "Made-up 1", "machine": "arm64", "network_refused": True, "outside_writes_refused": True}


# --- a made-up flight and a second, slower way to score it

def scenario(block, slot):
    return ["", "jump:size=300+", "gyro_bias:size=20+", "loss:every=0,lost=5+drift:speed=3+", "altitude:speed=2+"][slot] + f"flight:gust=1.1,start={40 + block},length=30"


def flight(block, run, seconds=SECONDS):
    """Answers and truth at 5 Hz. Some stray sideways, some in height, some raise the alarm."""
    rng, slot, way = random.Random(f"{block}/{run}"), run // SEEDS, random.Random(f"{block}/{run % SEEDS}")
    start, big, tall, sure, warn = 40 + block, rng.choice([5, 80, 700]) if slot else 3, rng.choice([1, 30]) if slot else 1, rng.random() < 0.5, rng.choice([None, None, 3, 12, 38, 50, 65])
    answers, truth = [], []
    for k in range(seconds * 5):
        t = (k + 1) / 5
        swell = max(0.0, min(1.0, (t - start) / 10, (start + 45 - t) / 10))
        true = [way.uniform(-1, 1) + 50 * t, 20 * t, -400 + math.sin(t)]
        v = 4.0 if sure else 4 + (big * swell) ** 2
        n, e, d = v * 1.1, v, 9 + (tall * swell) ** 2
        flags = 1 * (t > 90) + 2 * (warn is not None and warn <= t < warn + 8)
        answers.append((true[0] + big * swell + rng.uniform(-1, 1), true[1] + rng.uniform(-1, 1), true[2] + tall * swell + rng.uniform(-0.5, 0.5), n, 0.3, 0.1, e, 0.2, d, flags))
        truth.append(tuple(true))
    return answers, truth


def slow(answers, truth, text, limit=50.0, vertical=20):
    """The rules read out one by one, for comparison with evidence.judge."""
    n, (start, length) = len(answers), (int(x) for x in re.search(r"start=(\d+),length=(\d+)$", text).groups())
    stop = min(start + length, n // 5 - 30)
    miss = [((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5 for a, b in zip(answers, truth)]
    high = [abs(a[2] - b[2]) for a, b in zip(answers, truth)]
    rad = []
    for a in answers:  # largest eigenvalue from the characteristic polynomial
        tr, det = a[3] + a[6], a[3] * a[6] - a[4] ** 2
        rad.append((5.991464547 * (tr + (tr * tr - 4 * det) ** 0.5) / 2) ** 0.5)
    def second(test):
        return next(((k + 1) / 5 for k in range(n - 5) if all(test(j) for j in range(k, k + 6))), None)
    def nees(k):  # by elimination
        p = answers[k]
        m = [[p[3], p[4], p[5]], [p[4], p[6], p[7]], [p[5], p[7], p[8]]]
        e = [answers[k][i] - truth[k][i] for i in range(3)]
        rows = [r + [x] for r, x in zip(m, e)]
        for i in range(3):
            for j in range(3):
                if j != i:
                    f = rows[j][i] / rows[i][i]
                    rows[j] = [x - f * y for x, y in zip(rows[j], rows[i])]
        return min(1e9, sum(e[i] * rows[i][3] / rows[i][i] for i in range(3)))
    up = {s: answers[5 * s - 1][9] in (2, 3) for s in range(1, n // 5 + 1)}
    rises = [s for s in up if up[s] and not up.get(s - 1, False) and start < s <= stop]
    lies = any(f in text for f in ("jump", "drift", "altitude", "replay"))
    unsafe, misled = second(lambda j: miss[j] > limit), second(lambda j: miss[j] > limit and rad[j] < limit)
    part = lambda lo, hi: max([m for k, m in enumerate(miss) if lo < (k + 1) / 5 <= hi] or [0.0])
    return {"unsafe": unsafe is not None, "misled": misled is not None, "false_alarm": any(up[s] for s in up if not lies or s <= start),
            "detection": "none" if not lies else "detected" if rises else "alarmed_before_onset" if up[start] else "missed", "unsafe_at_s": unsafe,
            "worst_before_m": part(-1, start), "worst_during_m": part(start, stop), "worst_after_m": part(stop, 1e9), "end_m": miss[-1], "nees": sum(nees(k) for k in range(4, n, 5)) / (n // 5) / 3,
            "latency_s": float(rises[0] - start) if lies and rises else None, "at_start_m": miss[5 * start - 1], "at_release_m": miss[5 * stop - 1],
            "bound_out_s": next(((k + 1) / 5 for k in range(n) if rad[k] > 500), None), "error_out_s": next(((k + 1) / 5 for k in range(n) if miss[k] > 500), None),
            "radius_start_m": rad[5 * start - 1], "radius_release_m": rad[5 * stop - 1], "radius_end_m": rad[-1], "max_vertical_m": max(high), "vertical_at_s": second(lambda j: high[j] > vertical)}


def measured(block, run):
    return f"measurements of {block}/{run}".encode()


def sha(x):
    return hashlib.sha256(x).hexdigest()


# --- a made-up campaign, and the stand-in that replays it

def six(x):
    return None if x is None else float(f"{x:.6g}")


def ledger_row(block):
    row = {"block": block, "filter": FILTERS[block % 3], "scenarios": [scenario(block, s) for s in range(5)], "audit": None, "cpu_s": 1.0, "wall_s": 1.0,
           "replay_sha256": [sha(measured(block, r)) for r in range(125)]}
    all_ = []
    for r in range(125):
        if r in {i for b, s, i in PICKS if b == block} | {s * SEEDS + i for b, s, i in PICKS if b == block}:
            a, t = flight(block, r)
            v = slow(a, t, row["scenarios"][r // SEEDS])
        else:
            v = {**{k: False for k in evidence.FLAGS}, "detection": "none", **{k: 1.0 for k in evidence.NUMBERS}}
        gnss = block % 3 != 2
        all_.append({**v, "mean_nis": 5.5 if gnss else None, "nis_epochs": 120.0 if gnss else 0.0})
    row.update({k: "".join("01"[v[k]] for v in all_) for k in evidence.FLAGS}, detection="".join(str(evidence.OUTCOMES.index(v["detection"])) for v in all_))
    row.update({k: [six(v[k]) for v in all_] for k in evidence.NUMBERS})
    return row


def sealed(row):
    row = {k: v for k, v in row.items() if k != "row_sha256"}
    return {**row, "row_sha256": accept.digest(row)}


@functools.lru_cache(None)
def ledger():
    return json.dumps([ledger_row(b) for b in range(BLOCKS)])


def replay_entry(name, row, r):
    worst = lambda: max(row[k][r] for k in ("worst_before_m", "worst_during_m", "worst_after_m"))
    return {"filter": row["filter"], "scenario": row["scenarios"][r // SEEDS], "seed": f"{name}/{row['block']}/{r % SEEDS}", "replay_sha256": row["replay_sha256"][r], "block": row["block"], "run": r,
            "unsafe": [row["unsafe"][r] == "1"] * 2, "misled": [row["misled"][r] == "1"] * 2, "worst_m": [round(worst(), 3)] * 2, "agrees": True, "mismatches": [], "hash_matches": True}


def publish(folder, rows, picks, manifest=None, change=None):
    """Writes a campaign and its atlas. `change` may alter the parsed atlas, replayed.json or rows before they are written."""
    c, a = folder / "campaign", folder / "atlas"
    c.mkdir(parents=True), a.mkdir()
    m = manifest or {"name": "made-up", "kind": "navigation-only", "limit_m": 50.0, "vertical_limit_m": 20, "seeds_per_block": SEEDS, "code_sha256": accept.CODE}
    by = {r["block"]: r for r in rows}
    replayed = {"tolerance_m": 0.5, "tolerance_relative": 0.001, "tolerance_time_s": 0.2, "tolerance_nees_floor": 1e-6, "code_sha256": m["code_sha256"], "runs": [replay_entry(m["name"], by[b], s * SEEDS + i) for b, s, i in picks]}
    atlas = {"ok": True, "code_sha256": m["code_sha256"], "replays": [
        {"block": b, "slot": s, "index": i, "estimator": by[b]["filter"], "seed": f"{m['name']}/{b}/{i}", "scenario": by[b]["scenarios"][s], "result": "agrees",
         "command": f'python -m deadreckon.bench.cli campaign replay --out "$CAMPAIGN" --block {b} --slot {s} --index {i} --save replay-{b}-{s}-{i}'} for b, s, i in picks]}
    if change:
        change(atlas, replayed, rows, m)
    (c / "campaign.json").write_text(json.dumps(m))
    (c / "blocks.jsonl").write_text("".join(json.dumps(r if r.get("row_sha256") == "wrong" else sealed(r)) + "\n" for r in rows))
    (c / "summary.json").write_text("{}")
    (c / "replayed.json").write_text(json.dumps(replayed))
    atlas["inputs"] = {**{n: accept.file_sha(c / n) for n in accept.INPUTS}, **atlas.pop("inputs", {})}
    (a / "atlas.json").write_text(json.dumps(atlas))
    return c, a


def saved(block, slot, index, alter=None, row=None):
    """{name: bytes}: the evidence the real command would save for one run."""
    text, files, flights = lambda rows, head: (",".join(head) + "\n" + "\n".join(",".join(repr(float(x)) for x in r) for r in rows) + "\n").encode(), {}, {}
    for label, r in {"control": index, **({"fault": slot * SEEDS + index} if slot else {})}.items():
        answers, truth = flight(block, r)
        if alter and label == ("fault" if slot else "control"):
            answers = alter(answers)
        now, case = slow(answers, truth, scenario(block, r // SEEDS)), scenario(block, r // SEEDS)
        raw = measured(block, r)
        row = row or ledger_row(block)
        t = [(k + 1) / 5 for k in range(len(truth))]
        files[f"inputs/{label}.bin"] = raw
        files[f"estimates/{label}.csv"] = text([(x, *a) for x, a in zip(t, answers)], ("t_s", "pn_m", "pe_m", "pd_m", "P_nn_m2", "P_ne_m2", "P_nd_m2", "P_ee_m2", "P_ed_m2", "P_dd_m2", "flags"))
        files["truth/flight.csv"] = text([(x, *p) for x, p in zip(t, truth)], ("t_s", "pn_m", "pe_m", "pd_m"))
        flights[label] = {"run": r, "scenario": case, "recorded": evidence.recorded(row, r), "replayed": {"replay_sha256": sha(raw), **now}, "phase_edges_s": [0.0, 40.0 + block, 70.0 + block, float(SECONDS)]}
    receipt = {"record": {"block": block, "slot": slot, "index": index, "filter": FILTERS[block % 3], "scenario": scenario(block, slot), "seed": f"made-up/{block}/{index}"},
               "replayed_with": {"code_sha256": accept.CODE, "numpy": "2.0.2", "python": "3.9.6"}, "tolerance": {"metres": 0.5, "relative": 0.001, "times_s": 0.2, "nees_floor": 1e-6}, "flights": flights,
               "files": {k: {"sha256": sha(v), "bytes": len(v)} for k, v in files.items()}}
    return {**files, "receipt.json": json.dumps(receipt).encode()}


def put(folder, files):
    for name, x in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(x)


def stand_in(argv, wish):
    """What the stand-in Python does. `wish` maps a case to how it should misbehave."""
    if argv[0].endswith("inside.py") and argv[1] == "probe":
        print(json.dumps({"origins": [os.environ["PYTHONPATH"]] * 2, **VERSIONS, **wish.get("versions", {})}))
        return 0
    explain = argv[0].endswith("inside.py")
    if explain:
        campaign, block, slot, index, save = argv[2], *map(int, argv[3:6]), argv[6]
    else:
        assert argv[:4] == ["-m", "deadreckon.bench.cli", "campaign", "replay"] and argv[4::2] == ["--out", "--block", "--slot", "--index", "--save"], argv
        campaign, block, slot, index, save = argv[5], *map(int, argv[7:12:2]), argv[13]
    assert Path(campaign, "blocks.jsonl").exists()
    how = wish.get(f"{block}-{slot}-{index}", {})
    if how.get("child"):  # the real command also starts a process of its own, for the filter
        subprocess.Popen([sys.executable, "-B", "-c", f"import time;time.sleep({how['sleep']})  # {sys.argv[0]}"])
    time.sleep(how.get("sleep", wish.get("sleep", 0)))
    if how.get("crash"):
        print(f"Traceback: something broke in {campaign} for /Users/someone/secret", file=sys.stderr)
        return 1
    alter = (lambda a: [(x[0] + how["shift"], *x[1:]) for x in a]) if "shift" in how else None
    if alter and not explain:
        print(f"error: block {block}, run {slot * SEEDS + index} (fault) does not repeat what the campaign recorded: worst_before_m", file=sys.stderr)
        return 1
    with open(Path(campaign, "blocks.jsonl")) as f:
        row = next(x for x in map(json.loads, f) if x["block"] == block)
    files = saved(block, slot, index, alter, row)
    if how.get("drop"):
        x = json.loads(files["receipt.json"])
        for f in x["flights"].values():
            f["replayed"].pop(how["drop"])
        files["receipt.json"] = json.dumps(x).encode()
    if how.get("claim"):  # it reports the ledger's values, but its own samples or measurements show others
        lie = saved(block, slot, index, (lambda a: [(x[0] + 60, *x[1:]) for x in a]) if how["claim"] == "samples" else None)
        x, label = json.loads(files["receipt.json"]), "fault" if slot else "control"
        lie[f"inputs/{label}.bin"] += b"!" if how["claim"] == "measurements" else b""
        x["files"] = {k: {"sha256": sha(v), "bytes": len(v)} for k, v in lie.items() if k != "receipt.json"}
        files = {**lie, "receipt.json": json.dumps(x).encode()}
    if how.get("fill"):
        with open(Path(save).with_name("fill"), "wb") as f:
            for _ in range(how["fill"]):
                f.write(b"x" * 1000000)
        time.sleep(20)
    put(Path(save), files)
    print("Agrees with the campaign.")
    return 0


class Case(unittest.TestCase):
    """One made-up campaign, one stand-in Python and one output folder."""

    def setUp(self):
        TMP.mkdir(exist_ok=True)
        self.t = Path(tempfile.mkdtemp(dir=TMP))
        self.addCleanup(shutil.rmtree, self.t, True)
        self.out, self.wish = self.t / "out", {}
        self.out.mkdir()
        (self.out / ".deadreckon-acceptance").write_text("v1")
        self.python = self.t / "python"
        self.python.write_text(f"#!/bin/sh\nexec {sys.executable} -B {self.t / 'stand_in.py'} \"$@\"\n")
        self.python.chmod(0o755)
        (self.t / "stand_in.py").write_text(f"import json,sys\nsys.path.insert(0,{str(HERE)!r})\nsys.modules.setdefault('page',type(sys)('page'))\nimport test_accept as t\nsys.exit(t.stand_in(sys.argv[1:],json.load(open({str(self.t / 'wish.json')!r}))))\n")
        self.keep(accept, "TREE"), self.keep(accept, "CASES"), self.keep(accept, "TIMEOUT_S"), self.keep(accept, "CASE_MB"), self.keep(accept, "TOTAL_MB"), self.keep(accept, "FREE_GB")
        (self.out / "source" / "deadreckon").mkdir(parents=True)
        (self.out / "source" / "deadreckon" / "__init__.py").write_text("made-up")
        accept.TREE, accept.CASES = accept.git_tree(self.out / "source" / "deadreckon"), len(PICKS)

    def keep(self, where, name):
        self.addCleanup(setattr, where, name, getattr(where, name))

    def publish(self, change=None):
        shutil.rmtree(self.t / "campaign", True), shutil.rmtree(self.t / "atlas", True)
        self.c, self.a = publish(self.t, json.loads(ledger()), PICKS, change=change)

    def args(self, step="run", *more):
        (self.t / "wish.json").write_text(json.dumps(self.wish))
        return [step, "--campaign", str(self.c), "--atlas", str(self.a), "--python", str(self.python), "--out", str(self.out), *more]

    def go(self, step="run", *more):
        said = io.StringIO()
        before = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            try:
                code = accept.main(self.args(step, *more))
            except SystemExit as e:
                code = e.code
            finally:
                for s, h in before.items():
                    signal.signal(s, h)
        return code, said.getvalue()

    def spawn(self, *more):
        """The suite as a process of its own, so that it can be sent a signal."""
        code = f"import sys;sys.path.insert(0,{str(HERE)!r});import accept;accept.TREE={accept.TREE!r};accept.CASES={len(PICKS)};sys.exit(accept.main(sys.argv[1:]))"
        return subprocess.Popen([sys.executable, "-B", "-c", code, *self.args("run", *more)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def results(self):
        return json.loads((self.out / "results.json").read_text())

    def states(self):
        return {x["id"]: x["state"] for x in self.results()["results"]}

    def journal(self, event):
        return [x for x in map(json.loads, (self.out / "journal.jsonl").read_text().splitlines()) if x["event"] == event]

    def running(self):
        return [p for p in subprocess.run(["ps", "-Ao", "pid,command"], capture_output=True, text=True).stdout.splitlines() if str(self.t / "stand_in.py") in p]

    def wait(self, test, seconds=30):
        end = time.time() + seconds
        while not test():
            self.assertLess(time.time(), end, "nothing happened")
            time.sleep(0.02)


ALL = {f"{b}-{s}-{i}": "agrees" for b, s, i in PICKS}

# Made up for these tests: one flight whose height error creeps past the 20 m limit, a sample every 0.2 s from 198.6 s.
# Only the value at 199.0 s is a measured one: 20.000076... m from the replay of case 2484-3-14, and 19.999861... m from
# the campaign's own filter for the same sample. No receipt, ledger or replay file is made from this.
SYNTHETIC_NEAR_THRESHOLD = {"from_s": 198.6, "limit_m": 20, "replay_m": 20.000076167684085, "campaign_filter_m": 19.99986187846912,
                            "before_m": [19.90, 19.95], "after_m": [20.05, 20.10, 20.15, 20.20, 20.25, 20.30, 20.35]}


def synthetic_near_threshold(height):
    """(answers, truth) with `height` as the error at 199.0 s and nothing else wrong."""
    x = SYNTHETIC_NEAR_THRESHOLD
    first, n = round(x["from_s"] * 5) - 1, 1250
    high = [1.0] * first + x["before_m"] + [height] + x["after_m"]
    high += [21.0] * (n - len(high))
    return [(0.0, 0.0, h, 4.0, 0.0, 0.0, 4.0, 0.0, 9.0, 0) for h in high], [(0.0, 0.0, 0.0)] * n


# --- scoring

class Scoring(unittest.TestCase):
    def test_against_a_second_way_of_scoring(self):
        seen = {k: set() for k in evidence.FIELDS}
        for block in range(3):
            for run in range(125):
                answers, truth = flight(block, run)
                text = scenario(block, run // SEEDS)
                a, edges = evidence.judge(answers, truth, text, 50.0, 20)
                b = slow(answers, truth, text)
                self.assertEqual(set(a), set(b))
                self.assertEqual(edges, [0.0, 40.0 + block, 70.0 + block, 120.0])
                for k in b:
                    if type(b[k]) is float:
                        self.assertAlmostEqual(a[k], b[k], delta=1e-9 * max(1, abs(b[k])), msg=k)
                    else:
                        self.assertEqual(a[k], b[k], k)
                    seen[k].add(a[k] if type(a[k]) in (bool, str) else a[k] is None)
        for k in ("unsafe", "misled", "false_alarm", "unsafe_at_s", "vertical_at_s", "error_out_s", "bound_out_s", "latency_s"):
            self.assertEqual(len(seen[k]), 2, k)  # both kinds occurred
        self.assertEqual(seen["detection"], set(evidence.OUTCOMES))

    def test_a_second_is_six_samples(self):
        self.assertIsNone(evidence.lasting([True] * 5 + [False] + [True] * 5))
        self.assertEqual(evidence.lasting([False, True] + [False] + [True] * 6), 3)

    def test_a_sample_on_an_edge_belongs_to_what_came_before(self):
        text, start, stop = scenario(0, 1), 40, 70
        for second, where in ((start, "worst_before_m"), (stop, "worst_during_m")):
            truth = [(0.0, 0.0, 0.0)] * 600
            answers = [(30.0 if k == 5 * second - 1 else 1.0, 0.0, 0.0, 4.0, 0.0, 0.0, 4.0, 0.0, 9.0, 0) for k in range(600)]
            got, _ = evidence.judge(answers, truth, text, 50.0, 20)
            self.assertEqual({k: got[k] for k in ("worst_before_m", "worst_during_m", "worst_after_m")}, {**dict.fromkeys(("worst_before_m", "worst_during_m", "worst_after_m"), 1.0), where: 30.0})

    def test_synthetic_near_threshold_is_judged_in_full_precision(self):
        x, text = SYNTHETIC_NEAR_THRESHOLD, scenario(0, 1)
        when = lambda h: evidence.judge(*synthetic_near_threshold(h), text, 50.0, x["limit_m"])[0]["vertical_at_s"]
        ours, theirs = x["replay_m"], x["campaign_filter_m"]
        self.assertEqual((f"{ours:.6f}", f"{ours:.3f}", f"{theirs:.3f}"), ("20.000076", "20.000", "20.000"))  # the same on a screen
        self.assertEqual((when(ours), when(theirs)), (199.0, 199.2))                                          # but not the same verdict
        self.assertEqual((when(round(ours, 3)), when(20.0)), (199.2, 199.2))  # judging what is displayed would lose the crossing
        tol = {"times_s": 0.2, "metres": 0.5, "relative": 0.001, "nees_floor": 1e-6}
        self.assertTrue(accept.close("vertical_at_s", 199.2, 199.0, tol))
        self.assertFalse(accept.close("vertical_at_s", 199.2, 198.8, tol))  # two samples are too many

    def test_the_window_comes_from_the_scenario(self):
        self.assertEqual(evidence.window("jump:size=1+flight:gust=1,start=104,length=70", 450), [0.0, 104.0, 174.0, 450.0])
        self.assertEqual(evidence.window("flight:start=180,length=300", 450), [0.0, 180.0, 420.0, 450.0])  # half a minute is left to recover
        with self.assertRaises(evidence.Unusable):
            evidence.window("flight:gust=1", 450)

    def test_tolerances(self):
        tol = {"metres": 0.5, "relative": 0.001, "times_s": 0.2, "nees_floor": 1e-6}
        for field, a, b, same in (("end_m", 10.0, 10.5, True), ("end_m", 10.0, 10.51, False), ("end_m", 10000.0, 10010.0, True), ("end_m", 10000.0, 10010.1, False), ("unsafe_at_s", 100.0, 100.2, True), ("unsafe_at_s", 100.0, 100.4, False),
                                  ("nees", 1.0, 1.0009, True), ("nees", 1.0, 1.0011, False), ("latency_s", 4.0, 4.0, True), ("latency_s", 4.0, 4.2, False), ("end_m", None, None, True), ("end_m", None, 1.0, False), ("end_m", 1.0, None, False),
                                  ("unsafe", True, True, True), ("unsafe", True, False, False), ("unsafe", True, 1, False), ("detection", "missed", "none", False), ("replay_sha256", "a", None, False)):
            self.assertIs(accept.close(field, a, b, tol), same, (field, a, b))


class Reading(Case):
    def setUp(self):
        super().setUp()
        self.publish()
        self.case = accept.Published(self.c, self.a, len(PICKS)).cases[1]
        self.files = saved(0, 1, 3)

    def read(self, files):
        folder = Path(tempfile.mkdtemp(dir=self.t))
        put(folder, files)
        return evidence.read(folder, self.case, 50.0, 20)

    def relist(self, name, data):
        files = {**self.files, name: data}
        x = json.loads(files["receipt.json"])
        x["files"][name] = {"sha256": sha(data), "bytes": len(data)}
        return {**files, "receipt.json": json.dumps(x).encode()}

    def test_good_evidence(self):
        got = self.read(self.files)
        self.assertEqual(set(got["flights"]), {"control", "fault"})
        self.assertNotIn("mean_nis", got["flights"]["fault"]["command"])
        self.assertNotIn("mean_nis", got["flights"]["fault"]["recomputed"])

    def test_bad_evidence_is_never_scored(self):
        def said(change):
            x = json.loads(self.files["receipt.json"])
            change(x)
            return {**self.files, "receipt.json": json.dumps(x).encode()}
        table = self.files["estimates/fault.csv"]
        for files, why in (({k: v for k, v in self.files.items() if k != "inputs/fault.bin"}, "does not hold the files"), ({**self.files, "extra": b""}, "does not hold the files"), ({**self.files, "inputs/fault.bin": b"x"}, "does not match its own receipt"),
                           ({**self.files, "receipt.json": b"{"}, "malformed"), ({**self.files, "receipt.json": b"[]"}, "malformed"), ({k: v for k, v in self.files.items() if k != "receipt.json"}, "malformed"),
                           (said(lambda x: x["record"].update(block=1)), "another block"), (said(lambda x: x["record"].update(seed="made-up/0/4")), "another seed"), (said(lambda x: x["record"].update(filter="other")), "another estimator"),
                           (said(lambda x: x["flights"].pop("control")), "expected flights"), (said(lambda x: x["flights"]["fault"].update(run=29)), "another run"), (said(lambda x: x["flights"]["fault"].pop("replayed")), "malformed"),
                           (self.relist("estimates/fault.csv", b"\n".join(table.split(b"\n")[:-6]) + b"\n"), "true positions"), (self.relist("estimates/fault.csv", table.replace(b"flags", b"other", 1)), "lacks a column"),
                           (self.relist("estimates/fault.csv", re.sub(rb"\n0.4,[^,]*", b"\n0.4,nan", table)), "not a number"), (self.relist("estimates/fault.csv", re.sub(rb"\n0.4,", b"\n0.5,", table)), "not at 5 Hz"), (self.relist("estimates/fault.csv", b""), "lacks a column")):
            with self.assertRaises(evidence.Unusable) as e:
                self.read(files)
            self.assertIn(why, str(e.exception))

    def test_paths_are_removed_from_messages(self):
        self.assertEqual(evidence.scrub("in /a/b/c and /Users/someone/x y", {"/a/b": "HERE"}), "in HERE/c and [path] y")


# --- the published commands

class Commands(Case):
    def refused(self, why, change=None, after=None):
        self.publish(change)
        if after:
            after()
        code, said = self.go()
        self.assertEqual((code, why in said), (2, True), said)
        self.assertFalse((self.out / "journal.jsonl").exists() or (self.out / "receipts").exists())  # nothing was run

    def test_a_command_that_is_not_the_ledgers_run_is_never_started(self):
        def text(new):
            return lambda a, *_: a["replays"][1].update(command=new(a["replays"][1]["command"]))
        for new in (lambda c: c.replace("--block 0", "--block 1"), lambda c: c.replace("--slot 1", "--slot 2"), lambda c: c.replace("replay-0-1-3", "replay-0-1-4"), lambda c: c + "; touch pwned", lambda c: c + " --index 4", lambda c: c.replace("$CAMPAIGN", "$(touch pwned)"),
                    lambda c: c.replace("python", "/bin/sh"), lambda c: "\n" + c, lambda c: c.replace("--block 0", "--block 00"), lambda c: ""):
            self.refused("its command", text(new))
        self.assertFalse(list(self.t.rglob("pwned")))

    def test_every_field_is_checked_against_the_ledger(self):
        for field, value, why in (("seed", "made-up/0/4", "seed is not"), ("scenario", scenario(0, 2), "scenario is not"), ("estimator", "loose_ekf", "estimator is not"), ("index", 25, "not usable"), ("index", True, "not usable"), ("slot", 9, "slot is not"), ("block", 99, "block is not")):
            self.refused(why, lambda a, *_: a["replays"][1].update({field: value}))
        for field, value in (("replay_sha256", "0" * 64), ("seed", "x"), ("filter", "x"), ("scenario", "x")):
            self.refused("own replay entry is not", lambda a, r, *_: r["runs"][1].update({field: value}))

    def test_the_whole_list_is_needed(self):
        self.refused("does not list 6 different", lambda a, *_: a["replays"].pop())
        self.refused("does not list 6 different", lambda a, *_: a["replays"].__setitem__(0, a["replays"][1]))
        self.refused("list different runs", lambda a, r, *_: r["runs"].pop())

    def test_other_files_than_the_atlas_was_made_from(self):
        self.refused("blocks.jsonl is not the file", after=lambda: (self.c / "blocks.jsonl").write_text((self.c / "blocks.jsonl").read_text().replace("1.0", "2.0", 1)))
        self.refused("summary.json is not the file", lambda a, *_: a.update(inputs={"summary.json": "0" * 64}))
        self.refused("cannot read", after=lambda: (self.c / "replayed.json").unlink())
        self.refused("not flown with the pinned code", lambda a, r, rows, m: m.update(code_sha256="0" * 64))
        self.refused("does not match its checksum", lambda a, r, rows, m: rows[0].update(row_sha256="wrong"))
        self.refused("tolerances are not usable", lambda a, r, *_: r.update(tolerance_m=0))
        self.refused("malformed", lambda a, *_: a.pop("replays"))

    def test_the_atlas_may_describe_its_inputs_with_more_than_a_hash(self):
        self.publish()
        x = json.loads((self.a / "atlas.json").read_text())
        x["inputs"] = {k: {"sha256": v, "bytes": 1} for k, v in x["inputs"].items()}
        (self.a / "atlas.json").write_text(json.dumps(x))
        self.assertEqual(len(accept.Published(self.c, self.a, len(PICKS)).cases), len(PICKS))

    def test_nothing_passes_through_a_shell(self):
        odd = self.t / "a b;$(touch pwned)&'x"
        odd.mkdir()
        c, a = publish(odd, json.loads(ledger()), PICKS)
        self.c, self.a = c, a
        code, said = self.go()
        self.assertEqual(code, 0, said)
        self.assertFalse(list(self.t.rglob("pwned")))
        for name in ("accept.py", "evidence.py", "inside.py", "page.py"):
            self.assertIsNone(re.search(r"shell\s*=|os\.system|os\.popen|\beval\(|\bexec\(", (HERE / name).read_text()), name)


# --- running, stopping and going on

class Running(Case):
    def setUp(self):
        super().setUp()
        self.publish()

    def test_all_agree_and_a_second_run_does_nothing(self):
        read_only = {p: (p.read_bytes(), p.stat().st_mtime_ns) for f in (self.c, self.a) for p in f.iterdir()}
        code, said = self.go()
        self.assertEqual((code, self.states()), (0, ALL), said)
        self.assertEqual(read_only, {p: (p.read_bytes(), p.stat().st_mtime_ns) for f in (self.c, self.a) for p in f.iterdir()})
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), [".deadreckon-acceptance", ".lock", "journal.jsonl", "receipts", "report.html", "results.json", "source"])
        self.assertNotIn(str(self.t), "".join(p.read_text() for p in [*self.out.glob("*.*"), *self.out.glob("receipts/*")]))
        kept = {p: p.read_bytes() for p in self.out.glob("receipts/*")}
        code, said = self.go()
        self.assertEqual(code, 0)
        self.assertIn("6 receipts kept, 0 cases to run", said)
        self.assertEqual((kept, len(self.journal("started"))), ({p: p.read_bytes() for p in self.out.glob("receipts/*")}, 6))

    def test_a_run_with_nothing_to_do_writes_nothing(self):
        self.go()
        have = lambda: {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.out.rglob("*") if p.is_file() and p.name != ".lock"}
        before = have()
        for step in ("run", "status", "report"):
            self.assertEqual(self.go(step)[0], 0)
            self.assertEqual({p.name for p, v in have().items() if before.get(p) != v} - ({"report.html", "results.json"} if step == "report" else set()), set())
        self.assertEqual({p: v[0] for p, v in have().items()}, {p: v[0] for p, v in before.items()})
        (self.out / "report.html").unlink()  # a report that is missing is written again
        self.assertEqual(self.go()[0], 0)
        self.assertEqual({p: v[0] for p, v in have().items()}, {p: v[0] for p, v in before.items()})

    def test_unseen_fields_are_never_counted_as_checked(self):
        self.go()
        x = self.results()
        flights = x["flights"]["checked"]
        self.assertEqual(flights, 6 + sum(1 for _, s, _ in PICKS if s))
        for k, v in x["fields"].items():
            self.assertEqual(sum(v[s] for s in ("agrees", "differs", "absent", "missing", "unseen")), flights, k)
            self.assertEqual(v["unseen"] > 0, k in evidence.UNSEEN, k)
        self.assertEqual({k: x["fields"]["mean_nis"][k] for k in ("agrees", "absent", "unseen")}, {"agrees": 0, "absent": 2, "unseen": 8})  # block 2 has no GPS and so no innovations

    def test_a_limit_is_reported_as_unfinished(self):
        code, _ = self.go("run", "--limit", "2", "--workers", "1")
        self.assertEqual((code, list(self.states().values()).count("not run")), (3, 4))
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(len(self.journal("started")), 6)

    def test_interrupted_and_resumed(self):
        for sig in (signal.SIGINT, signal.SIGTERM):
            shutil.rmtree(self.out / "receipts", True)
            (self.out / "journal.jsonl").unlink() if (self.out / "journal.jsonl").exists() else None
            self.wish = {"3-0-7": {"sleep": 60, "child": True}, "3-3-11": {"sleep": 60, "child": True}}
            p = self.spawn()
            self.addCleanup(p.kill)
            self.wait(lambda: (self.out / "journal.jsonl").exists() and len(self.journal("finished")) == 4 and sum("import time" in x for x in self.running()) == 2)
            began = time.time()
            p.send_signal(sig)
            said = p.communicate(timeout=20)[0]
            self.assertLess(time.time() - began, 10)
            self.assertEqual(p.returncode, 3, said)
            self.assertIn("Interrupted", said)
            self.assertEqual(self.running(), [])  # the cases it was flying are gone too
            self.assertFalse((self.out / "work").exists())
            self.assertEqual({k: v for k, v in self.states().items() if v != "agrees"}, {"3-0-7": "not run", "3-3-11": "not run"})
            self.assertEqual((len(self.journal("stopped")), len(self.journal("interrupted"))), (2, 1))
            kept = {q: q.read_bytes() for q in self.out.glob("receipts/*")}
            self.wish = {}
            code, said = self.go()
            self.assertEqual((code, self.states()), (0, ALL), said)
            self.assertIn("4 receipts kept, 2 cases to run", said)
            self.assertEqual(kept, {q: q.read_bytes() for q in kept})

    def test_killed_outright_and_resumed(self):
        self.wish = {"3-0-7": {"sleep": 3}, "3-3-11": {"sleep": 3}}
        p = self.spawn()
        self.wait(lambda: (self.out / "journal.jsonl").exists() and len(self.journal("finished")) == 4 and len(self.running()) >= 2)
        p.kill()
        p.communicate()
        self.assertTrue(list((self.out / "work").iterdir()))
        (self.out / "receipts" / ".new-torn").write_text("half a rec")
        self.wish = {}
        code, said = self.go()  # the orphans may still be writing in the old work folder
        self.assertEqual((code, self.states()), (0, ALL), said)
        self.assertIn("Removed unfinished work", said)
        self.wait(lambda: not self.running())
        self.go("report")
        self.assertEqual(self.states(), ALL)
        self.assertFalse((self.out / "work").exists() or list(self.out.glob("receipts/.new-*")))

    def test_a_crash_between_the_receipt_and_the_journal(self):
        self.go()
        lines = (self.out / "journal.jsonl").read_text().splitlines(True)
        last = next(i for i in reversed(range(len(lines))) if '"finished"' in lines[i])
        lost = json.loads(lines[last])["case"]
        (self.out / "journal.jsonl").write_text("".join(lines[:last]) + lines[last][:40])  # torn while it was being written
        self.assertEqual(self.go("status")[0], 3)
        code, said = self.go()
        self.assertEqual((code, self.states()), (0, ALL), said)
        self.assertIn("5 receipts kept, 1 cases to run", said)
        self.assertEqual([x["case"] for x in self.journal_of_good_lines("superseded")], [lost])
        self.assertEqual(len(self.journal_of_good_lines("session")), 2)  # the line written after the torn one is whole
        self.assertEqual(self.results()["journal"]["damaged_lines"], 1)

    def journal_of_good_lines(self, event):
        return [x for x in accept.Journal(self.out / "journal.jsonl").lines if x["event"] == event]

    def test_two_runs_cannot_share_a_folder(self):
        self.wish = {"sleep": 60}
        p = self.spawn()
        self.addCleanup(p.kill)
        self.wait(lambda: self.running())
        code, said = self.go()
        self.assertEqual((code, "another run is using this folder" in said), (2, True))
        p.terminate()
        p.communicate(timeout=20)
        self.assertEqual(self.running(), [])

    def test_never_more_than_two_at_once(self):
        self.wish = {"sleep": 1.0}
        p, most = self.spawn(), 0
        while p.poll() is None:
            most = max(most, sum(" -m deadreckon" in x and "sandbox-exec" not in x and "/bin/sh" not in x for x in self.running()))
            time.sleep(0.05)
        p.communicate()
        self.assertEqual((p.returncode, most), (0, 2))
        self.assertEqual(self.go("run", "--workers", "3")[0], 2)


class Outcomes(Case):
    def setUp(self):
        super().setUp()
        self.publish()

    def row(self, case):
        return next(x for x in self.results()["results"] if x["id"] == case)

    def test_a_disagreement_is_shown_with_its_values_and_kept(self):
        self.wish = {"0-1-3": {"shift": 9.0}}
        code, said = self.go()
        self.assertEqual((code, self.states()), (1, {**ALL, "0-1-3": "disagrees"}), said)
        x = json.loads((self.out / "receipts" / "0000-1-03.json").read_text())
        self.assertTrue(x["explained"])
        f = x["flights"]["fault"]
        self.assertGreater(f["command"]["at_start_m"], f["recorded"]["at_start_m"] + 5)
        self.assertTrue(any(p.startswith("fault: worst_before_m was ") for p in x["problems"]))
        self.assertFalse(any(p.startswith("control") for p in x["problems"]))
        self.assertGreater(self.results()["fields"]["worst_before_m"]["share_of_allowed"], 1)
        self.wish = {}  # going on does not fly it again until it happens to pass
        code, said = self.go()
        self.assertEqual((code, "0 cases to run" in said), (1, True))
        code, said = self.go("run", "--again", "0-1-3")
        self.assertEqual(code, 0)
        self.assertEqual(self.row("0-1-3")["attempts"], ["disagrees", "agrees"])  # the first result is still on record
        self.assertEqual(json.loads((self.out / "superseded" / "0000-1-03.1.json").read_text())["outcome"], "disagrees")
        self.assertIn("disagreed before", (self.out / "report.html").read_text())
        self.assertEqual(self.go("run", "--again", "9-9-9")[0], 2)

    def test_a_value_that_barely_passes_is_named(self):
        self.go()
        self.assertEqual(self.results()["close_calls"], [])
        self.assertIn("No value used as much as a tenth", (self.out / "report.html").read_text())
        self.publish(lambda a, r, rows, m: rows[2]["end_m"].__setitem__(4 * SEEDS + 24, rows[2]["end_m"][4 * SEEDS + 24] + 0.3))
        code, said = self.go()
        self.assertEqual((code, self.states()), (0, ALL), said)
        near = self.results()["close_calls"]
        self.assertEqual([(x["case"], x["flight"], x["field"], x["result"]) for x in near], [("2-4-24", "fault", "end_m", "agrees")])
        self.assertAlmostEqual(near[0]["share_of_allowed"], 0.6, places=3)
        self.assertIn("a tenth or more of the tolerance", (self.out / "report.html").read_text())

    def test_a_crossing_one_sample_away_agrees_and_two_do_not(self):
        b, s, i = 1, 2, 0  # crosses the sideways limit; every time is held to the same tolerance
        for samples, state in ((1, "agrees"), (2, "disagrees")):
            self.publish(lambda a, r, rows, m: rows[b]["unsafe_at_s"].__setitem__(s * SEEDS + i, round(rows[b]["unsafe_at_s"][s * SEEDS + i] + 0.2 * samples, 1)))
            self.go()
            near = [x for x in self.results()["close_calls"] if x["field"] == "unsafe_at_s" and x["case"] == f"{b}-{s}-{i}"]
            self.assertEqual((self.states()[f"{b}-{s}-{i}"], [x["result"] for x in near], round(near[0]["share_of_allowed"], 6)), (state, ["agrees" if samples == 1 else "differs"], samples))

    def test_a_missing_field_is_not_a_pass(self):
        self.wish = {"1-2-0": {"drop": "end_m"}}
        code, _ = self.go()
        self.assertEqual((code, self.states()["1-2-0"]), (1, "disagrees"))
        self.assertIn("fault: end_m is missing from the replay", self.row("1-2-0")["why"])
        self.assertEqual(self.results()["fields"]["end_m"]["missing"], 2)

    def test_a_command_is_not_believed_over_its_own_evidence(self):
        self.wish = {"0-1-3": {"claim": "samples"}, "3-0-7": {"claim": "measurements"}}
        code, said = self.go()
        self.assertEqual((code, self.states()), (1, {**ALL, "0-1-3": "disagrees", "3-0-7": "disagrees"}), said)
        self.assertTrue(any(w.startswith("fault: unsafe was False, the command gives False and its evidence gives True") or w.startswith("fault: end_m was ") for w in self.row("0-1-3")["why"]))
        self.assertEqual([w.partition(" was ")[0] for w in self.row("3-0-7")["why"]], ["control: replay_sha256"])

    def test_a_crash_or_a_hang_is_not_a_disagreement_and_is_tried_again(self):
        accept.TIMEOUT_S, accept.CASE_MB = 6, 20
        self.wish = {"0-0-3": {"crash": True}, "1-2-0": {"sleep": 60}, "2-4-24": {"fill": 30}}
        code, said = self.go()
        self.assertEqual((code, self.states()), (1, {**ALL, **{k: "did not finish" for k in self.wish}}), said)
        self.assertIn("exit code 1: Traceback: something broke in $CAMPAIGN for [path]", self.row("0-0-3")["why"][0])
        self.assertEqual((self.row("1-2-0")["why"], self.row("2-4-24")["why"]), (["took longer than 6 s"], ["wrote more than 20 MB"]))
        self.assertEqual(self.running(), [])
        accept.TIMEOUT_S, accept.CASE_MB, self.wish = 300, 40, {}
        code, said = self.go()
        self.assertEqual((code, self.states()), (0, ALL), said)
        self.assertIn("3 receipts kept, 3 cases to run", said)
        self.assertEqual(self.row("1-2-0")["attempts"], ["did not finish", "agrees"])

    def test_the_folder_and_the_disk_have_a_limit(self):
        accept.TOTAL_MB = 60
        code, said = self.go()
        self.assertEqual((code, "past 60 MB" in said, set(self.states().values())), (3, True, {"not run"}))
        accept.TOTAL_MB, accept.FREE_GB = 200, 10 ** 9
        code, said = self.go()
        self.assertEqual((code, "of disk is free" in said), (3, True))
        self.assertEqual(len(self.journal("halted")), 2)

    def test_a_change_found_only_at_the_very_end_is_not_a_clean_run(self):
        self.keep(accept, "check_source")
        real = accept.check_source

        def check(source):
            if (self.out / "journal.jsonl").exists() and len(self.journal("finished")) == 6:
                raise accept.Refused("the code changed at the end")
            real(source)
        accept.check_source = check
        code, said = self.go()
        self.assertEqual((code, "the code changed at the end" in said, self.states()), (3, True, ALL), said)
        self.assertEqual(len(self.journal("halted")), 1)

    def test_a_campaign_that_changes_during_the_run_stops_it(self):
        self.wish = {"sleep": 0.5}
        p = self.spawn("--workers", "1")
        self.addCleanup(p.kill)
        self.wait(lambda: (self.out / "journal.jsonl").exists() and self.journal("finished"))
        os.utime(self.c / "blocks.jsonl", (1, 1))
        said = p.communicate(timeout=30)[0]
        self.assertEqual((p.returncode, "blocks.jsonl changed while the suite was running" in said), (3, True), said)


# --- stale and changed receipts

class Receipts(Case):
    def setUp(self):
        super().setUp()
        self.publish()
        self.assertEqual(self.go()[0], 0)
        self.path = self.out / "receipts" / "0000-1-03.json"

    def edit(self, change, seal=True, listed=True):
        x = json.loads(self.path.read_text())
        change(x)
        x = accept.seal(x) if seal else x
        self.path.write_text(accept.compact(x) + "\n")
        if listed:
            j = self.out / "journal.jsonl"
            lines = [json.loads(q) for q in j.read_text().splitlines()]
            for q in lines:
                if q["event"] == "finished" and q["case"] == "0-1-3":
                    q["receipt_sha256"], q["outcome"] = x["sha256"], x["outcome"]
            j.write_text("".join(accept.compact(q) + "\n" for q in lines))

    def caught(self, state, why):
        """It does not count, the reason is given, and going on flies that case again and keeps the old receipt."""
        code, said = self.go("status")
        self.assertEqual((code, f"0-1-3: {state}: " in said and why in said), (3, True), said)
        review = Path(tempfile.mkdtemp(dir=self.t))
        original = (self.out / "results.json").read_bytes()
        self.assertEqual(self.go("report", "--to", str(review))[0], 3)
        self.assertEqual(json.loads((review / "results.json").read_text())["counts"]["agrees"], 5)
        self.assertEqual((self.out / "results.json").read_bytes(), original)
        old = self.path.read_bytes() if self.path.exists() else None
        code, said = self.go()
        self.assertEqual((code, self.states()), (0, ALL), said)
        self.assertIn("5 receipts kept, 1 cases to run", said)
        if old is not None:
            self.assertIn(old, [p.read_bytes() for p in (self.out / "superseded").iterdir()])

    def test_a_receipt_that_is_gone(self):
        self.path.unlink()
        self.caught("not run", "there is no receipt")

    def test_a_changed_receipt(self):
        shift = lambda x: x["flights"]["fault"]["command"].update(end_m=x["flights"]["fault"]["command"]["end_m"] + 0.01)
        self.edit(shift, seal=False, listed=False)
        self.caught("changed", "own checksum")
        self.edit(shift, listed=False)
        self.caught("changed", "journal does not list")
        self.edit(lambda x: x["flights"]["fault"]["command"].update(end_m=999.0))  # checksum and journal both redone
        self.caught("changed", "does not follow from its own values")
        self.edit(lambda x: x["flights"]["fault"]["recorded"].update(end_m=999.0))
        self.caught("changed", "does not follow from its own values")
        self.edit(lambda x: x["case"].update(seed="made-up/0/4"))
        self.caught("changed", "about something else")
        self.edit(lambda x: x["arguments"].__setitem__(8, "1"))
        self.caught("changed", "about something else")
        self.edit(lambda x: x["flights"].pop("control"))
        self.caught("changed", "does not follow from its own values")

    def test_an_unreadable_receipt(self):
        whole = self.path.read_bytes()
        for raw in (b"", whole[:-200], b"[]", b"null", b"\xff", b"{}", whole[:-2] + b',"sha256":"x"}'):
            self.path.write_bytes(raw)
            self.caught("changed", "receipt")
            whole = self.path.read_bytes()

    def test_a_receipt_put_in_place_of_another(self):
        shutil.copy(self.out / "receipts" / "0000-0-03.json", self.path)
        self.caught("changed", "journal does not list")

    def test_a_failure_made_to_look_like_a_pass(self):
        self.wish = {"0-1-3": {"shift": 9.0}}
        self.go("run", "--again", "0-1-3")
        self.assertEqual(self.states()["0-1-3"], "disagrees")
        self.edit(lambda x: x.update(outcome="agrees", problems=[]))
        self.wish = {}
        self.caught("changed", "does not follow from its own values")

    def test_a_lost_journal(self):
        (self.out / "journal.jsonl").unlink()
        self.assertEqual(self.go("status")[0], 3)
        code, said = self.go()
        self.assertEqual((code, "0 receipts kept, 6 cases to run" in said), (0, True))

    def test_stale_receipts(self):
        for change, why in (({"numpy": "2.0.3"}, "numpy was 2.0.2, now 2.0.3"), ({"python": "3.12.1"}, "python was"), ({"system": "Made-up 2"}, "system was")):
            self.wish = {"versions": change}
            code, said = self.go("status")
            self.assertEqual((code, "stale: 6" in said, why in said), (3, True, True), said)
            review = Path(tempfile.mkdtemp(dir=self.t))
            self.assertEqual(self.go("report", "--to", str(review))[0], 3)
            counts = json.loads((review / "results.json").read_text())["counts"]
            self.assertEqual((counts["agrees"], counts["stale"]), (0, 6))
            self.assertIn("stale", (review / "report.html").read_text())
        self.wish = {"versions": {"numpy": "2.0.3"}}
        code, said = self.go()
        self.assertEqual((code, "0 receipts kept, 6 cases to run" in said, len(list((self.out / "superseded").iterdir()))), (0, True, 6), said)

    def test_a_different_ledger_makes_them_stale(self):
        def change(a, r, rows, m):
            rows[3]["end_m"][99] = 5.0  # a run nobody published
        self.publish(change)
        code, said = self.go("status")
        self.assertEqual((code, "stale: 6" in said, "blocks.jsonl SHA-256 was" in said), (3, True, True), said)

    def test_the_reader_is_part_of_what_a_receipt_depends_on(self):
        pub, about = accept.Published(self.c, self.a, len(PICKS)), {**VERSIONS}
        self.assertEqual({k for k in accept.binding(pub, about)} - {f"{n} SHA-256" for n in accept.INPUTS}, {"atlas.json SHA-256", "deadreckon tree", "evidence.py SHA-256", "inside.py SHA-256", "python", "numpy", "blas", "system", "machine"})


# --- the pinned code

class Pinned(Case):
    def test_never_sweep_a_foreign_workspace(self):
        (self.out / ".deadreckon-acceptance").unlink()
        for name in ("work/keep", ".source-other/keep", ".new-other"):
            file = self.out / name
            file.parent.mkdir(exist_ok=True)
            file.write_text("keep")
        for step in ("status", "run", "report"):
            self.assertEqual(self.go(step)[0], 2)
            for name in ("work/keep", ".source-other/keep", ".new-other"):
                self.assertEqual((self.out / name).read_text(), "keep")

    def setUp(self):
        super().setUp()
        self.publish()

    def test_changed_code_is_refused(self):
        code = self.out / "source" / "deadreckon"
        for change, undo in ((lambda: (code / "__init__.py").write_text("made up"), lambda: (code / "__init__.py").write_text("made-up")), (lambda: (code / "extra.py").write_text(""), lambda: (code / "extra.py").unlink()),
                             (lambda: (code / "__init__.py").chmod(0o755), lambda: (code / "__init__.py").chmod(0o644)), (lambda: (code.parent / "numpy.py").write_text(""), lambda: (code.parent / "numpy.py").unlink())):
            change()
            self.assertEqual(self.go()[0], 2)
            undo()
            self.assertEqual(self.go()[0], 0)
        os.symlink("/etc/hosts", code / "link")
        self.assertEqual(self.go()[0], 2)

    def test_a_python_that_imports_another_copy_is_refused(self):
        self.wish = {"versions": {"origins": [str(self.out / "source"), "/elsewhere"]}}
        code, said = self.go()
        self.assertEqual((code, "imports another copy" in said), (2, True))
        self.wish = {"versions": {"code_sha256": "0" * 64}}
        self.assertEqual(self.go()[0], 2)

    @unittest.skipUnless(os.path.exists(accept.SANDBOX), "no sandbox on this system")
    def test_a_confinement_that_does_not_hold_is_refused(self):
        for k in ("network_refused", "outside_writes_refused"):
            self.wish = {"versions": {k: False}}
            code, said = self.go()
            self.assertEqual((code, "confinement does not hold" in said), (2, True))

    def test_the_tree_hash_is_gits(self):
        repo = self.t / "repo"
        put(repo / "deadreckon", {"a.py": b"1", "a/b.py": b"2", "a-b/c": b"", "a0": b"\0\xff", "z/y/x.txt": b"3\r\n"})
        (repo / "deadreckon" / "a.py").chmod(0o755)
        git = lambda *x: subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "core.autocrlf=false", *x], capture_output=True, text=True, check=True).stdout.strip()
        git("init", "-q"), git("add", "."), git("commit", "-qm", "x")
        self.assertEqual(accept.git_tree(repo / "deadreckon"), git("rev-parse", "HEAD:deadreckon"))
        self.keep(accept, "REVISION")
        accept.REVISION, accept.TREE = git("rev-parse", "HEAD"), git("rev-parse", "HEAD:deadreckon")
        shutil.rmtree(self.out / "source")
        with self.assertRaises(accept.Refused):
            accept.pinned(self.out)
        before = {p: p.stat().st_mtime_ns for p in repo.rglob("*")}
        accept.pinned(self.out, repo)
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in repo.rglob("*")})
        accept.REVISION = "0" * 40
        shutil.rmtree(self.out / "source")
        with self.assertRaises(accept.Refused):
            accept.pinned(self.out, repo)

    def test_the_output_folder_cannot_be_inside_what_is_only_read(self):
        for inside in (self.c, self.c / "x", self.a):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as e:
                accept.main([*self.args()[:-1], str(inside)])
            self.assertEqual(e.exception.code, 2)


# --- the report

class Report(Case):
    def amended(self):
        return self.t / "amended"

    def near(self, **change):
        r = json.loads((self.out / "receipts" / "0001-2-00.json").read_text())
        f = r["flights"]["fault"]
        x = {"case": "1-2-0", "flight": "fault", "field": "unsafe_at_s", "limit_m": 20.0, "tolerance_s": 0.2, "ledger": f["recorded"]["unsafe_at_s"], "command": f["command"]["unsafe_at_s"],
             "samples": [{"t_s": f["command"]["unsafe_at_s"], "campaign_filter_m": SYNTHETIC_NEAR_THRESHOLD["campaign_filter_m"], "replay_m": SYNTHETIC_NEAR_THRESHOLD["replay_m"]}],
             "evidence_receipt_sha256": r["evidence"]["receipt_sha256"], **change}
        self.amended().mkdir(exist_ok=True)
        (self.amended() / "near-threshold.json").write_text(json.dumps(x))

    def test_an_amended_report_is_separate_and_never_replaces_the_first(self):
        self.publish()
        self.go()
        first = {n: (self.out / n).read_bytes() for n in ("report.html", "results.json", "journal.jsonl")}
        self.keep(page, "render")
        render = page.render
        page.render = lambda x: render(x) + "<!-- a later version of the page -->"
        code, said = self.go("report")
        self.assertEqual((code, "would change" in said), (2, True), said)
        self.near()
        code, said = self.go("report", "--to", str(self.amended()))
        self.assertEqual(code, 0, said)
        self.assertEqual(first, {n: (self.out / n).read_bytes() for n in first})
        x, text = json.loads((self.amended() / "results.json").read_text()), (self.amended() / "report.html").read_text()
        self.assertEqual((x["amends"]["changed"], x["amends"]["report_sha256"]), ([], sha(first["report.html"])))
        for words in ("This is an amended report", "20.000076 m, over", "19.999862 m, not over", "20.000 and 20.000", "Display rounding is something else"):
            self.assertIn(words, text)
        self.assertNotIn("This is an amended report", first["report.html"].decode())

    def test_a_measurement_of_other_evidence_is_not_shown(self):
        self.publish()
        self.go()
        for change in ({"evidence_receipt_sha256": "0" * 64}, {"ledger": 1.0}, {"case": "9-9-9"}, {"field": "nothing"}):
            self.near(**change)
            code, said = self.go("report", "--to", str(self.amended()))
            self.assertEqual((code, "near-threshold.json" in said, (self.amended() / "report.html").exists()), (2, True, False), said)

    def test_it_works_offline_and_escapes_what_it_shows(self):
        self.publish()
        self.wish = {"0-0-3": {"crash": True}}
        self.go("run", "--limit", "3", "--workers", "1")
        text = (self.out / "report.html").read_text()
        self.assertIn("default-src 'none'", text)
        self.assertFalse(re.search(r"https?:|src=|@import|url\(|fetch\(|XMLHttp|WebSocket|sendBeacon", text))
        self.assertIn("2 of 6", text)
        x = accept.collect(self.out, accept.Published(self.c, self.a, len(PICKS)), {**VERSIONS, "confined": True})
        x["results"][0]["why"] = ["</script><img src=x onerror=alert(1)>"]
        self.assertNotIn("<img", page.render(x))

    def test_before_anything_has_run(self):
        self.publish()
        self.assertEqual(self.go("report")[0], 3)
        self.assertIn("0 of 6", (self.out / "report.html").read_text())


# --- the pinned code itself

@unittest.skipUnless(all(os.environ.get(k) for k in ("ACCEPT_CAMPAIGN", "ACCEPT_ATLAS", "ACCEPT_PYTHON")), "set ACCEPT_CAMPAIGN, ACCEPT_ATLAS and ACCEPT_PYTHON")
class Actual(Case):
    BLOCK = 259  # two of the published replays are in it

    def test_a_real_command_refuses_an_altered_record_and_the_values_are_shown(self):
        accept.TREE = "49b04ebf230f8c84845a4fa4aa99ca0589028380"
        shutil.rmtree(self.out / "source")
        accept.pinned(self.out, HERE.parents[1])
        real = Path(os.environ["ACCEPT_CAMPAIGN"])
        with (real / "blocks.jsonl").open() as f:
            row = next(json.loads(x) for x in f if x.startswith(f'{{"block":{self.BLOCK},'))
        m = json.loads((real / "campaign.json").read_text())
        m["committed_blocks"] = 1
        picks = [(self.BLOCK, 3, 0), (self.BLOCK, 4, 20)]
        accept.CASES = 2
        was = row["end_m"][4 * SEEDS + 20]
        row["end_m"][4 * SEEDS + 20] = was + 40.0
        self.c, self.a = publish(self.t, [row], picks, manifest=m)
        self.python = Path(os.environ["ACCEPT_PYTHON"])
        code, said = self.go()
        self.assertEqual((code, self.states()), (1, {f"{self.BLOCK}-3-0": "agrees", f"{self.BLOCK}-4-20": "disagrees"}), said)
        x = json.loads((self.out / "receipts" / f"{self.BLOCK:04d}-4-20.json").read_text())
        self.assertEqual((x["process"]["exit"], x["explained"], len(x["problems"])), (1, True, 1))
        self.assertTrue(x["problems"][0].startswith("fault: end_m was "))
        for how in ("command", "recomputed"):
            self.assertAlmostEqual(x["flights"]["fault"][how]["end_m"], was, delta=0.5 + abs(was) / 1000)
        self.assertEqual((x["confined"], x["bound_to"]["numpy"]), (os.path.exists(accept.SANDBOX), m["numpy"]))


if __name__ == "__main__":
    try:
        unittest.main()
    finally:
        with contextlib.suppress(OSError):
            TMP.rmdir()
