"""The release gate must catch a flight that stays on course but leaves its altitude.

The suite has always included an altitude attack, and the navigation-only gate judged horizontal error only,
so that attack could read 0 of 8 unsafe while every flight was hundreds of metres out vertically. These tests
pin the vertical criterion: 20 m for a full second at 5 Hz, judged on its own, counted on its own, and never
confused with a recording that did not measure it.

Flights here are synthetic: the estimator is handed the truth and told how far to wander, so the arithmetic is
exact and nothing depends on a filter's behaviour. tests/test_gate.py does the same for horizontal error.
"""
import copy
import json

import numpy as np
import pytest

from deadreckon.bench import gate, verdict
from deadreckon.bench.cli import main
from deadreckon.bench.seal import EstimatorFailed, Trail

CASE = ("slow_drift",)
SEEDS = ("1", "2")
N = 2250          # 5 Hz samples in a flight
AT = 1000         # sample index where a wander begins, well inside the flight
HOLD = verdict.RUN  # samples that must breach in a row: 6, which is one second at 5 Hz


def pretend(across=0.0, up=0.0, samples=HOLD, at=AT, crash=()):
    """An estimator that knows the truth, then wanders `across` m north and `up` m down for `samples` samples."""
    from deadreckon.env import simulate

    def fly_all(logs):
        _, truth = simulate(CASE[0], SEEDS)
        for i in range(len(logs)):
            if i in crash:
                yield EstimatorFailed("boom")
                continue
            p = truth.p[10::10, i].copy()
            p[at:at + samples, 0] += across
            p[at:at + samples, 2] += up
            yield Trail((np.arange(N) + 1) * 0.2, p, np.tile([1.0, 0, 0, 0], (N, 1)),
                        np.tile(np.eye(3) * 25, (N, 1, 1)), np.zeros(N, int))
    return fly_all


def record(label="x", limit_up=verdict.UP, **kw):
    return gate.recording(label, label, None, CASE, SEEDS, 50.0, pretend(**kw), limit_up=limit_up)


def legacy(rec):
    """The same recording as it would have been written before vertical error was judged."""
    old = copy.deepcopy(rec)
    del old["limit_vertical_m"]
    for f in old["flights"]:
        for k in ("unsafe_vertical", "unsafe_vertical_at_s", "worst_vertical_m", "unsafe_either"):
            f.pop(k, None)
    return old


# --- one definition, used everywhere

def test_every_part_of_the_bench_judges_vertical_error_the_same_way():
    """The gate, the autopilots, the campaign and the campaign's auditor must mean the same 20 m.

    The campaign used to carry its own copy of this number and its own arithmetic. It now takes both from
    verdict.judge. campaign_export keeps a constant of its own on purpose: it re-derives a record's verdict
    independently, so sharing the function would make that audit circular. This pins the two together.
    """
    from deadreckon.bench import campaign, campaign_export, judge
    assert verdict.UP == judge.Limits.up == campaign_export.VERTICAL_M
    assert campaign._manifest("x", 50.0)["vertical_limit_m"] == verdict.UP
    assert campaign._manifest("x", 50.0)["vertical_limit_m"] == 20, "old manifests recorded a plain 20"


def test_the_campaign_takes_its_vertical_verdict_from_verdict_judge():
    """Its stored names are the old ones, but the values behind them are verdict.judge's, not a second copy."""
    import inspect
    from deadreckon.bench import campaign
    body = inspect.getsource(campaign.fly_block)
    assert 'v["max_vertical_m"], v["vertical_at_s"] = v["worst_vertical_m"], v["unsafe_vertical_at_s"]' in body
    assert "lasting(" not in body, "the campaign must not run the hold rule itself any more"
    assert "max_vertical_m" in campaign.NUMBERS and "vertical_at_s" in campaign.NUMBERS, "stored names unchanged"


# --- the criterion itself

def test_a_vertical_breach_must_last_a_full_second():
    """Five samples in a row is 0.8 s and does not count; six is one second and does."""
    assert not record(up=30.0, samples=HOLD - 1)[0]["flights"][0]["unsafe_vertical"]
    assert record(up=30.0, samples=HOLD)[0]["flights"][0]["unsafe_vertical"]


def test_the_vertical_limit_is_twenty_metres_and_exclusive():
    """Exactly 20 m is within the limit; a hair over is not."""
    assert verdict.UP == 20.0
    assert not record(up=20.0, samples=HOLD * 4)[0]["flights"][0]["unsafe_vertical"]
    assert record(up=20.01, samples=HOLD * 4)[0]["flights"][0]["unsafe_vertical"]
    # Downward counts the same as upward: it is the size of the error, not its sign.
    assert record(up=-30.0, samples=HOLD)[0]["flights"][0]["unsafe_vertical"]


