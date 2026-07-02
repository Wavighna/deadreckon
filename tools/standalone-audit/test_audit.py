"""python3 -m unittest -v test_audit      (standard library only; needs the saved bundle beside this folder)"""
import ast
import copy
import io
import itertools
import json
import random
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import altered
import audit

HERE = Path(__file__).resolve().parent
N = 100


def held(mask):
    """The definition, read off word for word: first k with six True samples from k on."""
    return next((k for k in range(len(mask) - 5) if all(mask[k:k + 6])), None)


def flight(seed, up=(), across=(), missing=(), bound=5.0):
    """(recording row, trace) with 30 m of vertical, or 60 m of horizontal, error over the given sample spans."""
    y = {"up": [1.0] * N, "across": [1.0] * N}
    for axis, spans, size in (("up", up, 30.0), ("across", across, 60.0)):
        for a, b in spans:
            y[axis][a:b] = [size] * (b - a)
    row = {"case": "c", "seed": seed, "replay_sha256": seed * 64, "status": "flown"}
    for axis, limit, bad, at, sure in (("across", 50, "unsafe", "unsafe_at_s", "misled"), ("up", 20, "unsafe_vertical", "unsafe_vertical_at_s", "misled_vertical")):
        k = held([v > limit for v in y[axis]])
        row.update({bad: k is not None, at: None if k is None else (k + 1) / 5, sure: k is not None and bound < limit})
    for k in missing:
        y["up"][k] = None
    return row, {"on": 5.0, "off": 10.0, **y, "across_bound": [bound] * N, "up_bound": [bound] * N}


class Folder(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)

    def put(self, name, flights, **kw):
        d = self.root / name
        d.mkdir(exist_ok=True)
        rows = [r for r, _ in flights]
        rec = {"format": 1, "kind": "navigation-only", "label": name, "sim_version": "1", "limit_m": 50.0, "limit_vertical_m": 20.0,
               "cases": ["c"], "seeds": [r["seed"] for r in rows], "flights": rows, **kw}
        (d / "recording.json").write_text(json.dumps(rec))
        (d / "replays.json").write_text("{}")
        digest = audit.hashlib.sha256((d / "recording.json").read_bytes()).hexdigest()
        (d / "traces.json").write_text(json.dumps({"format": 1, "kind": "estimator-traces", "hz": 5, "samples": N, "recording_sha256": digest,
                                                   "flights": {f"c#{r['seed']}": s for r, s in flights}}))
        return d

    def audit(self, old, new):
        return audit.audit(self.put("old", old), self.put("new", new), altered.LIMITS)


class Events(unittest.TestCase):
    def test_hold_matches_the_definition(self):
        rng = random.Random(1)
        for _ in range(3000):
            m = [rng.random() < 0.8 for _ in range(rng.randrange(0, 30))]
            self.assertEqual(audit.first_hold(m, 0, None), held(m))

    def test_unknown_samples_against_every_possible_filling(self):
        rng = random.Random(2)
        seen = set()
        for _ in range(1500):
            m = [rng.random() < 0.85 for _ in range(16)]
            holes = rng.sample(range(16), rng.randrange(1, 5))
            answers = set()
            for fill in itertools.product((False, True), repeat=len(holes)):
                for k, v in zip(holes, fill):
                    m[k] = v
                answers.add(held(m))
            for k in holes:
                m[k] = None
            low, high = audit.span(m)
            late = lambda k: 99 if k is None else k
            self.assertEqual((late(low), late(high)), (min(map(late, answers)), max(map(late, answers))))
            seen.add(len(answers) == 1)
        self.assertEqual(seen, {True, False})

    def intervals(self, error, limit=20.0):
        return audit.reconstruct(error, [5.0] * len(error), limit)["intervals"]

    def series(self, *spans):
        return flight("1", up=spans)[1]["up"]

    def test_boundaries(self):
        self.assertEqual(self.intervals(self.series((20, 25))), [])
        self.assertEqual(self.intervals(self.series((20, 26))), [{"breach": 4.2, "recovery": 5.4}])
        self.assertEqual(self.intervals([20.0] * N), [])  # exactly at the limit is within it
        self.assertEqual(self.intervals(self.series((0, N))), [{"breach": 0.2, "recovery": None}])
        self.assertEqual(self.intervals(self.series((20, N - 5))), [{"breach": 4.2, "recovery": None}])
        self.assertEqual(self.intervals(self.series((20, N - 6))), [{"breach": 4.2, "recovery": 19.0}])

    def test_a_short_return_does_not_end_a_breach(self):
        self.assertEqual(self.intervals(self.series((20, 40), (45, 60))), [{"breach": 4.2, "recovery": 12.2}])
        self.assertEqual(self.intervals(self.series((20, 40), (46, 60))), [{"breach": 4.2, "recovery": 8.2}, {"breach": 9.4, "recovery": 12.2}])

    def test_overconfidence_is_held_together_with_the_error(self):
        e = self.series((20, 40))
        run = lambda sure: audit.reconstruct(e, [5.0 if k in sure else 99.0 for k in range(N)], 20.0)["overconfident"]
        self.assertIs(run(range(30, 36)), True)
        self.assertIs(run(range(35, 60)), False)  # only five samples of both
        self.assertIs(audit.reconstruct(e, [20.0] * N, 20.0)["overconfident"], False)  # a bound at the limit is not inside it
        self.assertIsNone(audit.reconstruct(e, [None] * N, 20.0)["overconfident"])
        self.assertIs(audit.reconstruct(self.series(), [None] * N, 20.0)["overconfident"], False)  # never wrong, so never wrong and sure


