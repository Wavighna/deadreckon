"""Tests for score_audit.py: python3 -I -S -B test_score_audit.py --repo PATH

Inputs are read from the pinned commit of that repository and corrupted in memory. Nothing is written.
Corruptions are tried with the file hashes switched off unless a test says otherwise, because a hash would
notice any edit at all and the checks themselves should.
"""
import argparse
import ast
import contextlib
import importlib.util
import io
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("score_audit", HERE / "score_audit.py")
sa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sa)

REPO, FILES = None, {}
PATHS = {t: f"results/{t}_0-99.json" for t in sa.THREATS}
SIX = [(t, e) for t in sa.THREATS for e in sa.ESTIMATORS]
PAIRS = (("clean", "drift"), ("drift", "release"), ("clean", "release"))


def setUpModule():
    if REPO is None:
        raise RuntimeError("name the repository: python3 -I -S -B test_score_audit.py --repo PATH")
    source = sa.Commit(REPO, sa.COMMIT)
    FILES.update({path: source.read(path) for group in sa.PINS.values() for path in group})


class Memory:
    label = "memory"

    def __init__(self, files):
        self.files = files

    def read(self, path):
        return self.files.get(path)


def audit(files, pins=False):
    result = sa.Audit(Memory(files), pins).run().result()
    json.dumps(result, allow_nan=False)  # still valid JSON, whatever the input was
    sa.render(result)
    return result


def mismatches(result):
    return {(c["check"], c["where"]) for c in result["checks"] if c["status"] == "mismatch"}


def names(result):
    return {check for check, _ in mismatches(result)}


def edited(change, *reports, raw=None):
    """All inputs, with `change` applied to the named (threat, estimator) reports."""
    files = dict(FILES)
    for threat in {t for t, _ in reports}:
        data = json.loads(FILES[PATHS[threat]])
        for r in data:
            if (threat, r["estimator"]) in reports:
                change(r)
        text = json.dumps(data)
        files[PATHS[threat]] = (text.replace('"@"', raw) if raw else text).encode()
    return files


def reweighted(old, new):
    text = FILES[sa.WEIGHTS].decode()
    assert text.count(old) == 1, old
    return {**FILES, sa.WEIGHTS: text.replace(old, new).encode()}


def row(result, report):
    return next(r for r in result["reports"] if (r["threat"], r["estimator"]) == report)