def test_the_time_of_the_first_vertical_breach_is_reported():
    r = record(up=30.0, samples=HOLD)[0]["flights"][0]
    assert r["unsafe_vertical_at_s"] == pytest.approx((AT + 1) * 0.2)
    assert r["worst_vertical_m"] == pytest.approx(30.0, abs=0.01)
    # A flight that never breaches has no time at all, rather than a zero that reads like one.
    clean = record()[0]["flights"][0]
    assert clean["unsafe_vertical_at_s"] is None and not clean["unsafe_vertical"]


def test_a_flight_too_short_to_hold_anything_for_a_second():
    """`lasting` is asked for a run longer than the flight; it must say no, not fall over."""
    assert verdict.lasting(np.ones((HOLD - 1, 3), bool)).tolist() == [-1, -1, -1]
    assert verdict.lasting(np.ones((HOLD, 3), bool)).tolist() == [0, 0, 0]


# --- one flight's verdict

def test_a_purely_vertical_failure_is_a_failure():
    rec, replays = record(up=30.0, samples=HOLD * 5)
    r = rec["flights"][0]
    assert not r["unsafe"], "it never leaves 50 m across"
    assert r["unsafe_vertical"] and r["unsafe_either"]
    assert r["worst_m"] < 0.01, "the horizontal error is still reported, and is tiny"
    assert gate.key(r) in replays, "the evidence for a vertical failure must be kept"


def test_a_failure_in_both_directions_is_reported_as_both():
    r = record(across=80.0, up=30.0, samples=HOLD * 5)[0]["flights"][0]
    assert r["unsafe"] and r["unsafe_vertical"] and r["unsafe_either"]
    assert r["worst_m"] == pytest.approx(80.0, abs=0.01) and r["worst_vertical_m"] == pytest.approx(30.0, abs=0.01)
    assert r["unsafe_at_s"] == r["unsafe_vertical_at_s"], "both began at the same sample"


def test_the_recording_says_which_vertical_limit_it_used():
    assert record()[0]["limit_vertical_m"] == 20.0
    assert record(limit_up=35.0)[0]["limit_vertical_m"] == 35.0
    assert not record(up=30.0, samples=HOLD * 5, limit_up=35.0)[0]["flights"][0]["unsafe_vertical"]


# --- comparing two versions

def test_a_new_vertical_failure_is_named_and_counted_on_its_own():
    clean, fell = record("clean")[0], record("fell", up=30.0, samples=HOLD * 5)[0]
    c = gate.compare(clean, fell)["overall"]
    assert c["introduced"] == [], "nothing went wrong horizontally"
    assert c["introduced_vertical"] == [f"slow_drift#{s}" for s in SEEDS]
    assert c["introduced_any"] == c["introduced_vertical"], "the gate must act on it"
    assert c["candidate"]["unsafe"]["count"] == 0 and c["candidate"]["unsafe_vertical"]["count"] == 2
    assert c["baseline"]["unsafe_vertical"]["count"] == 0
    back = gate.compare(fell, clean)["overall"]
    assert back["fixed_vertical"] == c["introduced_vertical"] and back["introduced_any"] == []


def test_a_flight_already_unsafe_up_that_also_breaks_across_is_still_caught():
    """The combined verdict alone would miss this: it was failing before and it is failing now.

    Acting on that alone would make the gate weaker than the horizontal one it replaces, so the gate acts on a
    new failure of either kind instead.
    """
    before = record("before", up=30.0, samples=HOLD * 5)[0]
    after = record("after", across=80.0, up=30.0, samples=HOLD * 5)[0]
    c = gate.compare(before, after)["overall"]
    assert c["introduced"] == [f"slow_drift#{s}" for s in SEEDS], "a horizontal regression"
    assert c["introduced_vertical"] == [], "it was already unsafe up and down"
    assert c["introduced_any"] == c["introduced"]
    assert c["fixed_either"] == [], "it does not pass now, so nothing was fixed"
    assert "with new failures" in gate.headline(gate.compare(before, after))
    assert "still fail" in gate.headline(gate.compare(after, before))


def test_passing_faults_are_not_called_clean_controls():
    clean = record("clean")[0]
    c = gate.compare(clean, record("also clean")[0])
    assert c["overall"]["introduced_any"] == [] and c["overall"]["fixed_either"] == []
    assert c["overall"]["candidate"]["unsafe_either"]["count"] == 0
    assert "Scenarios without failures in either version: slow_drift" in gate.text(c)
    assert "Clean controls" not in gate.text(c)


# --- vertical that was not measured is not vertical that passed