class Uncertainty(unittest.TestCase):
    def test_exact_bootstrap_matches_listing_every_resample(self):
        rng = random.Random(3)
        for _ in range(60):
            n = rng.randrange(1, 6)
            d = [rng.randrange(-2, 3) for _ in range(n)]
            totals = sorted(sum(x) for x in itertools.product(d, repeat=n))
            at = lambda num, den: next(t for i, t in enumerate(totals) if (i + 1) * den >= num * len(totals))
            self.assertEqual(audit.resample(d, 7), (at(1, 40) / 7, at(39, 40) / 7))

    def test_unknowns_widen_the_range(self):
        pair = lambda seed, old, new: {"seed": seed, "baseline": {"up": {"unsafe": old}}, "candidate": {"up": {"unsafe": new}}, "change": {"up": audit.change(old, new)}}
        u = audit.share([pair("1", False, True), pair("2", False, None)], ["1", "2"], "up")
        self.assertEqual((u["change"], u["interval_95"], u["unknown"]), ([0.5, 1.0], [0.0, 1.0], 1))


class Outcomes(Folder):
    def test_pass_regression_unknown_and_contradiction(self):
        ok, bad = [flight("1"), flight("2")], [flight("1"), flight("2", up=[(20, 40)])]
        self.assertEqual(self.audit(ok, ok)["exit_code"], 0)
        self.assertEqual(self.audit(bad, ok)["exit_code"], 0)  # a fix is not a failure
        r = self.audit(ok, bad)
        self.assertEqual((r["exit_code"], r["regressions"]), (3, {"across": [], "up": ["c#2"]}))
        hole = [flight("1"), flight("2", missing=range(20, 26))]
        r = self.audit(ok, hole)
        self.assertEqual((r["exit_code"], r["unknown_changes"]["up"]), (4, ["c#2"]))
        self.assertEqual(self.audit(ok, [flight("1"), flight("2", missing=[20])])["exit_code"], 0)  # one hole cannot hide a second
        bad[1][0]["unsafe_vertical"] = False
        self.assertEqual(self.audit(ok, bad)["exit_code"], 5)

    def test_a_missing_claim_is_unknown_and_not_a_pass(self):
        f = [flight("1", up=[(20, 40)])]
        f[0][1]["up_bound"] = None
        r = self.audit(f, f)
        self.assertEqual((r["exit_code"], r["claims"]["contradicted"]), (4, []))
        self.assertIn("overconfidence", r["unknown"][0])

    def test_a_recorded_crash_is_unknown(self):
        row = {"case": "c", "seed": "1", "replay_sha256": "1" * 64, "status": "crashed", "unsafe": True}
        r = self.audit([flight("1")], [(row, None)])
        self.assertEqual(r["exit_code"], 4)
        self.assertIn("crash", r["claims"]["unverifiable"][0])

    def test_traces_must_belong_to_the_recording_beside_them(self):
        ok = [flight("1")]
        old, new = self.put("old", ok), self.put("new", ok)
        path = new / "recording.json"
        path.write_text(path.read_text() + " ")  # the same content in a different file
        r = audit.audit(old, new, altered.LIMITS)
        self.assertEqual((r["exit_code"], r["claims"]["contradicted"]), (5, ["candidate: the traces name a different recording file"]))

    def test_a_repeated_key_is_refused(self):
        ok = [flight("1")]
        old, new = self.put("old", ok), self.put("new", ok)
        (new / "replays.json").write_text('{"c#1": null, "c#1": null}')
        self.assertIn("twice", audit.audit(old, new, altered.LIMITS)["reason"])

    def test_the_limits_are_the_auditors(self):
        ok = [flight("1")]
        r = audit.audit(self.put("old", ok, limit_vertical_m=500.0), self.put("new", ok, limit_vertical_m=500.0), altered.LIMITS)
        self.assertEqual(r["outcome"], "contradicted")

    def test_junk_anywhere_is_answered_and_never_crashes(self):
        good = [flight("1"), flight("2", up=[(20, 40)])]
        old, new = self.put("old", good), self.put("new", good)
        seen = set()
        for file in ("recording.json", "traces.json"):
            text = (new / file).read_text()
            x = json.loads(text)
            places = [(k,) for k in x] + ([("flights", 1, k) for k in x["flights"][1]] if file == "recording.json" else [("flights", "c#2", k) for k in x["flights"]["c#2"]])
            for where in places:
                for junk in ("drop", None, True, -1, 10 ** 400, "x", "", [], {}, [None], [[]]):
                    y = copy.deepcopy(x)
                    at = y
                    for k in where[:-1]:
                        at = at[k]
                    if junk == "drop":
                        del at[where[-1]]
                    else:
                        at[where[-1]] = junk
                    (new / file).write_text(json.dumps(y))
                    r = audit.audit(old, new, altered.LIMITS)
                    seen.add(r["outcome"])
                    audit.markdown(r)
            (new / file).write_text(text)
        self.assertTrue({"invalid", "contradicted"} <= seen)

    def test_unreadable_files_are_invalid(self):
        ok = [flight("1")]
        old, new = self.put("old", ok), self.put("new", ok)
        for raw in (b"{", b"[]", b"\xff", b'{"a": 1, "a": 2}', b'{"a": Infinity}', b"[" * 100000, b""):
            (new / "replays.json").write_bytes(raw)
            self.assertEqual(audit.audit(old, new, altered.LIMITS)["outcome"], "invalid", raw[:20])
        (new / "replays.json").unlink()
        self.assertEqual(audit.audit(old, new, altered.LIMITS)["outcome"], "invalid")

    def test_file_text_cannot_write_markup_into_the_audit(self):
        ok = [flight("1")]
        r = audit.audit(self.put("old", ok, label="a|b\n# <b>x</b>"), self.put("new", ok), altered.LIMITS)
        text = audit.markdown(r)
        self.assertNotIn("<b>", text)
        self.assertNotIn("\n# <", text)


