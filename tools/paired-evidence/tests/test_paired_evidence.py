#!/usr/bin/env python3
"""Tests of paired_evidence.py against RULES.md, written without reading the tool.

    DEADRECKON_SITL_ARCHIVE=<sitl-releases.zip> python3 -I -S -B tests/test_paired_evidence.py

Without the real archive the synthetic tests still run.
"""
import contextlib
import copy
import html
import importlib.util
import io
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import unittest
import zipfile
from html.parser import HTMLParser
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent / "paired_evidence.py"
_TEMP = tempfile.TemporaryDirectory(prefix="paired-evidence-")
FIXTURES = Path(_TEMP.name) / "fixtures"
VARIABLE = "DEADRECKON_SITL_ARCHIVE"
PINNED = "81b2bc6a034eaf46268cac769430bc3af374a4bdcabfe0f3e9821e8e19f444f1"


def load(path):
    spec = importlib.util.spec_from_file_location(path.stem, str(path))
    module = sys.modules[path.stem] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mf = load(HERE / "make_fixtures.py")
with contextlib.redirect_stdout(io.StringIO()):
    mf.main(["--out", str(FIXTURES)])
World, OLDER, NEWER, D1, D2, S1, SKY, DRIFT = mf.World, mf.OLDER, mf.NEWER, mf.D1, mf.D2, mf.S1, mf.SKY, mf.DRIFT
INDEX = {f["name"]: f for f in json.loads((FIXTURES / "index.json").read_text())["fixtures"]}
REPORTED = [n for n, f in INDEX.items() if "reject" not in f["expect"]]
REJECTED = [n for n, f in INDEX.items() if "reject" in f["expect"]]


def tool():
    if not TOOL.is_file():
        raise AssertionError("paired_evidence.py is not there yet")
    return sys.modules.get("paired_evidence") or load(TOOL)


def fixture(name):
    return (FIXTURES / (name + ".zip")).read_bytes()


def assess(data):
    return tool().assess(data, any_archive=True)


def zipped(files):
    return mf.pack(mf.encode(files))


def made(change=None, start=World):
    w = start()
    if change:
        change(w)
    return w.files()


def code(files, **kw):
    """The rejection code, or None if the archive was assessed."""
    try:
        tool().assess(files if isinstance(files, bytes) else zipped(files), **(kw or {"any_archive": True}))
    except tool().Rejected as e:
        return e.code


def unzipped(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: json.loads(z.read(n)) for n in z.namelist()}


# --- RULES.md restated: the table of checks, typed by hand ---
V, P, N, T = QUESTIONS = ("verdict", "peak", "notice", "track")
ALL, EVERYTHING = QUESTIONS, QUESTIONS + ("cause",)
SPLIT = "verdict unless both all breached"
# check, group, scope, {status: (blocks, limits)}
TABLE = (
    ("recorder", "provenance", "pair", {"differs": (ALL, ())}),
    ("environment", "provenance", "pair", {"differs": ((), ALL)}),
    ("simulator", "provenance", "pair", {"differs": (EVERYTHING, ()), "missing": (("cause",), ())}),
    ("target", "provenance", "pair", {"differs": (ALL, ())}),
    ("defaults", "provenance", "pair", {"missing": (("cause",), ())}),
    ("dates", "provenance", "pair", {"missing": ((), ())}),
    ("overrides", "settings", "pair", {"differs": (EVERYTHING, ())}),
    ("limits", "settings", "pair", {"differs": ((V,), ())}),
    ("repeats", "settings", "pair", {"differs": ((V,), (P,))}),
    ("speedup", "settings", "pair", {"differs": ((), ALL)}),
    ("matched", "settings", "route", {"missing": (ALL, ())}),
    ("mission", "settings", "route", {"differs": (ALL, ())}),
    ("flown", "settings", "route", {"missing": (ALL, ())}),
    ("fault_start", "timeline", "route", {"differs": (ALL, ()), "missing": ((), ALL)}),
    ("place", "timeline", "route", {"differs": (ALL, ()), "missing": ((), ALL)}),
    ("window", "timeline", "route", {"differs": ((P, SPLIT), (T,)), "missing": ((), (P, SPLIT))}),
    ("clock", "timeline", "route", {"differs": ((T,), ()), "missing": ((), ())}),
    ("tracks", "channels", "route", {"missing": ((T,), ())}),
    ("position", "channels", "route", {"missing": ((P, SPLIT), (T,))}),
    ("notice", "channels", "route", {"missing": ((N,), ())}),
    ("other_flights", "channels", "route", {"missing": ((), (P, N))}),
    ("agreement", "channels", "route", {"differs": ((V,), ())}),
)
ORDER = [row[0] for row in TABLE]


def answer(statuses, question, all_breached=False):
    """[answer, because] from the statuses alone: a block beats a limit, reasons in table order."""
    hits = ([], [])
    for check, _, _, effects in TABLE:
        for into, asked in zip(hits, effects.get(statuses.get(check), ((), ()))):
            if question in asked or (question == V and SPLIT in asked and not all_breached):
                into.append(check)
    return ["blocked", hits[0]] if hits[0] else ["limited", hits[1]] if hits[1] else ["supported", []]


# --- A second reading of the raw JSON, used to check the tool and the hand-typed expectations ---
def ok(yes):
    return "ok" if yes else "differs"


def held(yes):
    return "ok" if yes else "missing"


def start_of(tracks, name):
    """(fault start, place, basis) of one row, measured or borrowed; None if the route has no track."""
    own = name in tracks
    use = [tracks[name]] if own else [t for k, t in tracks.items() if k.rsplit("#", 1)[1] == name.rsplit("#", 1)[1]]
    if not use:
        return None
    at = [[p for t, p in zip(x["t"], x["p"]) if t <= x["on"]][-1] for x in use]
    return statistics.median(x["on"] for x in use), [statistics.median(c) for c in zip(*at)], own


