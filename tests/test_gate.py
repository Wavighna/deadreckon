import copy
import json

import numpy as np
import pytest

from deadreckon.bench import gate
from deadreckon.bench.cli import main
from deadreckon.bench.seal import EstimatorFailed, Trail
from deadreckon.env import simulate

SEEDS = ("1", "2", "3")


def pretend(offset=0.0, alarm_at=None, crash=()):
    """An estimator that knows the truth, plus `offset` metres north while the fault is on."""
    def fly_all(logs):
        _, truth = simulate(CASE[0], SEEDS)
        for i in range(len(logs)):
            if i in crash:
                yield EstimatorFailed("boom")
                continue
            t = (np.arange(2250) + 1) * 0.2
            p = truth.p[10::10, i].copy()
            p[(t > 200) & (t < 210), 0] += offset
            flags = np.where(t >= alarm_at, 3, 0) if alarm_at else np.zeros(2250, int)
            yield Trail(t, p, np.tile([1.0, 0, 0, 0], (2250, 1)), np.tile(np.eye(3) * 25, (2250, 1, 1)), flags)
    return fly_all


CASE = ["slow_drift"]


def record(label="x", **kw):
    return gate.recording(label, label, None, CASE, SEEDS, 50.0, pretend(**kw))


def test_judge_measures_the_true_error():
    rec, replays = record(offset=80.0)
    r = rec["flights"][0]
    assert r["unsafe"] and r["unsafe_at_s"] == pytest.approx(200.2) and r["worst_m"] == pytest.approx(80, abs=0.01)
    assert r["worst_before_m"] < 0.01 and r["end_m"] < 0.01 and len(replays) == 3
    assert not record(offset=49.0)[0]["flights"][0]["unsafe"] and not record(offset=49.0)[1]


def test_detection_and_false_alarms():
    late, early = record(alarm_at=180)[0]["flights"][0], record(alarm_at=20)[0]["flights"][0]
    assert late["detection"] == "detected" and late["latency_s"] > 0 and not late["false_alarm"]
    assert early["detection"] == "alarmed_before_onset" and early["false_alarm"]


def test_new_and_fixed_failures_are_named():
    good, bad = record("good")[0], record("bad", offset=80)[0]
    worse, better = gate.compare(good, bad), gate.compare(bad, good)
    assert worse["overall"]["introduced"] == [f"slow_drift#{s}" for s in SEEDS] and not worse["overall"]["fixed"]
    assert better["overall"]["fixed"] == worse["overall"]["introduced"] and not better["overall"]["introduced"]
    assert worse["overall"]["unsafe_change"]["mean"] == 1 and worse["overall"]["unsafe_change"]["p_mcnemar"] == 0.25


def test_a_crash_is_a_failure():
    c = gate.compare(record()[0], record(crash={1})[0])
    assert c["overall"]["introduced"] == ["slow_drift#2"] and c["overall"]["candidate"]["crashed"] == 1