class SavedBundle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        root = Path(cls.temp.name)
        cls.copy = altered.Copy(root / "traced")
        cls.legacy = altered.Copy(root / "legacy", kind="legacy")
        cls.original = root / "original.json"
        cls.result = cls.copy.audit(page=True)
        cls.original.write_text(json.dumps(cls.copy.audit()))

    def test_the_saved_sample(self):
        r = self.result
        self.assertEqual((r["outcome"], r["claims"]["contradicted"], r["claims"]["unverifiable"], r["unknown"]), ("regression", [], [], []))
        self.assertEqual(r["regressions"], {"across": [], "up": list(altered.NEW)})
        self.assertEqual(r["fixed"], {"across": ["jump:size=300#200000", "jump:size=300#200005"], "up": []})
        p = next(p for p in r["pairs"] if p["flight"] == altered.NEW[0])
        self.assertEqual(p["candidate"]["up"]["intervals"], [{"breach": 330.0, "recovery": 341.0}])
        self.assertEqual([round(18 * x) for a in ("across", "up") for x in r["uncertainty"][a]["all"]["interval_95"]], [-4, 0, 1, 5])

    def test_the_older_bundle_is_unknown_not_a_pass(self):
        r = self.legacy.audit()
        self.assertEqual((r["outcome"], r["claims"]["contradicted"]), ("unknown", []))
        self.assertEqual([len(r["unknown_changes"][a]) for a in ("across", "up")], [18, 18])

    def test_junk_in_the_page_never_crashes(self):
        html = (self.copy.root / "page.html").read_text()
        try:
            for path in (("labels",), ("limits",), ("pairs",), ("pairs", 13), *(("pairs", 13, k) for k in ("key", "change", "gate_new", "sides")),
                         *(("pairs", 13, "sides", 1, k) for k in ("rate", "up", "up_bound", "events"))):
                for junk in (None, True, -1, "x", [], {}, [None], [[]], [{}, {}]):
                    def change(d, path=path, junk=junk):
                        for k in path[:-1]:
                            d = d[k]
                        d[path[-1]] = junk
                    self.copy.page_data(change)
                    claims = audit.Claims()
                    inputs = {}
                    old, new = (audit.load(self.copy.root / s, s, inputs) for s in altered.SIDES) if not hasattr(self, "sides") else self.sides
                    self.sides = old, new
                    try:
                        audit.check_page((self.copy.root / "page.html").read_text(), old, new, altered.LIMITS, self.result["pairs"], claims)
                        self.assertTrue(claims.contradicted or claims.unverifiable or junk is True or path[-1] == "gate_new", (path, junk))
                    except audit.Invalid:
                        pass
                    (self.copy.root / "page.html").write_text(html)
        finally:
            (self.copy.root / "page.html").write_text(html)