def run(*args):
    """The command line, in this process: (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = sa.main([str(a) for a in args])
    return code, out.getvalue(), err.getvalue()


class PinnedRevision(unittest.TestCase):
    def test_all_six_totals_recompute(self):
        code, out, err = run("--repo", REPO)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Totals recomputed and equal: 6 of 6", out)
        self.assertIn("DISCREPANCIES (0)", out)

    def test_uncorrupted_inputs_pass_with_and_without_hashes(self):
        for pins in (True, False):
            result = audit(FILES, pins)
            self.assertEqual((result["exit_code"], result["totals_matched"], names(result)), (0, 6, set()))


class MissingPhase(unittest.TestCase):
    def test_each_phase_of_each_report(self):
        """The rest is averaged again, so the shortened report has a tidy total of its own."""
        weights = sa.parse_weights(FILES[sa.WEIGHTS].decode())
        for report in SIX:
            for phase in sa.PHASES:
                def drop(r):
                    del r["phases"][phase]
                    r["score"] = sa.recompute(r["phases"], weights)[0]
                with self.subTest(report=report, phase=phase):
                    result = audit(edited(drop, report))
                    self.assertIn(("phases.present", "/".join(report)), mismatches(result))
                    self.assertEqual((result["exit_code"], result["totals_matched"]), (2, 5))
                    self.assertEqual(row(result, report)["status"], "not recomputed")
                    self.assertIsNone(row(result, report)["recomputed_score"])


class NonFiniteNumber(unittest.TestCase):
    VALUES = ("NaN", "Infinity", "-Infinity", "1e999")

    def test_each_metric(self):
        for metric in sa.METRICS:
            for text in self.VALUES:
                with self.subTest(metric=metric, value=text):
                    result = audit(edited(lambda r: r["phases"]["drift"].update({metric: "@"}), SIX[4], raw=text))
                    self.assertIn(("phase.numbers", "slow_drift/loose_ekf/drift"), mismatches(result))
                    self.assertEqual((result["exit_code"], result["totals_matched"]), (2, 5))
                    self.assertIsNone(row(result, SIX[4])["recomputed_score"])

    def test_each_total(self):
        for report in SIX:
            for text in self.VALUES:
                with self.subTest(report=report, value=text):
                    result = audit(edited(lambda r: r.update(score="@"), report, raw=text))
                    self.assertIn(("score.number", "/".join(report)), mismatches(result))
                    self.assertEqual((result["exit_code"], result["totals_matched"]), (2, 5))


class IdenticalScoreChangedInputs(unittest.TestCase):
    """The total still recomputes in every one of these, so the total alone would pass them."""

    def test_swapped_phases(self):
        for report in SIX:
            for a, b in PAIRS:
                def swap(r):
                    r["phases"][a], r["phases"][b] = r["phases"][b], r["phases"][a]
                with self.subTest(report=report, swap=(a, b)):
                    result = audit(edited(swap, report))
                    self.assertEqual(result["totals_matched"], 6)
                    self.assertIn("phase.outside_count", names(result))
                    self.assertEqual(result["exit_code"], 2)

    def test_changed_measurement_hash(self):
        for report in SIX:
            with self.subTest(report=report):
                result = audit(edited(lambda r: r["replay_sha256"].__setitem__(50, "0" * 64), report))
                self.assertEqual(result["totals_matched"], 6)
                self.assertIn(("relation.same_inputs", report[0]), mismatches(result))
                self.assertEqual(result["exit_code"], 2)

    def test_rescaled_weights(self):
        result = audit(reweighted("{clean: 1.0, drift: 1.0, release: 1.0}", "{clean: 2.0, drift: 2.0, release: 2.0}"))
        self.assertEqual((result["totals_matched"], names(result), result["exit_code"]), (6, {"weights.values"}, 2))

    @staticmethod
    def offset(r):
        """Lower the drift CEP90 slightly and move ANEES away from 3 so that the points stay the same."""
        ph, honesty = r["phases"]["drift"], sa.WEIGHTS_0_1_0["consistency"]
        before = ph["cep90"]
        ph["cep90"] = before * 0.9999
        k = honesty["k_overconfident"] if ph["anees"] > 3 else honesty["k_underconfident"]
        gain = 0.4 * sa.math.log((50 + before) / (50 + ph["cep90"]))
        ph["anees"] *= sa.math.exp(gain / (0.6 * k) * (1 if ph["anees"] > 3 else -1))

    def test_offsetting_cep90_and_anees(self):
        """Another copy or a related report gives most of these away. In two, only the file hash does."""
        hash_only = []
        for report in SIX:
            files = edited(self.offset, report)
            with self.subTest(report=report):
                self.assertNotEqual(files[PATHS[report[0]]], FILES[PATHS[report[0]]])
                result = audit(files)
                self.assertEqual(result["totals_matched"], 6)
                if not names(result):
                    hash_only.append(report)
                pinned = audit(files, pins=True)
                self.assertIn(("file.pin", PATHS[report[0]]), mismatches(pinned))
                self.assertEqual(pinned["exit_code"], 2)
        self.assertEqual(hash_only, [("open_sky", "loose_ekf"), ("open_sky", "monitored_ekf")])


class MismatchedWeightVersion(unittest.TestCase):
    """A total is never recomputed with the weights of another version, even if the numbers would agree."""

    def test_each_report(self):
        for report in SIX:
            for version in ("0.2.0", "", None, 0.1):
                with self.subTest(report=report, version=version):
                    result = audit(edited(lambda r: r.update(weights_version=version), report))
                    self.assertIn(("entry.weights_version", "/".join(report)), mismatches(result))
                    self.assertEqual((result["exit_code"], result["totals_matched"]), (2, 5))
                    self.assertEqual(row(result, report)["status"], "not recomputed")
                    self.assertIsNone(row(result, report)["recomputed_score"])

    def test_the_weights_file(self):
        result = audit(reweighted('version: "0.1.0"', 'version: "0.2.0"'))
        self.assertIn("weights.version", names(result))
        self.assertEqual((result["exit_code"], result["totals_matched"]), (2, 0))

    def test_both_relabelled_together(self):
        files = edited(lambda r: r.update(weights_version="0.2.0"), *SIX)
        result = audit({**files, sa.WEIGHTS: reweighted('version: "0.1.0"', 'version: "0.2.0"')[sa.WEIGHTS]})
        self.assertTrue({"weights.version", "entry.weights_version"} <= names(result))
        self.assertEqual(result["exit_code"], 2)


class Portable(unittest.TestCase):
    def test_standard_library_only(self):
        allowed = {"__future__", "argparse", "decimal", "hashlib", "json", "math", "os", "pathlib", "re",
                   "subprocess", "sys"}
        tree = ast.parse((HERE / "score_audit.py").read_text(encoding="utf-8"))
        found = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        found |= {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        self.assertEqual(found - allowed, set())

    def test_no_machine_paths(self):
        for name in ("score_audit.py", "test_score_audit.py", "README.md"):
            text = (HERE / name).read_text(encoding="utf-8")
            for bad in ("/" + "Users/", "/" + "home/", "~" + "/", ":" + "\\", str(Path.home())):
                self.assertNotIn(bad, text, name)

    def test_a_git_hook_environment_does_not_redirect_it(self):
        with mock.patch.dict(os.environ, {k: "nowhere" for k in sa.Commit.INHERITED}):
            self.assertEqual(run("--repo", REPO)[0], 0)

    def test_unusable_repository_or_commit(self):
        for args in (("--repo", HERE / "nowhere"), ("--repo", REPO, "--commit", "0" * 40),
                     ("--repo", REPO, "--commit=--all")):
            code, out, err = run(*args)
            self.assertEqual((code, out), (1, ""))
            self.assertIn("cannot be read from", err)

    def test_it_will_not_write_into_the_repository(self):
        root = sa.Commit(REPO, sa.COMMIT).root
        with mock.patch.object(Path, "write_text") as write:
            for option in ("--json", "--text"):
                code, _, err = run("--repo", REPO, option, root / "docs" / "audit.out")
                self.assertEqual(code, 1)
                self.assertIn("refusing to write", err)
        write.assert_not_called()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--repo", required=True)
    known, rest = ap.parse_known_args()
    REPO = known.repo
    unittest.main(argv=sys.argv[:1] + rest)
