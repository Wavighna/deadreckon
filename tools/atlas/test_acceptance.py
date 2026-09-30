"""Run with python3 tools/atlas/test_acceptance.py."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import check_acceptance as check


class Evidence(unittest.TestCase):
    def test_replacement_and_torn_writes(self):
        def line(kind):
            return check.encode(dict(event=kind, case="a")) + b"\n"
        done = line("started") + line("finished")
        self.assertEqual(list(check.completed(done, {"a"})), ["a"])
        self.assertEqual(check.completed(done + line("started") + line("stopped"), {"a"}), {})
        self.assertEqual(check.completed(done + done, {"a"}), check.completed(done, {"a"}))
        for damaged in (done[:-1], done + line("finished"), line("unknown")):
            with self.assertRaises(ValueError):
                check.completed(damaged, {"a"})
        with self.assertRaises(ValueError):
            check.completed(done, {"b"})

    def test_only_documentation_may_differ(self):
        a = dict(replays=[{"command": "test"}], notes=["old"])
        check.compare_atlases(a, dict(a, notes=["new"], not_checked=["caveat"]))
        with self.assertRaises(ValueError):
            check.compare_atlases(a, dict(a, replays=[]))

    def setUp(self):
        values = dict.fromkeys(check.MEASURES, 1.0)
        values.update(unsafe=False, misled=False, false_alarm=False, detection="none",
                      latency_s=None, replay_sha256="abc")
        self.row = {k: [v] for k, v in values.items()}
        self.row.update(unsafe="0", misled="0", false_alarm="0", detection="0")
        self.flight = dict(samples=2250, run=0, window_agrees=True, recorded=values,
                           command=values.copy(), recomputed=values.copy())

    def test_metrics_and_verdicts(self):
        check.check_flight(self.flight, self.row, 0)
        for key, value in (("nees", 1.002), ("unsafe", 0), ("unsafe_at_s", 1.21),
                           ("latency_s", 0), ("replay_sha256", "other"), ("end_m", 1.51)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                altered = dict(self.flight["recomputed"], **{key: value})
                check.check_flight(dict(self.flight, recomputed=altered), self.row, 0)

    def test_full_synthetic_journal_then_partial_and_corrupt(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            folder = root / "receipts"
            folder.mkdir()
            atlas, ledger = root / "atlas.json", root / "blocks.jsonl"
            cases = [dict(block=b, slot=0, index=0, estimator="f", seed=str(b), scenario="clean")
                     for b in range(400)]
            ledger.write_bytes(b"".join(check.encode(dict(self.row, block=b)) + b"\n" for b in range(400)))
            digest = check.sha(ledger.read_bytes())
            atlas.write_bytes(check.encode(dict(inputs={"blocks.jsonl": digest}, code_sha256="code",
                                                 replays=[dict(c, command="replay") for c in cases])))
            anchor = check.sha(atlas.read_bytes())
            bindings = {"blocks.jsonl SHA-256": digest, "atlas.json SHA-256": anchor, "deadreckon tree": check.TREE}
            events = []
            for b, case in enumerate(cases):
                name = f"{b}-0-0"
                receipt = dict(format=1, case=dict(case, id=name, run=0), process=dict(exit=0),
                               error=None, problems=[], bound_to=bindings, flights={"control": self.flight},
                               outcome="agrees", arguments=["replay"], said=dict(code_sha256="code"))
                receipt["sha256"] = check.sha(check.encode(receipt))
                (folder / f"{b:04d}-0-00.json").write_bytes(check.encode(receipt))
                events.append(check.encode(dict(event="finished", case=name, outcome="agrees",
                                                receipt_sha256=receipt["sha256"])) + b"\n")
            with patch.object(check, "PUBLIC", anchor):
                journal = root / "journal.jsonl"
                journal.write_bytes(b"".join(events))
                self.assertEqual(check.audit(atlas, atlas, ledger, root)["verified"], 400)
                journal.write_bytes(b"".join(events[:-1]))
                self.assertEqual(check.audit(atlas, atlas, ledger, root)["pending"], ["399-0-0"])
                ledger.write_bytes(ledger.read_bytes() + b'{"block":900}\n')
                with self.assertRaisesRegex(ValueError, "ledger digest"):
                    check.audit(atlas, atlas, ledger, root)

    def test_a_fresh_digest_does_not_hide_a_changed_control(self):
        name = "4-0-0"
        case = dict(block=4, slot=0, index=0, estimator="f", seed="s", scenario="control")
        entry = dict(case, command='replay "$CAMPAIGN"')
        receipt = dict(format=1, case=dict(case, id=name, run=0), process=dict(exit=0),
                       error=None, problems=[], bound_to={}, flights={"control": self.flight},
                       outcome="agrees", arguments=["replay", "$CAMPAIGN"])
        def verify():
            digest = check.sha(check.encode(receipt))
            event = dict(case=name, outcome="agrees", receipt_sha256=digest)
            check.check_receipt(dict(receipt, sha256=digest), entry, self.row, event, {})
        verify()
        self.flight["command"]["unsafe"] = True
        with self.assertRaisesRegex(ValueError, "unsafe"):
            verify()
        receipt["flights"].clear()
        with self.assertRaisesRegex(ValueError, "missing"):
            verify()


if __name__ == "__main__":
    unittest.main()