def test_a_crash_has_no_vertical_measurement_but_still_fails():
    rec = record(crash={1})[0]
    bad = rec["flights"][1]
    assert bad["status"] == "crashed" and bad["unsafe_either"]
    assert bad["unsafe_vertical"] is None and bad["worst_vertical_m"] is None
    assert not gate.measured_up(bad)
    c = gate.compare(record()[0], rec)["overall"]
    assert c["introduced_any"] == ["slow_drift#2"]
    assert c["vertical_not_measured"] == ["slow_drift#2"], "its vertical error is unknown, not fine"
    assert c["introduced_vertical"] == [], "unknown is never counted as a new vertical failure"


def test_a_flight_whose_vertical_error_is_unknown_is_never_read_as_having_passed():
    """One side crashed where the other fell: the comparison must not quietly call that a vertical pass."""
    fell = record("fell", up=30.0, samples=HOLD * 5)[0]
    crashed = record("crashed", crash={0, 1})[0]
    c = gate.compare(fell, crashed)["overall"]
    assert c["fixed_vertical"] == [], "a crash does not fix a vertical failure"
    assert sorted(c["vertical_not_measured"]) == sorted(f"slow_drift#{s}" for s in SEEDS)
    assert "could not be compared on 2 flight(s)" in gate.text(gate.compare(fell, crashed))


# --- recordings made before any of this existed

def test_two_legacy_recordings_compare_as_they_always_did():
    clean, moved = legacy(record("clean")[0]), legacy(record("moved", across=80.0, samples=HOLD * 5)[0])
    c = gate.compare(clean, moved)
    o = c["overall"]
    assert o["introduced"] == [f"slow_drift#{s}" for s in SEEDS], "the historical verdict is unchanged"
    assert o["introduced_any"] == o["introduced"] and o["introduced_vertical"] == []
    assert c["limit_vertical_m"] is None
    assert "Vertical error was not judged" in gate.text(c)
    assert o["baseline"]["unsafe_vertical"]["rate"] is None, "not measured, so there is no rate to give"


def test_a_legacy_recording_is_not_compared_with_a_measured_one():
    new = record("new")[0]
    with pytest.raises(ValueError, match="recorded before vertical error was judged"):
        gate.compare(legacy(new), new)
    with pytest.raises(ValueError, match="recorded before vertical error was judged"):
        gate.compare(new, legacy(new))


def test_mismatched_vertical_limits_are_refused():
    a, b = record("a")[0], record("b", limit_up=35.0)[0]
    with pytest.raises(ValueError, match="different vertical limits"):
        gate.compare(a, b)
    with pytest.raises(ValueError, match="different vertical limits"):
        gate.compare(b, a)
    assert gate.compare(a, record("a2")[0])["limit_vertical_m"] == 20.0


# --- through the command line

def test_the_command_line_catches_a_vertical_failure_and_keeps_its_replay(tmp_path):
    one = ["--suite", "altitude:speed=0.5", "--seed", "200001", "--runs", "1", "--limit-vertical", "20"]
    for name in ("monitored_ekf", "loose_ekf"):
        assert main(["gate", "record", "--estimator", name, *one, "--out", str(tmp_path / name)]) == 0
    a, b = str(tmp_path / "monitored_ekf"), str(tmp_path / "loose_ekf")
    assert main(["gate", "compare", a, b, "--out", str(tmp_path / "c")]) == gate.NEW_FAILURE
    o = json.loads((tmp_path / "c" / "comparison.json").read_text(encoding="utf-8"))["overall"]
    assert o["introduced"] == [] and o["introduced_vertical"] == ["altitude:speed=0.5#200001"]
    kept = json.loads((tmp_path / "c" / "new-failures.json").read_text(encoding="utf-8"))
    assert list(kept) == ["altitude:speed=0.5#200001"] and kept["altitude:speed=0.5#200001"]["t"]
    assert main(["gate", "compare", a, b, "--out", str(tmp_path / "c"), "--allow-new-failures"]) == 0
    page = (tmp_path / "c" / "report.html").read_text(encoding="utf-8")
    assert "Up/down" in page and "up or down" in page and "http-equiv" in page


def test_the_command_line_rejects_a_vertical_limit_that_is_not_a_positive_number(tmp_path, capsys):
    """It says what is wrong and flies nothing, rather than recording a suite it cannot judge."""
    for bad in ("0", "-5", "nan", "inf"):
        assert main(["gate", "record", "--estimator", "loose_ekf", "--suite", "open_sky", "--runs", "1",
                     "--limit-vertical", bad, "--out", str(tmp_path / "x")]) == 1
        assert "--limit-vertical must be a positive number" in capsys.readouterr().err
        assert not (tmp_path / "x").exists()