def own_route(old, new, a, b, ta, tb):
    name = mf.key(old)
    s, both = {"matched": "ok"}, name in ta and name in tb
    s["mission"] = ok(old["replay_sha256"] == new["replay_sha256"])
    s["flown"] = held(all(r["status"] == "flown" and r["repeats"] == rec["repeats"] for r, rec in ((old, a), (new, b))))
    x, y = start_of(ta, name), start_of(tb, name)
    extra = {}
    if x and y:
        s["fault_start"] = ok(abs(x[0] - y[0]) <= 1 + 1e-9)
        extra = {"basis": "measured" if x[2] and y[2] else "inferred", "height": abs(x[1][2] - y[1][2]),
                 "across": math.hypot(x[1][0] - y[1][0], x[1][1] - y[1][1])}
        s["place"] = ok(extra["across"] <= 50 + 1e-9 and extra["height"] <= 20 + 1e-9)
    else:
        s["fault_start"] = s["place"] = "missing"
    if both:
        u, v = ta[name], tb[name]
        s["window"] = ok(abs((u["off"] - u["on"]) - (v["off"] - v["on"])) <= 1 + 1e-9)
        n = min(len(u["t"]), len(v["t"]))
        s["clock"] = ok(all(abs(i - j) < 1e-6 for i, j in zip(u["t"][:n], v["t"][:n])))
    else:
        s["window"] = s["clock"] = "missing"
    s["tracks"] = held(both)
    s["position"] = held(all(r.get("position_lost_after_s") is None or r["position_lost_after_s"] > 150 for r in (old, new)))
    s["notice"] = held(all(r.get("noticed_after_s") is not None for r in (old, new)))
    s["other_flights"] = held(a["repeats"] == b["repeats"] == 1)
    s["agreement"] = ok(all(r["repeats_unsafe"] in (0, r["repeats"]) for r in (old, new)))
    return s, extra, all(r["repeats_unsafe"] == r["repeats"] > 0 for r in (old, new))


def own_pairs(files):
    """{pair id: what the tool should find}, from decoded members of an archive that is known to be sound."""
    out = {}
    for path in sorted(files):
        if not path.endswith("/comparison.json"):
            continue
        pair = path.split("/")[0]
        folders = next(p for p in (pair.split("-to-"),) if len(p) == 2)
        (a, ta), (b, tb) = ((files[f + "/recording.json"], files[f + "/replays.json"]) for f in folders)
        alike = lambda *names: ok(all(a[n] == b[n] for n in names))
        target = [r["estimator"].replace("-" + f.rsplit("-", 1)[1], "") for r, f in zip((a, b), folders)]
        checks = {"recorder": alike("deadreckon"), "environment": alike("python", "numpy", "platform"),
                  "simulator": "differs" if a["sim_version"] != b["sim_version"]
                  else held(re.search(r"\d+\.\d+", a["sim_version"])),
                  "target": ok(target[0] == target[1]), "defaults": "missing", "dates": "missing",
                  "overrides": alike("params"), "limits": alike("limit_m", "limit_vertical_m"),
                  "repeats": alike("repeats"), "speedup": alike("speedup")}
        old, new = ({mf.key(r): r for r in rec["flights"]} for rec in (a, b))
        order = sorted(old, key=lambda k: (a["cases"].index(old[k]["case"]), int(old[k]["seed"])))
        routes = {}
        for k in order + [k for k in new if k not in old]:
            s, extra, all_bad = own_route(old[k], new[k], a, b, ta, tb) if k in old and k in new else ({"matched": "missing"}, {}, False)
            routes[k] = {"checks": s, "extra": extra, "questions": {q: answer({**checks, **s}, q, all_bad) for q in QUESTIONS}}
        out[pair] = {"checks": checks, "cause": answer(checks, "cause"), "routes": routes}
    return out


def expected(name):
    """The hand-typed result of a reported fixture, merged over the clean fixture it names."""
    e = copy.deepcopy(INDEX[name]["expect"])
    if e["against"] is None:
        return {"checks": e["pair_checks"], "cause": e["cause"], "routes": e["routes"]}
    out = expected(e["against"])
    out["checks"].update(e["pair_checks"])
    out["cause"] = e["cause"] or out["cause"]
    for k, r in e["routes"].items():
        if k not in out["routes"]:
            out["routes"][k] = r
        else:
            out["routes"][k]["checks"].update(r["checks"])
            out["routes"][k]["questions"].update(r["questions"])
    return out


def seen(pair):
    """The same shape, from the tool's JSON."""
    return {"checks": {c: v["status"] for c, v in pair["checks"].items()},
            "cause": [pair["cause"]["answer"], pair["cause"]["because"]],
            "routes": {r["key"]: {"checks": {c: v["status"] for c, v in r["checks"].items()},
                                  "questions": {q: [v["answer"], v["because"]] for q, v in r["questions"].items()}}
                       for r in pair["routes"]}}


def plain(own):
    return {"checks": own["checks"], "cause": own["cause"],
            "routes": {k: {"checks": r["checks"], "questions": r["questions"]} for k, r in own["routes"].items()}}


def mirror(files):
    """Exchange the two releases throughout: each folder keeps its name, version and label and gets the other's content."""
    out = copy.deepcopy(files)
    pair = next(n for n in files if n.endswith("/comparison.json")).split("/")[0]
    folders = pair.split("-to-")
    for here, there in (folders, folders[::-1]):
        rec = out[here + "/recording.json"] = copy.deepcopy(files[there + "/recording.json"])
        out[here + "/replays.json"] = files[there + "/replays.json"]
        rec["label"] = files[here + "/recording.json"]["label"]
        rec["estimator"] = rec["estimator"].replace(there.rsplit("-", 1)[1], here.rsplit("-", 1)[1])
    out[pair + "/comparison.json"] = mf.compare(*(out[f + "/recording.json"] for f in folders))
    return out


