"""Slow integration test. Kill only the new session we created, including its workers."""
import json
import os
import signal
import subprocess
import sys
import time

import pytest

from deadreckon.bench.campaign import finished
from deadreckon.bench.campaign_report import results_hash, wall_coverage


@pytest.mark.skipif(os.name != "posix" or os.getenv("DEADRECKON_RESUME") != "1",
                    reason="opt in to a real process-group interruption and 2,500 navigation runs")
def test_resume_after_process_death(tmp_path):
    def command(folder):
        return [sys.executable, "-m", "deadreckon.bench.cli", "campaign", "run",
                "--out", str(folder), "--runs", "1250", "--workers", "2"]

    partial, whole = tmp_path / "stopped", tmp_path / "whole"
    ledger = partial / "blocks.jsonl"
    p = subprocess.Popen(command(partial), start_new_session=True)
    try:
        until = time.monotonic() + 300
        while time.monotonic() < until:
            assert p.poll() is None, "runner ended before interruption"
            if ledger.is_file() and ledger.read_bytes().count(b"\n") >= 2:
                break
            time.sleep(0.1)
        else:
            pytest.fail("no checkpoint after five minutes")
    finally:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
        p.wait(timeout=30)
    before = {r["block"]: r for r in finished(partial)}
    assert 0 < len(before) < 10
    for dest in partial, whole:
        subprocess.run(command(dest), check=True, timeout=1800)
    resumed = finished(partial)
    assert len(resumed) == 10
    assert results_hash(resumed) == results_hash(finished(whole))
    assert {r["block"]: r for r in resumed if r["block"] in before} == before
    m = json.loads((partial / "campaign.json").read_text(encoding="utf-8"))
    assert m["state"] == "complete"
    assert m["sessions"][0]["state"] == "interrupted"
    coverage = wall_coverage(m["sessions"], len(resumed))
    assert coverage["status"] == "lower_bound"
    assert 10 - len(before) <= coverage["checkpoint_blocks"] <= 10
    control = json.loads((whole / "campaign.json").read_text(encoding="utf-8"))
    assert wall_coverage(control["sessions"], 10) == {"checkpoint_blocks": 10, "status": "complete"}
    print(f"Interrupted at {len(before)} blocks, verified {len(resumed)} blocks, SHA-256 {results_hash(resumed)}")
