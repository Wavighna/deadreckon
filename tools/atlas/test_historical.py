"""Run with python3 tools/atlas/test_historical.py."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import check_historical as check


class Historical(unittest.TestCase):
    def setUp(self):
        self.row = dict(block=4, filter="a", scenarios=["clean", "fault"],
                        unsafe="0" * 25 + "1" * 25, misled="0" * 50,
                        replay_sha256=[str(i) for i in range(50)])
        self.old = dict(filter="a", seed="deadreckon-1/4/3", scenario="fault",
                        unsafe=[True, True], misled=[False, False], replay_sha256="28")
        self.new = dict(self.old, scenario="clean", unsafe=[False, False],
                        replay_sha256="3", block=4, run=3)

    def run_cli(self, damage=None):
        # Pin the synthetic fixture to exercise the join even for internally inconsistent inputs.
        with TemporaryDirectory() as tmp:
            paths = [Path(tmp) / str(i) for i in range(3)]
            records = [dict(runs=[self.old], hashes_checked=0), dict(runs=[self.new], hashes_checked=1), self.row]
            for path, record in zip(paths, records):
                path.write_text(json.dumps(record))
            pins = [hashlib.sha256(p.read_bytes()).hexdigest() for p in paths]
            if damage is not None:
                paths[damage].write_bytes(paths[damage].read_bytes() + b" ")
            out, err = io.StringIO(), io.StringIO()
            with patch.multiple(check, V1=pins[0], V2=pins[1], LEDGER=pins[2]), redirect_stdout(out), redirect_stderr(err):
                code = check.main(list(map(str, paths)))
            return code, json.loads(out.getvalue()) if out.getvalue() else None, err.getvalue()

    def test_same_seed_different_cases(self):
        code, data, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(data["overlap"], dict(seeds=1, filter_scenario_seed=0, measurement_hashes=0))
        self.assertEqual(data["samples"]["v1"], dict(published=1, original_hashes_checked=0, matched_v2_ledger=1))

    def test_shared_case(self):
        self.new = dict(self.old, block=4, run=28)
        code, data, _ = self.run_cli()
        self.assertEqual(code, 0)
        self.assertEqual(set(data["overlap"].values()), {1})

    def test_each_archive_and_ledger_are_pinned(self):
        for damaged in range(3):
            with self.subTest(damaged):
                code, data, error = self.run_cli(damaged)
                self.assertEqual((code, data), (1, None))
                self.assertIn("checksum mismatch", error)

    def test_wrong_case_or_flag_is_identified(self):
        self.old.update(filter="b", unsafe=[True, False], misled=[False, 0], replay_sha256="3")
        self.new["run"] = 28
        code, data, _ = self.run_cli()
        self.assertEqual(code, 1)
        errors = {item["archive"]: set(item["fields"]) for item in data["mismatches"]}
        self.assertEqual(errors, {"v1": {"filter", "unsafe", "misled", "replay_sha256"}, "v2": {"block/run"}})

    def test_reject_missing_or_ambiguous_join(self):
        for scenarios in (["clean", "other"], ["fault", "fault"]):
            self.row["scenarios"] = scenarios
            self.assertEqual(self.run_cli()[0], 1)
        self.row["block"] = 3
        code, data, error = self.run_cli()
        self.assertEqual((code, data), (1, None))
        self.assertIn("absent ledger block", error)


if __name__ == "__main__":
    unittest.main()
