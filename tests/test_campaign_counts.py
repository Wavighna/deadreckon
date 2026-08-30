import hashlib
import json
from pathlib import Path
import runpy

import pytest


tool = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tools/check_campaign.py"))


def test_streamed_campaign_counts_and_tampering(tmp_path):
    common = dict(kind="navigation-only", name="test", code_sha256="sample")
    manifest = dict(common, format=2, state="complete", committed_blocks=2, target_blocks=2,
                    seeds_per_block=1, faults_per_seed=1)
    (tmp_path / "campaign.json").write_text(json.dumps(manifest))
    ledger = tmp_path / "blocks.jsonl"
    rows = [dict(block=i, unsafe="00", misled="00", unsafe_at_s=[None, None],
                 vertical_at_s=[None, 12.0], replay_sha256=["a", "b"]) for i in range(2)]
    digest = hashlib.sha256(b"".join(tool["encode"](r) for r in rows)).hexdigest()
    summary = dict(common, complete=True, blocks=2, runs=4, controls=2, unsafe=0, unsafe_controls=0,
                   misled=0, missing_blocks=[], blocks_sha256=digest)
    path = tmp_path / "summary.json"
    path.write_text(json.dumps(summary))

    def line(row):
        r = dict(row, cpu_s=1, wall_s=2)
        return json.dumps(dict(r, row_sha256=hashlib.sha256(tool["encode"](r)).hexdigest())) + "\n"

    text = line(rows[1]) + line(rows[0])
    ledger.write_text(text)
    assert tool["verify"](tmp_path, path)["paired_vertical_only"] == 2
    for bad, message in [(text[:-1], "torn"), (text + text, "duplicate"), (line(rows[1]), "coverage"),
                         (text.replace("12.0", "13.0"), "checksum"),
                         (line(rows[0]) + line(dict(rows[1], vertical_at_s=[None, None])), "fingerprint")]:
        ledger.write_text(bad)
        with pytest.raises(ValueError, match=message):
            tool["verify"](tmp_path, path)


def test_scalar_receipts(tmp_path):
    path = Path(__file__).resolve().parents[1] / "docs/data/million-replayed.json"
    report = json.loads(path.read_bytes())
    summary = json.loads(path.with_name("million-summary.json").read_bytes())
    with pytest.raises(ValueError, match="fingerprint"):
        tool["replay_index"](path, dict(summary, code_sha256="other"), 125)
    index = tool["replay_index"](path, summary, 125)
    assert sum(map(len, index.values())) == 400
    assert report["failures_replayed"] == 300 and report["safe_runs_replayed"] == 100
    rows = report["runs"]
    rows[1] = rows[0]
    bad = tmp_path / "duplicate.json"
    bad.write_text(json.dumps(report))
    with pytest.raises(ValueError, match="duplicate"):
        tool["replay_index"](bad, summary, 125)


def test_replay_must_match_ledger():
    row = dict(block=2, filter="f", scenarios=["clean"], replay_sha256=["abc"], unsafe="1", misled="0",
               worst_before_m=[1], worst_during_m=[60], worst_after_m=[30])
    item = dict(block=2, run=0, filter="f", scenario="clean", seed="test/2/0", replay_sha256="abc",
                agrees=True, mismatches=[], hash_matches=True, unsafe=[True, True],
                misled=[False, False], worst_m=[60, 60.5])
    check = tool["check_replay"]
    check(item, row, 0, "test", 1)
    for change in (dict(seed="wrong"), dict(misled=[False, True]), dict(hash_matches=False),
                   dict(replay_sha256="changed"), dict(worst_m=[60, 61]), dict(mismatches=["nees"])):
        with pytest.raises(ValueError, match="replay differs"):
            check(dict(item, **change), row, 0, "test", 1)
