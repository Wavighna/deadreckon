import json
import runpy
import shutil
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
render = runpy.run_path(str(ROOT / "examples/practice_board.py"))["render"]


def test_published_board():
    assert render(ROOT) == (ROOT / "docs/practice.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("bad", ["pair", "missing", "duplicate"])
def test_unmatched_evidence_is_rejected(tmp_path, bad):
    shutil.copytree(ROOT / "results", tmp_path / "results")
    for name in ("hover.json", "hover-repeat.json"):
        dest = tmp_path / "docs/data" / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "docs/data" / name, dest)
    if bad == "pair":
        dest = tmp_path / "results/open_sky_0-99.json"
        data = json.loads(dest.read_text())
        data[1]["replay_sha256"].reverse()
    else:
        data = json.loads(dest.read_text())
        if bad == "missing":
            data["flights"].pop()
        else:
            data["flights"][0]["log_sha256"] = data["flights"][1]["log_sha256"]
    dest.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        render(tmp_path)