class Case(unittest.TestCase):
    maxDiff = 4000

    def temp(self):
        folder = tempfile.mkdtemp(prefix="tmp-", dir=_TEMP.name)
        self.addCleanup(shutil.rmtree, folder, True)
        return Path(folder)

    def cli(self, *args, cwd=None, archive=None):
        env = {k: v for k, v in os.environ.items() if k != VARIABLE}
        if archive is not None:
            env[VARIABLE] = str(archive)
        got = subprocess.run([sys.executable, "-I", "-S", "-B", str(TOOL), *map(str, args)], cwd=str(cwd or HERE), env=env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        self.assertNotIn(b"Traceback", got.stderr)
        return got

    def check_counts(self, pair):
        """The summary and route_checks must be what the routes say."""
        for q in QUESTIONS:
            said, of = pair["summary"][q], [r["questions"][q] for r in pair["routes"]]
            for word in ("supported", "limited", "blocked"):
                self.assertEqual(said[word], sum(a["answer"] == word for a in of), (q, word))
            for word in ("limited", "blocked"):
                want = {c: sum(a["answer"] == word and c in a["because"] for a in of) for c in ORDER}
                self.assertEqual({c: n for c, n in said[word + "_by"].items() if n}, {c: n for c, n in want.items() if n}, (q, word))
        for c in (row[0] for row in TABLE if row[2] == "route"):
            want = {s: sum(r["checks"].get(c, {}).get("status") == s for r in pair["routes"]) for s in ("ok", "differs", "missing")}
            self.assertEqual(pair["route_checks"][c], want, c)


class FixtureFiles(Case):
    """These need no tool."""

    def test_rebuilding_gives_the_files_on_disk(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(mf.main(["--out", str(FIXTURES), "--check"]), 0, out.getvalue())

    def test_hand_typed_results_agree_with_a_second_reading(self):
        for name in REPORTED:
            with self.subTest(name):
                (own,), want = own_pairs(unzipped(fixture(name))).values(), expected(name)
                own = plain(own)
                for k in INDEX[name]["expect"].get("at_least", ()):
                    own["routes"].pop(k), want["routes"].pop(k)
                self.assertEqual(own, want)

    def test_generator_does_not_clean_or_replace_existing_files(self):
        folder = self.temp()
        for name in ("extra.zip", "base.zip", "index.json"):
            (folder / name).write_bytes(b"mine")
        with self.assertRaises(SystemExit) as refused, contextlib.redirect_stderr(io.StringIO()):
            mf.main(["--out", str(folder)])
        self.assertEqual(refused.exception.code, 2)
        for name in ("extra.zip", "base.zip", "index.json"):
            self.assertEqual((folder / name).read_bytes(), b"mine")

    def test_fixtures_are_small_and_synthetic(self):
        for name in INDEX:
            self.assertLess(len(fixture(name)), 20000, name)
        self.assertEqual({r["platform"] for n, r in unzipped(fixture("base")).items() if "recording" in n}, {"SYNTHETIC"})


class Fixtures(Case):
    """Every row of fixtures/index.json, as a module and through the command line."""

    def test_reported(self):
        for name in REPORTED:
            with self.subTest(name):
                model = assess(fixture(name))
                (pair,), want = model["pairs"], expected(name)
                got = seen(pair)
                for k in INDEX[name]["expect"].get("at_least", ()):
                    have, need = got["routes"].pop(k), want["routes"].pop(k)
                    for c in INDEX[name]["expect"]["routes"][k]["checks"]:
                        self.assertEqual(have["checks"][c], need["checks"][c], (k, c))
                    for q, (word, because) in need["questions"].items():
                        self.assertEqual(have["questions"][q][0], word, (k, q))
                        self.assertLessEqual(set(because), set(have["questions"][q][1]), (k, q))
                self.assertEqual(got, want)
                self.assertFalse(model["archive"]["pinned"])

    def test_rejected(self):
        for name in REJECTED:
            with self.subTest(name):
                self.assertIn(code(fixture(name)), INDEX[name]["expect"]["reject"])

    def test_command_line(self):
        folder = self.temp()
        for name, f in INDEX.items():
            with self.subTest(name):
                out, codes = folder / name, f["expect"].get("reject")
                got = self.cli(FIXTURES / f["file"], "--out", out, "--any-archive")
                if codes is None:
                    self.assertEqual((got.returncode, got.stderr), (0, b""))
                    self.assertEqual(sorted(x.name for x in out.iterdir()), ["comparability.html", "comparability.json"])
                    self.assertEqual(json.loads((out / "comparability.json").read_text("utf-8")), assess(fixture(name)))
                    continue
                self.assertEqual(got.returncode, 3)
                line = re.fullmatch(r"rejected \[([a-z-]+)\]: \S[^\n]*\n", got.stderr.decode())
                self.assertTrue(line, got.stderr)
                self.assertIn(line.group(1), codes)
                self.assertFalse(out.exists(), "a rejected archive left output")

    def test_rejection_leaves_earlier_output_alone(self):
        out = self.temp()
        for name in ("comparability.json", "comparability.html", "other.txt"):
            (out / name).write_text("earlier")
        for flags in ([], ["--check"]):
            self.assertEqual(self.cli(FIXTURES / "swapped-labels.zip", "--out", out, "--any-archive", *flags).returncode, 3)
            self.assertEqual({x.name: x.read_text() for x in out.iterdir()},
                             dict.fromkeys(("comparability.json", "comparability.html", "other.txt"), "earlier"))

    def test_unpinned_archives_need_the_flag(self):
        self.assertEqual(code(fixture("base"), any_archive=False), "unpinned")
        with self.assertRaises(tool().Rejected):
            tool().assess(fixture("base"))
        out = self.temp() / "out"
        got = self.cli(FIXTURES / "base.zip", "--out", out)
        self.assertEqual((got.returncode, got.stderr[:21], out.exists()), (3, b"rejected [unpinned]: ", False))


class Boundaries(Case):
    """Just inside and just outside each threshold."""

    def route(self, change, name=D1, start=World):
        pair = assess(zipped(made(change, start)))["pairs"][0]
        return next(r for r in pair["routes"] if r["key"] == name)

    def test_timeline(self):
        far = 199.8
        for check, want, values in (
                ("fault_start", "ok", dict(on=11.0, off=41.0)), ("fault_start", "differs", dict(on=11.1, off=41.1)),
                ("fault_start", "ok", dict(on=9.0, off=39.0)), ("fault_start", "differs", dict(on=8.9, off=38.9)),
                ("place", "ok", dict(shift=(0, 50.0, 0))), ("place", "differs", dict(shift=(0, 50.1, 0))),
                ("place", "ok", dict(shift=(30.0, -40.0, 0))), ("place", "differs", dict(shift=(30.1, -40.0, 0))),
                ("place", "ok", dict(shift=(0, 0, -20.0))), ("place", "differs", dict(shift=(0, 0, -20.1))),
                ("place", "ok", dict(shift=(0, 0, 20.0))), ("place", "differs", dict(shift=(0, 0, 20.1))),
                ("window", "ok", dict(off=41.0)), ("window", "differs", dict(off=41.1)),
                ("window", "ok", dict(off=39.0)), ("window", "differs", dict(off=38.9)),
                ("position", "missing", dict(lost=149.8, end=far)), ("position", "ok", dict(lost=150.2, end=far)),
                ("position", "missing", dict(lost=0.0)),
                ("clock", "ok", dict(end=44.8)), ("clock", "differs", dict(step=1.1))):
            for side in (OLDER, NEWER):
                with self.subTest(check=check, side=side, **values):
                    got = self.route(mf.drift1(side, **values))["checks"]
                    self.assertEqual(got[check]["status"], want)
                    others = {c for c, v in got.items() if c in ("fault_start", "place", "window", "clock") and v["status"] != "ok"}
                    self.assertEqual(others, {check} if want == "differs" else set())

    def test_clock_start_and_one_late_sample(self):
        def later_start(w):
            t = w.tracks[NEWER][D1]
            t.update({k: t[k][1:] for k in ("t", "p", "q", "scale")})

        def late_sample(w):
            w.tracks[NEWER][D1]["t"][20] += 0.5
        for change in (later_start, late_sample):
            self.assertEqual(self.route(change)["checks"]["clock"]["status"], "differs")

    def test_agreement(self):
        for votes, want in ((0, "ok"), (1, "differs"), (2, "differs"), (3, "ok")):
            got = self.route(mf.drift1(votes=votes, worst=90.0 if votes > 1 else 30.0), start=mf.three)
            self.assertEqual(got["checks"]["agreement"]["status"], want, votes)

    def test_place_uses_the_last_sample_at_or_before_the_start(self):
        got = self.route(mf.drift1(on=9.8, off=39.8))["checks"]["place"]
        self.assertEqual((got["status"], got["basis"], got["across_m"], got["height_m"]), ("ok", "measured", 0, 0))

    def test_place_is_the_median_of_each_coordinate(self):
        delay = "replay:delay=20"

        def spread(w):
            for case, shift, on in ((DRIFT, (0, 0, 0), 10.0), (mf.JUMP, (8, 30, -3), 10.4), (delay, (100, 10, -9), 10.8)):
                w.fly(NEWER, case, "1", shift=shift, on=on, off=on + 30)
        cases = (SKY, DRIFT, mf.JUMP, delay)
        got = self.route(spread, S1, lambda: World(cases))["checks"]
        self.assertEqual(got["place"]["basis"], "inferred")
        self.assertEqual(got["fault_start"]["basis"], "inferred")
        self.assertAlmostEqual(got["place"]["across_m"], math.hypot(8, 10), delta=0.06)
        self.assertAlmostEqual(got["place"]["height_m"], 3, delta=0.06)
        # With two tracks the median lies halfway.
        got = self.route(lambda w: w.fly(NEWER, DRIFT, "1", shift=(0, 60, 0)), S1, mf.three)["checks"]["place"]
        self.assertAlmostEqual(got["across_m"], 30, delta=0.06)

    def test_a_track_may_exceed_its_row_by_015_m(self):
        for worst, want in ((89.86, None), (89.84, "inconsistent")):
            self.assertEqual(code(made(mf.on_row(NEWER, D1, worst_m=worst, worst_m_of_each=[worst] * 3))), want, worst)

    def test_a_track_counts_from_the_fault_to_its_end_or_the_position_loss(self):
        def stray(at, **values):
            def change(w):
                w.fly(NEWER, DRIFT, "1", **values)
                t = w.tracks[NEWER][D1]
                t["q"][t["t"].index(at)] = [500.0, 500.0, -20.0]
            return code(made(change))
        self.assertEqual([stray(5.8), stray(45.8), stray(30.8, lost=10.0)], [None] * 3)
        self.assertEqual([stray(30.8), stray(30.8, lost=30.0)], ["inconsistent"] * 2)

    def test_the_stated_median_may_be_off_by_0051_m(self):
        for where in ("overall", "case"):
            for off_by, want in ((0.005, None), (-0.005, None), (0.0053, "inconsistent"), (-0.0053, "inconsistent")):
                files = made()
                c = files[mf.CMP]
                part = c["overall"] if where == "overall" else c["cases"][DRIFT]
                part["candidate"]["median_worst_m"] += off_by
                self.assertEqual(code(files), want, (where, off_by))

    def test_versions_are_ordered_as_numbers(self):
        self.assertIsNone(code(made(start=lambda: World(versions=("1.9.0", "1.10.0")))))
        self.assertEqual(code(made(start=lambda: World(versions=("1.10.0", "1.9.0")))), "swapped")


class Rules(Case):
    def test_pair_checks(self):
        both = lambda a, b=None, **kw: (lambda w: (w.recs[0].update(a), w.recs[1].update(a if b is None else b)))
        sim = lambda a, b=None: both({"sim_version": a}, None if b is None else {"sim_version": b})
        target = lambda a, b: both({"estimator": a}, {"estimator": b})
        for check, want, change in (
                ("environment", "differs", mf.header(NEWER, numpy="2.0.1")), ("limits", "differs", mf.header(NEWER, limit_vertical_m=30.0)),
                ("overrides", "ok", mf.both(params={"DEMO_GAIN": 1.0})),
                ("overrides", "differs", both({"params": {"DEMO_GAIN": 1.0}}, {"params": {"DEMO_GAIN": 1.5}})),
                ("simulator", "ok", sim("demo-sim v2.0.1")), ("simulator", "missing", sim("demo-sim")),
                ("simulator", "differs", sim("demo-sim's own", "other-sim's own")),
                ("target", "ok", target("demo-1.0.0-copter", "demo-1.1.0-copter")),
                ("target", "differs", target("demo-copter", "demo-1.0.0-copter"))):
            with self.subTest(check=check, want=want):
                self.assertEqual(assess(zipped(made(change)))["pairs"][0]["checks"][check]["status"], want)

    def test_answers_follow_from_the_statuses(self):
        for name in REPORTED:
            files = unzipped(fixture(name))
            pair = seen(assess(fixture(name))["pairs"][0])
            a, b = ({mf.key(r): r for r in files[f + "/recording.json"]["flights"]} for f in mf.w0.folders)
            self.assertEqual(pair["cause"], answer(pair["checks"], "cause"), name)
            for k, r in pair["routes"].items():
                all_bad = k in a and k in b and all(x["repeats_unsafe"] == x["repeats"] for x in (a[k], b[k]))
                for q in QUESTIONS:
                    self.assertEqual(r["questions"][q], answer({**pair["checks"], **r["checks"]}, q, all_bad), (name, k, q))

    def test_a_block_beats_a_limit_and_reasons_keep_table_order(self):
        def change(w):
            w.recs[NEWER].update(platform="SYNTHETIC-2", speedup=10.0, limit_m=40.0)
            w.fly(NEWER, DRIFT, "1", votes=2, off=30.0, step=2.0, lost=5.0, noticed=None)
        got = seen(assess(zipped(made(change)))["pairs"][0])["routes"]
        self.assertEqual(got[D1]["questions"], mf.answers(mf.B("limits", "window", "position", "agreement"), mf.B("window", "position"),
                                                          mf.B("notice"), mf.B("clock")))
        self.assertEqual(got[D2]["questions"], mf.answers(
            mf.B("limits"), mf.L("environment", "speedup", "other_flights"), mf.L("environment", "speedup", "other_flights"),
            mf.L("environment", "speedup")))

    def test_counts_follow_from_the_routes(self):
        for name in REPORTED:
            with self.subTest(name):
                self.check_counts(assess(fixture(name))["pairs"][0])

    def test_exchanging_two_releases_consistently_changes_no_answer(self):
        for name in REPORTED:
            with self.subTest(name):
                files = mirror(unzipped(fixture(name)))
                self.assertEqual(seen(assess(zipped(files))["pairs"][0]), seen(assess(fixture(name))["pairs"][0]))

    def test_plain_form(self):
        def everywhere(field, old, to):
            def change(w):
                for side in (OLDER, NEWER):
                    rec, tracks = w.recs[side], w.tracks[side]
                    rec[field + "s"] = [to if x == old else x for x in rec[field + "s"]]
                    for r in rec["flights"]:
                        was = mf.key(r)
                        r[field] = to if r[field] == old else r[field]
                        if was in tracks:
                            tracks[mf.key(r)] = tracks.pop(was)
            return change
        for to, want in (("loss", None), ("baro_offset:size=40", None), ("jump:size=0.5", None), ("jump:size=.5", "ambiguous-key"),
                         ("jump:size=3.0", "ambiguous-key"), ("jump:size=03", "ambiguous-key"), ("jump:size=3,", "ambiguous-key"),
                         ("jump:", "ambiguous-key"), ("jump ", "ambiguous-key"), ("jump:Size=3", "ambiguous-key"),
                         ("jump:size =3", "ambiguous-key"), ("jump:a=1,a=1", "ambiguous-key"), ("", "ambiguous-key")):
            with self.subTest(scenario=to):
                self.assertEqual(code(made(everywhere("case", DRIFT, to))), want)
        for to, want in (("12", None), ("01", "ambiguous-key"), ("1.0", "ambiguous-key"), ("+1", "ambiguous-key"),
                         ("", "ambiguous-key"), (1, "ambiguous-key")):
            with self.subTest(route=to):
                self.assertEqual(code(made(everywhere("seed", "1", to))), want)

    def test_needed_fields(self):
        rec = ("format", "kind", "label", "estimator", "source_sha256", "deadreckon", "python", "numpy", "platform", "sim_version",
               "params", "limit_m", "limit_vertical_m", "repeats", "speedup", "cases", "seeds", "flights")
        row = ("case", "seed", "replay_sha256", "repeats", "status", "unsafe", "repeats_unsafe", "worst_m", "noticed_after_s",
               "position_lost_after_s")
        places = {"header": (rec, lambda f: f[mf.REC1]), "row": (row, lambda f: f[mf.REC1]["flights"][2]),
                  "track": (("t", "p", "q", "on", "off"), lambda f: f[mf.REP1][D1])}
        for where, (names, find) in places.items():
            for name in names:
                files = made()
                del find(files)[name]
                self.assertEqual(code(files), "format", "%s without %s" % (where, name))
                files = made()
                find(files)[name] = {"wrong": "type"} if name != "params" else 3
                want = {"format"} | ({"ambiguous-key"} if name in ("case", "seed", "cases", "seeds") else set())
                self.assertIn(code(files), want, "%s with a wrong %s" % (where, name))

    def test_wrong_ranges(self):
        for name, value in (("limit_m", -50.0), ("limit_m", True), ("repeats", 0), ("repeats", 3.5), ("speedup", 0)):
            files = made()
            files[mf.REC1][name] = value
            self.assertEqual(code(files), "format", (name, value))
        for name, value in (("worst_m", -1.0), ("position_lost_after_s", -1.0), ("noticed_after_s", "5"), ("unsafe", 1), ("repeats_unsafe", -1)):
            files = made()
            files[mf.REC1]["flights"][2][name] = value
            self.assertEqual(code(files), "format", (name, value))

    def test_track_lists_must_be_equally_long(self):
        for name in ("t", "p", "q"):
            files = made()
            files[mf.REP1][D1][name].pop()
            self.assertEqual(code(files), "format", name)

    def test_comparison_lists_must_follow_from_the_rows(self):
        for field, value in (("flights", 3), ("introduced", [D1]), ("fixed", [D1]), ("still_unsafe", 1)):
            for case in (None, DRIFT):
                files = made()
                c = files[mf.CMP]
                (c["cases"][case] if case else c["overall"])[field] = value
                self.assertEqual(code(files), "inconsistent", (field, case))

    def test_order_of_pairs_and_routes(self):
        w = World(seeds=("10", "2", "1"))
        w.recs[NEWER]["cases"].append(mf.JUMP)
        w.refill(NEWER)
        got = [r["key"] for r in assess(zipped(w.files()))["pairs"][0]["routes"]]
        self.assertEqual(got[:6], ["%s#%s" % (c, s) for c in (SKY, DRIFT) for s in ("1", "2", "10")])
        self.assertEqual(sorted(got[6:]), sorted(mf.JUMP + "#" + s for s in ("1", "2", "10")))
        plane, copter = World(product="demo-plane"), World()
        model = assess(zipped({**plane.files(), **copter.files()}))
        self.assertEqual([p["id"] for p in model["pairs"]], [copter.pair, plane.pair])
        self.assertEqual(seen(model["pairs"][0]), seen(model["pairs"][1]))

    def test_the_order_of_members_does_not_matter(self):
        a = assess(fixture("verdict-changed"))
        b = assess(mf.pack(mf.encode(unzipped(fixture("verdict-changed")))[::-1]))
        self.assertEqual(a["pairs"], b["pairs"])

    def test_shape_of_the_model(self):
        data = fixture("base")
        m = assess(data)
        self.assertEqual((m["format"], m["tool"]), (1, "paired-evidence 1"))
        self.assertEqual(m["archive"], {"sha256": mf.hashlib.sha256(data).hexdigest(), "bytes": len(data), "pinned": False})
        self.assertEqual(m["thresholds"], {"fault_window_s": 150, "start_s": 1, "window_s": 1, "across_m": 50, "height_m": 20, "peak_slack_m": 0.15})
        self.assertEqual([(c["id"], c["group"], c["scope"]) for c in m["checks"]], [row[:3] for row in TABLE])
        self.assertTrue(all(c["meaning"] for c in m["checks"]))
        self.assertEqual([(q["id"], q["scope"]) for q in m["questions"]], [(q, "route") for q in QUESTIONS] + [("cause", "pair")])
        (pair,) = m["pairs"]
        for side, folder, version in (("older", mf.w0.folders[0], "1.0.0"), ("newer", mf.w0.folders[1], "1.1.0")):
            self.assertEqual(pair[side], {"folder": folder, "label": "Demo copter " + version, "version": version,
                                          "binary_sha256": mf.sha("synthetic build " + folder)})
        for r in [pair, *pair["routes"]]:
            for v in r["checks"].values():
                self.assertLessEqual({"status", "older", "newer", "note"}, set(v))
        for r in pair["routes"]:
            self.assertEqual(r["key"], "%s#%s" % (r["scenario"], r["route"]))
        for c in pair["channels"]:
            self.assertLessEqual({"name", "older", "newer", "of", "note"}, set(c))
            for side in ("older", "newer"):
                self.assertTrue(c[side] is None or 0 <= c[side], c)
        self.assertTrue(any(c["older"] is None for c in pair["channels"]), "no channel is shown as never held")


def real_archive():
    path = os.environ.get(VARIABLE)
    above = [d / "docs" / "data" / "sitl-releases.zip" for d in (Path.cwd(), *HERE.parents)]
    path = Path(path) if path else next((p for p in above if p.is_file()), None)
    if path is None or not path.is_file():
        raise unittest.SkipTest("set %s to the path of sitl-releases.zip to run the real-archive tests" % VARIABLE)
    return path


class RealArchive(Case):
    @classmethod
    def setUpClass(cls):
        cls.path = real_archive()
        cls.data = cls.path.read_bytes()
        cls.sha = mf.hashlib.sha256(cls.data).hexdigest()
        if cls.sha != PINNED:
            raise AssertionError("%s is not the pinned archive" % VARIABLE)
        cls.files = unzipped(cls.data)
        cls.own = own_pairs(cls.files)
        cls.model = tool().assess(cls.data) if TOOL.is_file() else None

    def one_pair(self, pair):
        """A new archive with one real pair, decoded, and its two folders."""
        folders = pair.split("-to-")
        return {n: copy.deepcopy(v) for n, v in self.files.items() if n.split("/")[0] in (pair, *folders)}, folders

    def test_every_route_and_pair(self):
        self.assertEqual([p["id"] for p in self.model["pairs"]], sorted(self.own))
        self.assertEqual((len(self.own), sum(len(p["routes"]) for p in self.own.values())), (4, 160))
        for pair in self.model["pairs"]:
            own, got = self.own[pair["id"]], seen(pair)
            self.assertEqual((got["checks"], got["cause"]), (own["checks"], own["cause"]), pair["id"])
            self.assertEqual([r["key"] for r in pair["routes"]], list(own["routes"]))
            for r in pair["routes"]:
                mine = own["routes"][r["key"]]
                with self.subTest(pair=pair["id"], route=r["key"]):
                    self.assertEqual(got["routes"][r["key"]], {k: mine[k] for k in ("checks", "questions")})
                    place = r["checks"]["place"]
                    if mine["extra"]:
                        self.assertEqual((place["basis"], r["checks"]["fault_start"]["basis"]), (mine["extra"]["basis"],) * 2)
                        self.assertAlmostEqual(place["across_m"], mine["extra"]["across"], delta=0.06)
                        self.assertAlmostEqual(place["height_m"], mine["extra"]["height"], delta=0.06)
            self.check_counts(pair)

    def test_the_real_comparisons_follow_from_the_rows(self):
        """My restatement of comparison.json, checked against the real ones, since the fixtures depend on it."""
        for name, c in self.files.items():
            if name.endswith("comparison.json"):
                mine = mf.compare(*(self.files[f + "/recording.json"] for f in name.split("/")[0].split("-to-")))
                self.assertEqual({k: mine[k] for k in ("uncertain", "not_flown", "baseline", "candidate")},
                                 {k: c[k] for k in ("uncertain", "not_flown", "baseline", "candidate")})
                for got, want in [(mine["overall"], c["overall"])] + [(mine["cases"][k], c["cases"][k]) for k in c["cases"]]:
                    for k in ("flights", "introduced", "fixed", "still_unsafe"):
                        self.assertEqual(got[k], want[k])
                    for side in ("baseline", "candidate"):
                        self.assertEqual(got[side]["unsafe"]["count"], want[side]["unsafe"]["count"])
                        self.assertAlmostEqual(got[side]["median_worst_m"], want[side]["median_worst_m"], delta=0.0051)

    def test_the_pin(self):
        self.assertEqual(self.model["archive"], {"sha256": PINNED, "bytes": len(self.data), "pinned": True})
        repacked = zipped(self.files)
        self.assertEqual(code(repacked, any_archive=False), "unpinned")
        self.assertEqual(assess(repacked)["pairs"], self.model["pairs"])

    def test_swapping_a_real_pair(self):
        def rename(files, folders):
            files[folders[1] + "-to-" + folders[0] + "/comparison.json"] = files.pop("-to-".join(folders) + "/comparison.json")

        def exchange(*names, tracks=False):
            def change(files, folders):
                a, b = (files[f + "/recording.json"] for f in folders)
                for n in names:
                    a[n], b[n] = b[n], a[n]
                if tracks:
                    x, y = (f + "/replays.json" for f in folders)
                    files[x], files[y] = files[y], files[x]
            return change

        def sides(files, folders):
            c = files["-to-".join(folders) + "/comparison.json"]
            for part in [c, c["overall"], *c["cases"].values()]:
                mf.flip(part)
        everything = tuple(self.files["px4-plane-1.16.2/recording.json"])
        for pair in self.own:
            self.assertIsNone(code(self.one_pair(pair)[0]), "one real pair alone is accepted")
            for what, change in (("folder", rename), ("labels", exchange("label")), ("hashes", exchange("source_sha256")), ("sides", sides),
                                 ("recordings", exchange(*everything, tracks=True)), ("rows and tracks", exchange("flights", tracks=True)),
                                 ("rows", exchange("flights")), ("tracks", exchange(tracks=True))):
                with self.subTest(pair=pair, exchanged=what):
                    files, folders = self.one_pair(pair)
                    change(files, folders)
                    self.assertEqual(code(files), "swapped")

    def test_exchanging_a_real_pair_consistently_changes_no_answer(self):
        for pair in self.own:
            files, _ = self.one_pair(pair)
            self.assertEqual(seen(assess(zipped(mirror(files)))["pairs"][0]), plain(self.own[pair]), pair)

    def test_command_line_and_page(self):
        out = self.temp()
        for args, kw in (((self.path,), {}), ((), {"archive": self.path})):
            self.assertEqual(self.cli(*args, "--out", out, **kw).returncode, 0)
            self.assertEqual(json.loads((out / "comparability.json").read_text("utf-8")), self.model)
            self.assertEqual(self.cli(*args, "--out", out, "--check", **kw).returncode, 0)
        page = (out / "comparability.html").read_text("utf-8")
        Page.check_page(self, page, self.model)
        self.assertNotIn("not the pinned archive", page.lower())
        self.assertNotIn(str(self.path.parent), page + (out / "comparability.json").read_text("utf-8"))


class CommandLine(Case):
    BASE = FIXTURES / "base.zip"

    def test_check(self):
        out = self.temp() / "new" / "folder"
        self.assertEqual(self.cli(self.BASE, "--out", out, "--check", "--any-archive").returncode, 1)
        self.assertFalse(out.exists(), "--check wrote something")
        self.assertEqual(self.cli(self.BASE, "--out", out, "--any-archive").returncode, 0)
        self.assertEqual(self.cli(self.BASE, "--out", out, "--check", "--any-archive").returncode, 0)
        for name in ("comparability.json", "comparability.html"):
            good = (out / name).read_bytes()
            bad = good[:200] + bytes([good[200] ^ 1]) + good[201:]
            (out / name).write_bytes(bad)
            self.assertEqual(self.cli(self.BASE, "--out", out, "--check", "--any-archive").returncode, 1, name)
            self.assertEqual((out / name).read_bytes(), bad, "--check repaired the file")
            (out / name).unlink()
            self.assertEqual(self.cli(self.BASE, "--out", out, "--check", "--any-archive").returncode, 1, name)
            (out / name).write_bytes(good)
        self.assertEqual(self.cli(FIXTURES / "split.zip", "--out", out, "--check", "--any-archive").returncode, 1)

    def test_the_same_input_gives_the_same_bytes(self):
        a, b = self.temp(), self.temp()
        moved = self.temp() / "elsewhere.zip"
        shutil.copyfile(str(FIXTURES / "verdict-changed.zip"), str(moved))
        for out, path in ((a, FIXTURES / "verdict-changed.zip"), (b, moved)):
            self.assertEqual(self.cli(path, "--out", out, "--any-archive", cwd=out).returncode, 0)
        for name in ("comparability.json", "comparability.html"):
            self.assertEqual((a / name).read_bytes(), (b / name).read_bytes())
            self.assertNotIn(str(HERE.parent), (a / name).read_text("utf-8"))

    def test_usage_errors(self):
        out = self.temp() / "out"
        for args in ((), (self.BASE,), (self.BASE, "--out"), (self.BASE, "--out", out, "--nonsense"), (self.BASE, self.BASE, "--out", out)):
            self.assertEqual(self.cli(*args).returncode, 2, args)
        self.assertFalse(out.exists())

    def test_no_archive(self):
        above = [d for d in TOOL.parents if (d / "docs" / "data" / "sitl-releases.zip").exists()]
        folder = self.temp()
        if not above:
            got = self.cli("--out", folder / "out", cwd=folder)
            self.assertEqual(got.returncode, 2)
            self.assertIn(VARIABLE.encode(), got.stderr)
        # A bad value is an error even where another archive could be found.
        (folder / "docs" / "data").mkdir(parents=True)
        shutil.copyfile(str(self.BASE), str(folder / "docs" / "data" / "sitl-releases.zip"))
        for value in (folder / "none.zip", folder):
            got = self.cli("--out", folder / "out", "--any-archive", cwd=folder, archive=value)
            self.assertEqual(got.returncode, 2, value)
            self.assertIn(VARIABLE.encode(), got.stderr)
        self.assertEqual(self.cli(folder / "none.zip", "--out", folder / "out").returncode, 2)
        self.assertFalse((folder / "out").exists())
        self.assertEqual(self.cli("--out", folder / "out", "--any-archive", cwd=folder).returncode, 0)

    def test_a_write_error(self):
        folder = self.temp()
        (folder / "file").write_text("in the way")
        self.assertEqual(self.cli(self.BASE, "--out", folder / "file", "--any-archive").returncode, 2)
        self.assertEqual((folder / "file").read_text(), "in the way")

    def test_main_returns_the_exit_code(self):
        out = str(self.temp() / "out")
        for want, args in ((0, [str(self.BASE), "--out", out, "--any-archive"]), (0, [str(self.BASE), "--out", out, "--any-archive", "--check"]),
                           (1, [str(FIXTURES / "split.zip"), "--out", out, "--any-archive", "--check"]), (2, ["--nonsense"]), (2, []),
                           (3, [str(FIXTURES / "swapped-labels.zip"), "--out", out, "--any-archive"]), (3, [str(self.BASE), "--out", out])):
            with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
                got = tool().main(args)
            self.assertIs(type(got), int, args)
            self.assertEqual(got, want, args)

    def test_find_archive(self):
        before = os.environ.pop(VARIABLE, None)
        try:
            os.environ[VARIABLE] = str(self.BASE)
            self.assertEqual(Path(tool().find_archive()), self.BASE)
            os.environ[VARIABLE] = str(HERE / "no such file")
            self.assertRaises(FileNotFoundError, tool().find_archive)
        finally:
            os.environ.pop(VARIABLE)
            if before is not None:
                os.environ[VARIABLE] = before


class Reader(HTMLParser):
    """Tags with attributes, the visible text, and the text of each table row."""
    VOID = {"meta", "link", "br", "hr", "img", "input", "col", "wbr"}

    def __init__(self, page):
        super().__init__()
        self.tags, self.text, self.rows, self.open, self.bad = [], [], [], [], []
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        if tag not in self.VOID:
            self.open.append(tag)
        if tag == "tr":
            self.rows.append([])

    def handle_endtag(self, tag):
        if not self.open or self.open.pop() != tag:
            self.bad.append(tag)

    def handle_data(self, data):
        if "style" not in self.open:
            self.text.append(data)
            if "tr" in self.open:
                self.rows[-1].append(data)


class Page(Case):
    def check_page(self, page, model):
        r = Reader(page)
        self.assertEqual((r.bad, r.open), ([], []), "unbalanced tags")
        self.assertNotIn("script", {t for t, _ in r.tags})
        self.assertIsNone(re.search(r"https?:|url\(|@import|javascript:", page, re.I))
        for tag, attrs in r.tags:
            self.assertFalse([a for a in attrs if a.startswith("on")], tag)
            for a in ("src", "href", "action", "data", "srcset"):
                self.assertTrue((attrs.get(a) or "#").startswith("#"), (tag, attrs))
        policy = [a.get("content", "") for t, a in r.tags if t == "meta" and (a.get("http-equiv") or "").lower() == "content-security-policy"]
        self.assertEqual(len(policy), 1)
        self.assertIn("default-src 'none'", policy[0])
        text = " ".join(r.text)
        self.assertIsNone(re.search(r"\b(NaN|undefined|None|null|Infinity)\b", text))
        for pair in model["pairs"]:
            for side in ("older", "newer"):
                self.assertIn(pair[side]["label"], text)
        rows = [" ".join(x) for x in r.rows]
        for check, scope in [(c["id"], c["scope"]) for c in model["checks"]]:
            found = {v["status"] for p in model["pairs"] for x in ([p] if scope == "pair" else p["routes"])
                     for c, v in x["checks"].items() if c == check}
            # The page may write an id with a space. Its statuses must stand beside it as words, not only as colours.
            name = r"\b%s" % check.replace("_", "[ _]")
            for word in found:
                self.assertTrue(any(re.search(name, x) and re.search(r"\b%s\b" % word, x) for x in rows), (check, word))

    def test_fixture_pages(self):
        for name in REPORTED:
            with self.subTest(name):
                model = assess(fixture(name))
                page = tool().render(model)
                self.check_page(page, model)
                self.assertIn("Not the pinned archive", page)

    def test_text_from_the_archive_is_escaped(self):
        hostile = "<img src=x onerror=alert(1)>\"'&<b>"
        for field in ("platform", "python", "numpy", "deadreckon", "sim_version", "estimator"):
            for change in (mf.both(**{field: hostile}), mf.header(NEWER, **{field: hostile})):
                with self.subTest(field):
                    model = assess(zipped(made(change)))
                    page = tool().render(model)
                    self.check_page(page, model)
                    self.assertNotIn("<img", page)
                    self.assertNotIn("<b>\"", page)
                    self.assertIn(html.escape("<img src=x"), page)


if __name__ == "__main__":
    unittest.main()
