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
