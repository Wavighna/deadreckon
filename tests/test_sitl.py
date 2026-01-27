import copy
import json
import os
from pathlib import Path

import numpy as np
import pytest

from deadreckon.ardupilot.sitl import SimulationFailed
from deadreckon.sitl import logs, run
from deadreckon.sitl.report import render


def sample(loss=True):
    t = np.arange(0, 50, 0.1)
    pos = np.tile([0.0, 0.0, -30.0], (len(t), 1))
    ok = ~((t >= 15) & (t < 27)) if loss else np.ones(t.size, bool)
    return dict(window=[15.0, 27.0], gps=(t, ok), truth=(t, pos), valid=np.ones(t.size, bool),
                estimate=(t, pos.copy()), failsafe=np.array([]), uncertainty=(t, t * 0 + 1),
                uncertainty_label="test uncertainty")


def test_timeline_and_unavailable():
    data = sample()
    t, p = data["estimate"]
    p[t >= 17, 0] += 55
    data["valid"][(t >= 20) & (t <= 22)] = False
    data["failsafe"] = np.array([21.5])
    result = logs.summarize(data, True)
    assert result["breach_s"] == 2 and result["failsafe_s"] == 6.5
    assert result["max_horizontal_m"] == 55 and result["observed_loss_s"] == 12
    i = result["series"]["t"].index(6)
    assert result["series"]["estimate_ned_m"][i] is None
    assert 2 <= result["unavailable_s"] <= 2.4
    p[:, 0] = 0
    p[(t >= 20) & (t <= 22), 0] = 150
    result = logs.summarize(data, True)
    assert result["max_horizontal_m"] == 0 and result["breach_s"] is None


def test_control_and_corrupt_gps():
    assert logs.summarize(sample(False), False)["observed_loss_s"] == 0
    with pytest.raises(SimulationFailed, match="control"):
        logs.summarize(sample(), False)
    with pytest.raises(SimulationFailed, match="observed"):
        logs.summarize(sample(False), True)
    for defect in ("timestamps", "truncated", "gap", "double", "short", "early", "preexisting", "descent"):
        d = sample()
        t, ok = d["gps"]
        if defect == "timestamps":
            t[7] = float("nan")
        if defect == "truncated":
            d["gps"] = t[:265], ok[:265]
        if defect == "gap":
            d["gps"] = t[::10], ok[::10]
        if defect == "double":
            ok[170] = True
        if defect == "short":
            ok[180:] = True
        if defect == "early":
            d["valid"][:145] = False
        if defect == "preexisting":
            d["failsafe"] = np.array([12.0])
        if defect == "descent":
            d["truth"][1][:, 2] = -22
        with pytest.raises(SimulationFailed):
            logs.summarize(d, True)


def test_public_replay_check():
    build = dict(autopilot="PX4", source="test-pin", version="1.17.0")
    old = dict(schema=run.SCHEMA, mission=run.PLAN, wall_s=44, start_utc="2026-01-01", stack="px4",
               speedup=3, platform="test", package="test",
               flights=[dict(trial=1, log="</script><script>alert(1)</script>", log_sha256="0"*64,
                             build=build, **logs.summarize(sample(fault), fault)) for fault in (False, True)])
    fresh = copy.deepcopy(old)
    fresh["flights"][0]["max_horizontal_m"] += 1
    assert not any(r["different"] for r in run.compare(old, fresh))
    fresh["flights"][1]["failsafe_s"] = 5
    assert run.compare(old, fresh)[1]["different"] == ["failsafe_s"]
    fresh["flights"][1]["build"]["source"] = "other"
    with pytest.raises(ValueError, match="different autopilot"):
        run.compare(old, fresh)
    page = render(old)
    assert "<script>alert(1)" not in page
    assert "Content-Security-Policy" in page
    assert "2 simulated hover flights" in page


def test_refuse_invalid_inputs_and_nonempty_directories(tmp_path):
    (tmp_path / "keep").write_text("existing")
    with pytest.raises(ValueError, match="empty"):
        run.experiment("copter", None, 1, 3, tmp_path)
    assert (tmp_path / "keep").read_text() == "existing"
    with pytest.raises(ValueError, match="PX4"):
        run.experiment("both", None, 1, 3, tmp_path)
    with pytest.raises(ValueError):
        run.experiment("copter", None, 1, float("nan"), tmp_path)


@pytest.mark.skipif(not os.environ.get("DEADRECKON_PX4_BUILD"), reason="needs both real simulator builds")
def test_paired_simulators(tmp_path):
    from deadreckon.bench.cli import main

    out = tmp_path / "trial"
    assert main(["sitl", "--px4-build", os.environ["DEADRECKON_PX4_BUILD"], "--out", str(out)]) == 0
    data = json.loads((out / "hover.json").read_text())
    assert [(f["build"]["autopilot"], f["case"]) for f in data["flights"]] == [
        (system, case) for system in ("ArduCopter", "PX4") for case in ("control", "gps_loss")]
    for flight in data["flights"]:
        assert (out / flight["log"]).stat().st_size > 10000
        assert flight["observed_loss_s"] == pytest.approx(
            12 if flight["case"] == "gps_loss" else 0, abs=1.5)
    assert (out / "hover.html").is_file()
