"""Being wrong about height is one thing; being wrong and sure of it is worse.

tests/test_vertical_gate.py pins when a flight is unsafe up or down. This pins the companion measure: the
filter left the vertical limit while its own 95% vertical bound said it was inside it. The rule is the one
judge.py already applies to autopilot flights, 1.96 standard deviations of the reported vertical variance,
and it must hold together with the error for a full second, not merely overlap it somewhere.

Nothing here touches the horizontal `misled`, which keeps its old meaning and its old numbers.
"""
import copy

import numpy as np
import pytest

from deadreckon.bench import gate, judge, verdict
from deadreckon.bench.seal import EstimatorFailed, Trail

CASE = ("slow_drift",)
SEEDS = ("1", "2")
N = 2250
AT = 1000
HOLD = verdict.RUN            # 6 samples, one second at 5 Hz
VAGUE = 1e4                   # variance whose 95% bound, 196 m, is far outside the limit
SURE = 25.0                   # variance whose 95% bound, 9.8 m, is well inside it
EXACT = (verdict.UP / verdict.UP_Z) ** 2  # the variance whose bound lands exactly on the limit


def pretend(up=0.0, up_samples=HOLD, sure_samples=HOLD, var_up=SURE, at=AT, crash=()):
    """Wanders `up` m off height for `up_samples`, and reports `var_up` for `sure_samples`, both from `at`.

    Outside that window it reports a vertical variance so large that no bound of its could be called sure.
    """
    from deadreckon.env import simulate

    def fly_all(logs):
        _, truth = simulate(CASE[0], SEEDS)
        for i in range(len(logs)):
            if i in crash:
                yield EstimatorFailed("boom")
                continue
            p = truth.p[10::10, i].copy()
            p[at:at + up_samples, 2] += up
            P = np.tile(np.eye(3) * 25, (N, 1, 1))
            P[:, 2, 2] = VAGUE
            P[at:at + sure_samples, 2, 2] = var_up
            yield Trail((np.arange(N) + 1) * 0.2, p, np.tile([1.0, 0, 0, 0], (N, 1)), P, np.zeros(N, int))
    return fly_all


def record(label="x", **kw):
    return gate.recording(label, label, None, CASE, SEEDS, 50.0, pretend(**kw))


def one(**kw):
    return record(**kw)[0]["flights"][0]


# --- the rule is judge.py's

def test_the_bound_is_the_one_the_autopilots_already_use():
    """1.96 standard deviations of the reported vertical variance, as judge.py applies it."""
    assert verdict.UP_Z == 1.96
    bound = verdict.UP_Z * np.sqrt(np.float64(SURE))
    assert bound == pytest.approx(9.8) and bound < judge.Limits().up


def test_wrong_and_sure_of_it_about_height():
    r = one(up=30.0, up_samples=HOLD * 5, sure_samples=HOLD * 5)
    assert r["unsafe_vertical"] and r["misled_vertical"]
    assert not r["misled"], "the horizontal measure is untouched; it never left 50 m across"


def test_wrong_but_saying_so_is_not_being_sure_of_it():
    """Same error, but the filter reports a bound outside the limit: unsafe, not overconfident."""
    r = one(up=30.0, up_samples=HOLD * 5, sure_samples=HOLD * 5, var_up=VAGUE)
    assert r["unsafe_vertical"] and not r["misled_vertical"]


def test_being_sure_while_inside_the_limit_is_not_overconfidence():
    r = one(up=5.0, up_samples=HOLD * 5, sure_samples=HOLD * 5)
    assert not r["unsafe_vertical"] and not r["misled_vertical"]


# --- boundaries

def test_overconfidence_must_also_last_a_full_second():
    """Five samples of being wrong and sure is 0.8 s and does not count; six is one second and does."""
    assert not one(up=30.0, up_samples=HOLD - 1, sure_samples=HOLD - 1)["misled_vertical"]
    assert one(up=30.0, up_samples=HOLD, sure_samples=HOLD)["misled_vertical"]


def test_the_error_and_the_claim_must_overlap_for_that_whole_second():
    """Six samples of error and six of a sure bound, but only five shared, is not a full second of both."""
    r = one(up=30.0, up_samples=HOLD, sure_samples=HOLD, at=AT)
    assert r["unsafe_vertical"] and r["misled_vertical"]
    # Slide the claim one sample on: the error holds for its second, the pair does not.
    def shifted(logs):
        from deadreckon.env import simulate
        _, truth = simulate(CASE[0], SEEDS)
        for i in range(len(logs)):
            p = truth.p[10::10, i].copy()
            p[AT:AT + HOLD, 2] += 30.0
            P = np.tile(np.eye(3) * 25, (N, 1, 1))
            P[:, 2, 2] = VAGUE
            P[AT + 1:AT + 1 + HOLD, 2, 2] = SURE
            yield Trail((np.arange(N) + 1) * 0.2, p, np.tile([1.0, 0, 0, 0], (N, 1)), P, np.zeros(N, int))
    r = gate.recording("shift", "shift", None, CASE, SEEDS, 50.0, shifted)[0]["flights"][0]
    assert r["unsafe_vertical"] and not r["misled_vertical"]


