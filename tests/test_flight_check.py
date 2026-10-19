"""Exercise the archived comparison without distributing location-bearing logs."""
import copy
import json
from pathlib import Path
import runpy

import pytest

ROOT = Path(__file__).resolve().parents[1]
differences = runpy.run_path(str(ROOT / "examples/flight_check.py"))["differences"]
reference = json.loads((ROOT / "docs/data/flight-comparison.json").read_bytes())


@pytest.mark.parametrize("mode", ["retuned", "as_shipped"])
@pytest.mark.parametrize("value", [float("nan"), float("inf"), None, -10.0])
def test_pooled_match_cannot_hide_one_recording(mode, value):
    fresh = copy.deepcopy(reference)
    fresh["logs"][1][mode]["after"]["30"]["median_m"] = value
    assert list(differences(fresh, reference)) == [f"log 2 {mode} after 30 median_m"]


def test_precision_and_recording_identity():
    fresh = copy.deepcopy(reference)
    fresh["logs"][0]["retuned"]["after"]["30"]["median_m"] += 0.01
    assert not list(differences(fresh, reference))
    fresh["logs"].reverse()
    assert list(differences(fresh, reference)) == ["recording IDs or order"]


def test_session_and_subset_counts():
    fresh = copy.deepcopy(reference)
    fresh["simulated_seeds"].pop()
    fresh["settings"]["ARW"] *= 2
    fresh["logs"][2]["imu_samples_dropped"] += 0.01
    fresh["real"]["as shipped"]["accepted_at_start"]["windows_per_log"][0] += 1
    del fresh["logs"][0]["retuned"]["after"]["30"]
    assert list(differences(fresh, reference)) == [
        "settings", "simulated_seeds", "real as shipped accepted_at_start windows_per_log",
        "log 1 retuned after fields",
        "log 3 imu_samples_dropped"]
