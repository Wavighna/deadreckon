import csv
import runpy
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
audit = runpy.run_path(str(ROOT / "examples/axis_audit.py"))


def test_pairing_uses_seed_within_each_slot():
    row = dict(block=0, filter="sample", unsafe="0001101000",
               unsafe_at_s=[None, None, None, 3, 4, None, 6, None, None, None],
               vertical_at_s=[None, 1, 2, None, 4, None, None, None, None, None])
    r = audit["counts"](row, 2)
    assert [r["paired_"+k] for k in ("pass", "horizontal_only", "vertical_only", "both")] == [1, 1, 1, 1]
    row["unsafe_at_s"][3] = None
    with pytest.raises(ValueError, match="inconsistent"):
        audit["counts"](row, 2)
    row["vertical_at_s"].pop()
    with pytest.raises(ValueError, match="incomplete"):
        audit["counts"](row, 2)


def test_snapshot_counts_and_missing_blocks(capsys):
    with (ROOT / "docs/data/axis-5200.csv").open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 5200
    audit["report"](rows)
    assert "paired 90853 37864 3711 70016" in capsys.readouterr().out
    assert sum(int(r["paired_vertical_only"]) for r in rows) == 5998
    with pytest.raises(ValueError, match="contiguous"):
        audit["report"](rows[1:])
    rows[0]["paired_vertical_only"] = "0"
    with pytest.raises(ValueError, match="denominators"):
        audit["report"](rows)