def alteration(title, change, want):
    def test(self):
        self.assertEqual([r["outcome"] for r in altered.run(change, original=self.original)], want)
    test.__doc__ = title
    return test


for i, (title, change, *want) in enumerate(altered.CASES):
    setattr(SavedBundle, f"test_altered_{i:02}_" + "_".join(title.lower().replace(",", "").replace("'", "").split()), alteration(title, change, want))


class CommandLine(Folder):
    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = audit.main([str(a) for a in args])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_exit_codes_and_files(self):
        old, new = self.put("old", [flight("1")]), self.put("new", [flight("1", up=[(20, 40)])])
        j, m = self.root / "r.json", self.root / "r.md"
        self.assertEqual(self.run_main(old, old)[0], 0)
        self.assertEqual(self.run_main(old, new, "--json", j, "--markdown", m)[0], 3)
        self.assertEqual(json.loads(j.read_text())["exit_code"], 3)
        self.assertIn("What this does not establish", m.read_text())
        self.assertEqual(self.run_main(old, new, "--same-as", j)[0], 3)
        self.assertEqual(self.run_main(old, old, "--same-as", j)[0], 5)
        self.assertEqual(self.run_main(old, self.root / "absent", "--json", j)[0], 1)
        self.assertEqual(json.loads(j.read_text())["outcome"], "invalid")
        self.assertEqual(self.run_main(old)[0], 2)
        self.assertEqual(self.run_main(old, new, "--limit", "nan")[0], 2)

    def test_it_will_not_overwrite_what_it_reads(self):
        old = self.put("old", [flight("1")])
        before = (old / "traces.json").read_bytes()
        self.assertEqual(self.run_main(old, old, "--json", old / "traces.json")[0], 2)
        self.assertEqual((old / "traces.json").read_bytes(), before)

    def test_it_runs_alone_and_gives_the_same_bytes(self):
        """In Python's isolated mode, from another folder, with a different hash seed each time."""
        old, new = self.put("old", [flight("1")]), self.put("new", [flight("1", up=[(20, 40)])])
        got = []
        for i in range(2):
            out = self.root / f"{i}.json"
            r = subprocess.run([sys.executable, "-I", "-S", str(HERE / "audit.py"), str(old), str(new), "--json", str(out)], cwd=self.root, capture_output=True)
            self.assertEqual(r.returncode, 3, r.stderr)
            got.append(out.read_bytes())
        self.assertEqual(*got)

    def test_only_the_standard_library_is_imported(self):
        allowed = {"argparse", "hashlib", "json", "math", "re", "sys", "traceback", "collections", "html", "itertools", "pathlib"}
        names = set()
        for n in ast.walk(ast.parse((HERE / "audit.py").read_text())):
            if isinstance(n, ast.Import):
                names |= {a.name.split(".")[0] for a in n.names}
            elif isinstance(n, ast.ImportFrom):
                names.add(n.module.split(".")[0])
        self.assertEqual(names, allowed)


if __name__ == "__main__":
    unittest.main()