def test_a_bound_exactly_on_the_limit_is_not_overconfident():
    """The comparison is strict, as it is for the horizontal radius: 20 m claimed is not a claim of safety."""
    assert not one(up=30.0, up_samples=HOLD * 5, sure_samples=HOLD * 5, var_up=EXACT)["misled_vertical"]
    assert one(up=30.0, up_samples=HOLD * 5, sure_samples=HOLD * 5, var_up=EXACT * 0.99)["misled_vertical"]


def test_an_error_exactly_on_the_limit_is_not_overconfident_either():
    assert not one(up=20.0, up_samples=HOLD * 5, sure_samples=HOLD * 5)["misled_vertical"]
    assert one(up=20.01, up_samples=HOLD * 5, sure_samples=HOLD * 5)["misled_vertical"]


# --- missing data

def test_a_variance_that_cannot_be_read_is_never_called_overconfident():
    """A filter reporting a negative or absent vertical variance is unreadable, not proven sure of itself."""
    for broken in (np.nan, -1.0, np.inf):
        def fly_all(logs, broken=broken):
            from deadreckon.env import simulate
            _, truth = simulate(CASE[0], SEEDS)
            for i in range(len(logs)):
                p = truth.p[10::10, i].copy()
                p[AT:AT + HOLD * 5, 2] += 30.0
                P = np.tile(np.eye(3) * 25, (N, 1, 1))
                P[:, 2, 2] = broken
                yield Trail((np.arange(N) + 1) * 0.2, p, np.tile([1.0, 0, 0, 0], (N, 1)), P, np.zeros(N, int))
        r = gate.recording("b", "b", None, CASE, SEEDS, 50.0, fly_all)[0]["flights"][0]
        assert r["unsafe_vertical"], "the error itself is still measured"
        assert r["misled_vertical"] is None, f"a vertical variance of {broken} is unknown, not a pass"


def test_a_crash_measured_neither_the_error_nor_the_claim():
    bad = record(crash={1})[0]["flights"][1]
    assert bad["status"] == "crashed" and bad["unsafe_vertical"] is None and bad["misled_vertical"] is None
    assert not gate.measured_up(bad)


def test_a_recording_from_before_this_measure_reports_no_rate_rather_than_zero():
    """An older recording did not measure it; the comparison must not read that as a filter that never lied."""
    rec = record("new", up=30.0, up_samples=HOLD * 5, sure_samples=HOLD * 5)[0]
    assert gate._side(rec["flights"])["misled_vertical"]["rate"] == 1.0
    old = copy.deepcopy(rec)
    del old["limit_vertical_m"]
    for f in old["flights"]:
        for k in ("unsafe_vertical", "misled_vertical", "unsafe_vertical_at_s", "worst_vertical_m", "unsafe_either"):
            f.pop(k, None)
    assert gate._side(old["flights"])["misled_vertical"]["rate"] is None
    assert gate._side(old["flights"])["misled"]["rate"] == 0.0, "the horizontal measure still reads"


def test_a_recording_from_the_altitude_patch_still_compares():
    """It has a vertical verdict but no verdict on the claim: compare it, and call the claim unknown."""
    new = record("new", up=30.0, up_samples=HOLD * 5, sure_samples=HOLD * 5)[0]
    old = copy.deepcopy(new)
    for f in old["flights"]:
        del f["misled_vertical"]
    c = gate.compare(old, new)
    a, b = c["overall"]["baseline"], c["overall"]["candidate"]
    assert a["unsafe_vertical"]["count"] == 2 and a["misled_vertical"]["rate"] is None
    assert a["misled_vertical_not_measured"] == 2 and b["misled_vertical_not_measured"] == 0
    assert "Vertical overconfidence was not measured on 2 baseline flight(s)" in gate.text(c)


def test_an_autopilot_recording_keeps_one_combined_measure():
    """judge.py already folds height into its own `misled`, so there is no separate rate to show there."""
    rows = [{"status": "flown", "unsafe": True, "misled": True, "false_alarm": False, "worst_m": 1.0,
             "detection": None, "repeats": 3, "repeats_unsafe": 3}]
    s = gate._side(rows, folded=True)
    assert s["misled"]["rate"] == 1.0 and s["misled_vertical"]["rate"] is None
    assert s["vertical_not_measured"] == 0


# --- it reaches the comparison and the page

def test_the_comparison_and_the_report_say_it():
    sure = record("sure", up=30.0, up_samples=HOLD * 5, sure_samples=HOLD * 5)
    says = record("says so", up=30.0, up_samples=HOLD * 5, sure_samples=HOLD * 5, var_up=VAGUE)
    c = gate.compare(says[0], sure[0])
    assert c["overall"]["baseline"]["misled_vertical"]["count"] == 0
    assert c["overall"]["candidate"]["misled_vertical"]["count"] == 2
    assert c["overall"]["introduced_any"] == [], "it was already unsafe up and down; only its claim changed"
    text = gate.text(c)
    assert "candidate was unsafe up or down while its own 95% vertical bound said otherwise" in text
    assert "baseline was unsafe up or down while its own" not in text
    page = gate.render(c, says[0], sure[0], says[1], sure[1])
    assert "Wrong and sure of it, up or down" in page and "http-equiv" in page
    assert "Wrong and sure of it, across" in page
    one_page = gate.render_one(sure[0], sure[1])
    assert "Sure of it, up/down" in one_page and "Wrong and sure of it, up or down" in one_page