def test_only_like_is_compared_with_like():
    a = record()[0]
    for change in ({"sim_version": "0"}, {"limit_m": 10.0}, {"kind": "autopilot"}, {"flights": a["flights"][:2]}):
        with pytest.raises(ValueError):
            gate.compare(a, {**a, **change})
    b = copy.deepcopy(a)
    b["flights"][0]["replay_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="different measurements"):
        gate.compare(a, b)


def test_mcnemar_exact():
    assert gate.mcnemar(0, 0) == 1 and gate.mcnemar(3, 3) == 1
    assert gate.mcnemar(0, 6) == pytest.approx(2 / 64) and gate.mcnemar(10, 1) == pytest.approx(2 * 12 / 2048)


def test_report_is_offline_and_escapes_names():
    old, new = record("<b>old")[0], record("new", offset=80)
    page = gate.render(gate.compare(old, new[0]), old, new[0], {}, new[1])
    assert "<b>old" not in page and "http-equiv" in page and "3 flights that used to be safe now fail" in page


def test_command_line_fails_on_a_new_unsafe_flight(tmp_path, capsys):
    one = ["--suite", "altitude:speed=0.5", "--seed", "200001", "--runs", "1"]
    for name in ("loose_ekf", "monitored_ekf"):
        assert main(["gate", "record", "--estimator", name, *one, "--out", str(tmp_path / name)]) == 0
    a, b = str(tmp_path / "loose_ekf"), str(tmp_path / "monitored_ekf")
    assert main(["gate", "compare", a, b, "--out", str(tmp_path / "c")]) == gate.NEW_FAILURE
    assert main(["gate", "compare", a, b, "--out", str(tmp_path / "c"), "--allow-new-failures"]) == 0
    # Reversed, this is no longer clean, and that is the point of judging vertical error: on this attack
    # loose_ekf stays within 50 m across but leaves 20 m up or down, which the horizontal gate could not see.
    assert main(["gate", "compare", b, a, "--out", str(tmp_path / "d")]) == gate.NEW_FAILURE
    back = json.loads((tmp_path / "d" / "comparison.json").read_text())["overall"]
    assert back["introduced"] == [] and back["introduced_vertical"] == ["altitude:speed=0.5#200001"]
    assert back["fixed"] == ["altitude:speed=0.5#200001"]
    assert list(json.loads((tmp_path / "c" / "new-failures.json").read_text())) == ["altitude:speed=0.5#200001"]
    assert main(["gate", "compare", a, str(tmp_path / "nothing"), "--out", str(tmp_path / "e")]) == 1


def test_third_party_filter_navigates_and_the_gate_explains_the_trade(tmp_path):
    """The example in docs/release-gate.md: one seed where adding a gate fixes a jump and breaks on an IMU fault."""
    pytest.importorskip("filterpy")
    from pathlib import Path
    example = str(Path(__file__).parent.parent / "examples" / "filterpy_ekf.py")
    cases = [x for c in ("open_sky", "jump:size=300", "gyro_bias:size=200+accel_bias:size=20") for x in ("--suite", c)]
    for name in ("Ungated", "FilterpyEKF"):
        assert main(["gate", "record", "--estimator", f"{example}:{name}", *cases, "--runs", "1", "--out", str(tmp_path / name)]) == 0
    old, new = (gate.load(tmp_path / n)[0] for n in ("Ungated", "FilterpyEKF"))
    c = gate.compare(old, new)
    assert c["cases"]["open_sky"]["candidate"]["median_worst_m"] < 10
    assert c["overall"]["introduced"] == [cases[-1] + "#200000"] and c["overall"]["fixed"] == ["jump:size=300#200000"]


def autopilot_recording(verdicts):
    """`verdicts`: (unsafe repeats, repeats) per route, or None if it would not fly."""
    rows = []
    for i, v in enumerate(verdicts):
        row = {"case": "jump:size=300", "seed": str(i), "replay_sha256": str(i)}
        rows.append({**row, "status": "not flown", "unsafe": False, "misled": False, "repeats": 0, "repeats_unsafe": 0} if v is None else
                    {**row, "status": "flown", "unsafe": 2 * v[0] > v[1], "misled": False, "repeats": v[1], "repeats_unsafe": v[0], "worst_m": 100.0 * v[0],
                     "unsafe_at_s": 95.0, "detection": "missed", "latency_s": None, "false_alarm": False})
    return {"format": 1, "kind": "autopilot", "label": "x", "estimator": "ardupilot-copter", "source_sha256": "0", "deadreckon": "0", "sim_version": "s",
            "python": "3", "numpy": "2", "platform": "p", "limit_m": 50.0, "cases": ["jump:size=300"], "seeds": [str(i) for i in range(len(rows))],
            "repeats": 3, "params": {}, "autopilot_flights": 3 * len(rows), "flights": rows}


def test_noisy_autopilot_verdicts_are_not_called_new_failures():
    a = autopilot_recording([(0, 3), (0, 3), (1, 3), (3, 3), (0, 3)])
    b = autopilot_recording([(3, 3), (2, 3), (3, 3), (0, 3), None])
    c = gate.compare(a, b)
    assert [k[-1] for k in c["overall"]["introduced"]] == ["0"] and [k[-1] for k in c["overall"]["fixed"]] == ["3"]
    assert [k[-1] for k in c["uncertain"]] == ["1", "2"] and [k[-1] for k in c["not_flown"]] == ["4"]
    page = gate.render(c, a, b, {}, {})
    assert "Changed, but uncertain" in page and "complete autopilot flights" in page and "navigation-only simulations" not in page
    with pytest.raises(ValueError, match="different simulators"):
        gate.compare(a, {**b, "kind": "navigation-only"})

def test_both_recordings_must_cover_their_declared_suite_exactly_once():
    a = record()[0]
    for rows in (a["flights"][:-1], a["flights"] + a["flights"][:1]):
        bad = dict(a, flights=rows)
        with pytest.raises(ValueError, match="duplicate|missing"):
            gate.compare(bad, bad)
    with pytest.raises(ValueError, match="vertical limits"):
        gate.compare(a, dict(a, limit_vertical_m=30))
