import json
import runpy
from pathlib import Path
from zipfile import ZipFile

import pytest

ROOT = Path(__file__).resolve().parents[1]
audit = runpy.run_path(str(ROOT / "examples/check_sitl_releases.py"))


def test_published_release_comparisons():
    assert audit["rebuild"]() == (ROOT / "docs/sitl-releases.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("damage", ["duplicate", "incomplete", "verdict", "mission", "replay"])
def test_damaged_evidence_fails(damage):
    with ZipFile(ROOT / "docs/data/sitl-releases.zip") as archive:
        rec, replays = (json.loads(archive.read("arducopter-4.6.3/" + name + ".json"))
                        for name in ("recording", "replays"))
    row = rec["flights"][0]
    if damage == "duplicate":
        rec["flights"][-1] = row
    elif damage == "incomplete":
        row["repeats"] = 2
    elif damage == "verdict":
        row["unsafe"] = not row["unsafe"]
    elif damage == "mission":
        row["replay_sha256"] = "0" * 64
    else:
        replays.popitem()
    with pytest.raises(ValueError):
        audit["check_record"](rec, replays, "copter")


def test_benchmark_matches_recorded_inputs():
    build = runpy.run_path(str(ROOT / "examples/benchmark.py"))["build"]
    summary = json.loads((ROOT / "docs/data/million-summary.json").read_text(encoding="utf-8"))
    assert summary["runs"] == 1_000_000 and summary["blocks"] == 8000
    assert summary["controls"] == 200_000 and summary["missing_blocks"] == []
    assert sum(f["all_faults"]["unsafe"]["runs"] for f in summary["filters"].values()) == 800_000
    assert build(summary) == (ROOT / "docs/benchmark.md").read_text(encoding="utf-8")
    for bad in (dict(complete=False), dict(kind="autopilot"), dict(missing_blocks=[42]), dict(runs=999999)):
        with pytest.raises(ValueError):
            build({**summary, **bad})


def test_compact_records_match_full_archive():
    data = ROOT / "docs/data"
    compact = json.loads((data / "benchmark-autopilots.json").read_bytes())["recordings"]
    with ZipFile(data / "sitl-releases.zip") as archive:
        full = [json.loads(archive.read(name)) for name in archive.namelist() if name.endswith("/recording.json")]
    assert len(compact) == len(full) == len({r["label"] for r in compact}) == 8
    keys = set(compact[0])
    assert {"flights", "seeds", "repeats", "source_sha256"} <= keys
    assert sorted(compact, key=lambda r: r["label"]) == [
        {k: r[k] for k in keys} for r in sorted(full, key=lambda r: r["label"])]


def test_position_loss_timing():
    cell = runpy.run_path(str(ROOT / "examples/benchmark.py"))["cell"]
    rows = [dict(status="flown", unsafe=False, position_lost_after_s=t, repeats=3,
                 repeats_unsafe=0) for t in (None, 10, 150, 151)]
    assert cell(rows) == "0/4 unsafe, position lost on 2/4 after 80 s, position lost after the window on 1/4"
