"""python3 -m unittest -v test_realcheck      (standard library only, about 10 s)"""
import ast
import contextlib
import copy
import io
import json
import random
import shutil
import tempfile
import unittest
from pathlib import Path

import page
import realcheck as rc

SRC = rc.load()
GOOD = rc.gather()


def run(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = rc.main([str(a) for a in argv])
    return code, out.getvalue() + err.getvalue()


def conflicts(edit):
    src = copy.deepcopy(SRC)
    edit(src)
    assert src != SRC, "the edit changed nothing"
    try:
        return rc.numeric_conflicts(rc.judge(src))
    except rc.Unusable as e:  # main() turns this into exit 2
        return [str(e)]


class Solver(unittest.TestCase):
    def test_median_and_p90_of_two_bound_both_ranks(self):
        a, b = rc.reconstruct({"x": 2}, [(("x",), 0.5, 7.23), (("x",), 0.9, 12.05)])["x"]
        self.assertTrue(a[0] <= 1.205 <= a[1] and a[1] - a[0] < 0.05)
        self.assertTrue(b[0] <= 13.255 <= b[1] and b[1] - b[0] < 0.05)

    def test_true_ranked_values_are_never_excluded(self):
        rng = random.Random(20261228)
        for trial in range(60):
            scale = 10 ** rng.uniform(-1, 4)
            truth = {k: sorted(rng.expovariate(1 / scale) for _ in range(n)) for k, n in (("a", 5), ("b", 3), ("c", 2), ("d", 2))}
            facts = [((k,), f, round(rc.quantile(v, f), 2)) for k, v in truth.items() for f in (0.5, 0.9)]
            for group in (tuple(truth), ("a", "b", "d")):
                pool = [x for k in group for x in truth[k]]
                facts += [(group, f, round(rc.quantile(pool, f), 2)) for f in (0.5, 0.9)]
            box = rc.reconstruct({k: len(v) for k, v in truth.items()}, facts)
            for k, v in truth.items():
                for x, (low, high) in zip(v, box[k]):
                    self.assertTrue(low - 1e-6 <= x <= high + 1e-6, (trial, k, x, low, high))
            pool = sorted(x for k in ("a", "b", "d") for x in truth[k])
            for x, (low, high) in zip(pool[4:6], rc.middle_pair(box, ("a", "b", "d"), facts[-2][2])):
                self.assertTrue(low - 1e-6 <= x <= high + 1e-6, (trial, "middle pair"))

    def test_impossible_summary_is_refused(self):
        with self.assertRaises(rc.Impossible):
            rc.reconstruct({"x": 2, "y": 2}, [(("x",), 0.5, 1.0), (("y",), 0.5, 2.0), (("x", "y"), 0.5, 50.0)])


class Evidence(unittest.TestCase):
    def test_published_evidence_agrees(self):
        self.assertEqual(rc.numeric_conflicts(GOOD), [])
        self.assertEqual(GOOD["pooled_figures"]["checked"], 48)
        self.assertEqual([c["where"] for c in GOOD["claims"] if c["status"] == "conflict"], ["README.md:257"])

    def test_headline_is_the_mean_of_two_ranked_values(self):
        h = GOOD["headline"]
        self.assertEqual((h["fifth_smallest_bounds_m"], h["sixth_smallest_bounds_m"]), ([15.12, 15.16], [25.07, 25.09]))
        self.assertEqual(h["median_without_log_bounds_m"]["f9399258"], [25.3, 25.32])

    def test_bounds_are_labelled_as_bounds_on_ranks(self):
        rows = GOOD["order_statistics"]["rows"]
        self.assertEqual([w["of"] for w in rows if w["rank"] == 1], [5, 3, 2, 2])
        self.assertIn("not observed distances", GOOD["order_statistics"]["meaning"])
        self.assertNotIn("windows", GOOD)
        for w in rows:
            for filter_ in rc.PER_LOG.values():
                self.assertTrue(all(k.endswith("_bounds_m") for s in w[filter_].values() for k in s))
        self.assertIn("Conditional bounds from the published summaries, not observed distances", rc.show(GOOD))
        self.assertIn("It is not an observed distance, and the order is by size, not time.", page.render(GOOD))
        for shown in (page.render(GOOD), rc.show(GOOD)):
            for wrong in ("no window does", "midpoint of two windows", "one window at"):
                self.assertNotIn(wrong, shown)

    def test_altered_evidence_is_caught(self):
        retuned = lambda s: s["comparison"]["real"][rc.RETUNED]
        text = lambda old, new: lambda s: s.update(doc=s["doc"].replace(old, new))
        for what, edit in {
            "headline": text("**20.11 m**", "**20.31 m**"),
            "table distance": text("| 25.3 m |", "| 25.6 m |"),
            "table unit": text("| 13.1 m |", "| 13.1 km |"),
            "table rate": text("| 16.4% |", "| 6.4% |"),
            "sentence removed": text("All ten were inside it. ", ""),
            "pooled median beyond the logs": lambda s: retuned(s)["accepted_at_start"]["after"]["30"].update(median_m=26.0),
            "pooled p90 no window set can give": lambda s: retuned(s)["after"]["30"].update(p90_m=7700.0),
            "per-log rejections": lambda s: s["comparison"]["logs"][2]["retuned"].update(fixes_refused=700),
            "per-log window count": lambda s: s["comparison"]["logs"][0]["retuned"].update(windows=4),
            "checksum": lambda s: s["sources"]["logs"][2].update(sha256="0" * 64),
            "extra candidate": lambda s: s["sources"]["logs"].append({**s["sources"]["logs"][5], "log_id": "x"}),
            "method constant": lambda s: s.update(code=s["code"].replace("WARM_UP = 90.0", "WARM_UP = 60.0")),
            "pilot fraction": lambda s: s["pilot"]["real"][rc.RETUNED]["after"]["30"].update(inside_claim=0.95),
        }.items():
            with self.subTest(what):
                self.assertTrue(conflicts(edit))

    def test_no_positions_or_personal_fields(self):
        text = json.dumps(GOOD).lower()
        for word in ("latitude", "longitude", "serial", "@", "/users/"):
            self.assertNotIn(word, text)


class Rerun(unittest.TestCase):
    def test_same_result_passes_in_any_log_order(self):
        fresh = copy.deepcopy(SRC["comparison"])
        fresh["logs"].reverse()
        self.assertEqual(rc.compare(fresh, SRC["comparison"]), [])

    def test_tolerance(self):
        fresh = copy.deepcopy(SRC["comparison"])
        row = fresh["real"][rc.SHIPPED]["after"]["30"]
        row["median_m"] += 5.0
        self.assertEqual(rc.compare(fresh, SRC["comparison"]), [])
        row["median_m"] += 1.0
        self.assertEqual(len(rc.compare(fresh, SRC["comparison"])), 1)

    def test_per_log_change_is_caught_here_but_not_by_the_pinned_script(self):
        fresh = copy.deepcopy(SRC["comparison"])
        fresh["logs"][2]["retuned"].update(fixes_refused=1)
        fresh["logs"][2]["imu_samples_dropped"] = 0.5
        self.assertEqual(len(rc.compare(fresh, SRC["comparison"])), 2)
        # Run only the pinned comparison function, which needs no estimator.
        body = [n for n in ast.parse(SRC["rerun"]).body if isinstance(n, ast.FunctionDef) and n.name == "differences"]
        space = {}
        exec(compile(ast.Module(body, []), "flight_check.differences", "exec"), space)
        self.assertEqual(list(space["differences"](fresh, SRC["comparison"])), [])

    def test_preflight_opens_only_published_ids(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            (folder / "personal.ulg").write_bytes(b"private")
            wanted = next(e for e in SRC["sources"]["logs"] if e["status"] == "included")
            (folder / f"{wanted['log_id']}.ulg").write_bytes(b"not the recording")
            opened, read = [], Path.read_bytes
            Path.read_bytes = lambda self: opened.append(self.name) or read(self)
            try:
                found = dict(rc.preflight(SRC["sources"], folder))
            finally:
                Path.read_bytes = read
            self.assertNotIn("personal.ulg", opened)
            self.assertFalse(found[f"{wanted['log_id']}.ulg"])
            code, text = run("preflight", "--logs", folder)
            self.assertEqual(code, 3)
            self.assertNotIn("personal", text)


class Commands(unittest.TestCase):
    def test_verify(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "r.json"
            code, text = run("verify", "--out", out)
            self.assertEqual(code, 0, text)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8")), json.loads(json.dumps(GOOD)))
        self.assertEqual(run("verify", "--strict")[0], 1)

    def test_compare(self):
        self.assertEqual(run("compare", rc.SNAPSHOT / rc.COMPARISON)[0], 0)
        with tempfile.TemporaryDirectory() as folder:
            bad = Path(folder) / "bad.json"
            for body in ("", "[]", "{}", '{"logs": [], "logs": []}', '{"logs": NaN}'):
                bad.write_text(body)
                self.assertEqual(run("compare", bad)[0], 2, body)
            changed = copy.deepcopy(SRC["comparison"])
            changed["simulated"][rc.SIM_RETUNED]["fixes_refused"] = 1
            bad.write_text(json.dumps(changed))
            self.assertEqual(run("compare", bad)[0], 1)

    def test_altered_snapshot_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "snapshot"
            shutil.copytree(rc.SNAPSHOT, root)
            self.assertEqual(rc.check_inputs(root), 239)
            with (root / rc.DOC).open("a") as f:
                f.write(" ")
            with self.assertRaises(rc.Unusable):
                rc.check_inputs(root)
            listing = Path(folder) / "list.txt"
            listing.write_text((rc.DATA / "pinned-tree.txt").read_text().replace("100644", "100755", 1))
            with self.assertRaises(rc.Unusable):
                rc.check_inputs(listing=listing)

    def test_report_is_self_contained(self):
        html = page.render(GOOD)
        for bad in ("http://", "https://", "src=", "@import", "url(", "NaN", "None"):
            self.assertNotIn(bad, html)
        self.assertEqual(html, page.render(json.loads(json.dumps(GOOD))))
        self.assertLess(len(html), 120_000)


if __name__ == "__main__":
    unittest.main()
