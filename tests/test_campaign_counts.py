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
