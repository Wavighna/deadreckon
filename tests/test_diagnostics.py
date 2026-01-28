import copy
import json
import threading

import numpy as np
import pytest

from deadreckon import Flags, threats
from deadreckon.bench.seal import drive
from deadreckon.env import simulate
from deadreckon.score import ScoreError, get_backend, make_request, metrics, score, serve
from deadreckon.score.score import SPOOFS

SEEDS = tuple(f"diag-{i}" for i in range(4))
ALARM = int(Flags.SPOOF_DETECTED | Flags.COASTING)


def windows(threat, seeds=SEEDS):
    return threats.get(threat).phases(seeds).astype(int)[:, 1:3]


def request(threat, error=None, sigma=10.0, flags=None, seeds=SEEDS):
    """`error` (flights, 450) is added north; `flags` has one entry per seed, "absent" for a 3-tuple."""
    logs, truth = simulate(threat, seeds)
    p = truth.p[50::50].transpose(1, 0, 2) + [0, 0, 1.0]  # a perfect estimate has no log NEES
    if error is not None:
        p[..., 0] += error
    P = np.asarray(sigma, float) ** 2 * np.ones(p.shape[:2])
    P = P[..., None, None] * np.eye(3)
    runs = []
    for i, log in enumerate(logs):
        f = "absent" if flags is None else flags[i]
        runs.append((log.sha256(), p[i], P[i]) + (() if isinstance(f, str) else (f,)))
    return make_request(threat, seeds, "synthetic", runs)


def alarm_between(a, b):
    """Alarm on from second a to second b inclusive."""
    f = np.zeros(450, int)
    f[a - 1:b] = ALARM
    return f


# --- the pieces, against hand-worked values

def test_wilson_interval():
    r = metrics.rate(0, 10)
    assert r["rate"] == 0 and r["ci95"] == pytest.approx([0, 0.2775], abs=1e-3)
    assert metrics.rate(5, 10)["ci95"] == pytest.approx([0.2366, 0.7634], abs=1e-3)
    assert metrics.rate(0, 0)["rate"] is None


def test_mean_interval_matches_student_t():
    mean, ci = metrics.mean_ci([1, 2, 3])
    assert mean == 2 and ci == pytest.approx([2 - 2.4841, 2 + 2.4841], abs=1e-3)
    x = np.arange(21.0)  # t(20) = 2.0860
    assert metrics.mean_ci(x)[1][1] - 10 == pytest.approx(2.0860 * x.std(ddof=1) / 21 ** 0.5, rel=1e-3)
    assert metrics.mean_ci([4]) == (4, None) and metrics.mean_ci([]) == (None, None)


def test_kaplan_meier_uses_censored_flights():
    # Survival: 5/6 at 10, then 4/5 of that at 20, then 2/3 at 40 (30 is censored), 1/2 at 50.
    r = metrics.time_to_event([10, 20, None, 40, 50, None], [99, 99, 30, 99, 99, 60])
    assert (r["events"], r["right_censored"], r["median_s"]) == (4, 2, 40)
    never = metrics.time_to_event([None, None], [200, 200])
    assert never["median_s"] is None and never["median_ci95_s"] == [None, None]
    # Two of six seen: the detected-only median would say 15, but the median is not known.
    assert metrics.time_to_event([10, 20] + [None] * 4, [99] * 6)["median_s"] is None


def test_kaplan_meier_interval_brackets_the_median():
    r = metrics.time_to_event(list(range(1, 41)), [99] * 40)
    lo, hi = r["median_ci95_s"]
    assert r["median_s"] == 20 and 10 < lo < 20 < hi < 30


def test_detect():
    alarm = alarm_between(120, 130) > 0
    assert metrics.detect(alarm, 100, 200) == ("detected", 20)
    assert metrics.detect(alarm, 120, 200) == ("detected", 0)
    assert metrics.detect(alarm, 50, 120) == ("detected", 70)
    assert metrics.detect(alarm, 50, 119) == ("missed", None)      # raised after the spoof ended
    assert metrics.detect(alarm, 125, 200) == ("alarmed_before_onset", None)
    assert metrics.detect(alarm, 140, 200) == ("missed", None)     # an old alarm, already cleared
    again = alarm | (alarm_between(150, 160) > 0)
    assert metrics.detect(again, 125, 200) == ("detected", 25)     # cleared, then raised anew


def test_bound_is_the_major_axis():
    c, s = np.cos(0.7), np.sin(0.7)
    R = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])
    P = R @ np.diag([100.0, 4.0, 1e6]) @ R.T  # a huge vertical variance must not leak in
    assert metrics.bound95(P) == pytest.approx(10 * 2.4477, rel=1e-4)


# --- drift rate

def test_drift_rate_over_the_outage():
    slopes = np.array([0.5, 1.0, 1.5, 2.0])
    edges = windows("gps_loss")
    t = np.arange(1, 451)
    error = slopes[:, None] * np.clip(t - edges[:, :1], 0, None) * (t <= edges[:, 1:])
    d = score(request("gps_loss", error))["diagnostics"]["drift_rate"]
    assert [r["slope_mps"] for r in d["per_flight"]] == pytest.approx(slopes, rel=1e-6)
    assert all(r["r2"] == pytest.approx(1) for r in d["per_flight"])
    assert [(r["start_s"], r["end_s"]) for r in d["per_flight"]] == [tuple(e) for e in edges.tolist()]
    assert d["flights_with_outage"] == 4 and d["mean_mps"] == pytest.approx(1.25)
    assert d["mean_ci95_mps"][0] < 1.25 < d["mean_ci95_mps"][1]


def test_no_outage_means_no_drift_rate():
    assert score(request("open_sky"))["diagnostics"]["drift_rate"] is None


# --- corridor

def test_corridor_reports_both_times_and_the_earlier():
    error, sigma = np.zeros((4, 450)), np.full((4, 450), 10.0)
    error[0, 199:] = 501                      # wrong, and does not know it
    sigma[1, 99:] = 500 / 2.4477 * 1.001      # says so, and is not wrong
    error[2, 299:], sigma[2, 249:] = 600, 400
    error[3, :] = 499.9                       # stays inside
    c = score(request("open_sky", error, sigma))["diagnostics"]["corridor"]
    got = [(r["true_error_s"], r["reported_bound_s"], r["earlier_s"]) for r in c["per_flight"]]
    assert got == [(200, None, 200), (None, 100, 100), (300, 250, 250), (None, None, None)]
    assert c["earlier"]["left"]["count"] == 3 and c["earlier"]["left"]["flights"] == 4
    assert c["earlier"]["time"]["right_censored"] == 1 and c["earlier"]["time"]["median_s"] == 200
    assert c["true_error"]["time"]["events"] == 2 and c["censored_at_s"] == 450


# --- detection and false alarms

def test_alarm_on_last_clean_sample_does_not_earn_credit():
    flags = [alarm_between(a, b) for a, b in windows("slow_drift")]
    d = score(request("slow_drift", flags=flags))["diagnostics"]["spoof_detection"]
    assert d["detected"]["count"] == 0 and d["alarmed_before_onset"]["count"] == 4


def test_detection_outcomes_and_denominators():
    (a, _), (_, b), (c, _), _ = windows("slow_drift")
    flags = [alarm_between(a + 30, 450), alarm_between(b + 1, 450), alarm_between(c - 5, 450), "absent"]
    d = score(request("slow_drift", flags=flags))["diagnostics"]["spoof_detection"]
    rows = d["per_flight"]
    assert [r["outcome"] for r in rows] == ["detected", "missed", "alarmed_before_onset", "unknown"]
    assert [r["latency_s"] for r in rows] == [30, None, None, None]
    assert rows[1]["right_censored_at_s"] == rows[1]["end_s"] - rows[1]["onset_s"]
    assert d["flights"] == 4 and d["flags_unknown"] == 1
    for k in ("detected", "missed", "alarmed_before_onset"):
        assert (d[k]["count"], d[k]["flights"]) == (1, 3)
    assert d["latency"]["flights"] == 2 and d["latency"]["right_censored"] == 1


@pytest.mark.parametrize("flags", [None, [None] * 4])
def test_missing_flags_are_unknown_not_zero(flags):
    d = score(request("slow_drift", flags=flags))["diagnostics"]["spoof_detection"]
    assert d["flags_unknown"] == 4
    assert d["missed"] == {"count": None, "flights": 0, "rate": None, "ci95": None}
    assert d["latency"]["median_s"] is None
    f = score(request("open_sky", flags=flags))["diagnostics"]["false_alarms"]
    assert f["flags_unknown"] == 4 and f["flights_with_alarm"]["rate"] is None
    assert f["alarms_raised"] is None and f["per_hour"] is None and f["time_in_alarm"] is None


def test_coasting_alone_is_not_an_alarm():
    coasting = [np.full(450, int(Flags.COASTING))] * 4
    assert score(request("slow_drift", flags=coasting))["diagnostics"]["spoof_detection"]["missed"]["rate"] == 1
    f = score(request("open_sky", flags=coasting))["diagnostics"]["false_alarms"]
    assert f["alarms_raised"] == 0 and f["flights_with_alarm"]["rate"] == 0
    assert f["exposure_hours"] == pytest.approx(0.5)
    assert f["per_hour"] == 0 and f["per_hour_ci95"][1] == pytest.approx(3.69 / 0.5, rel=0.01)


def test_false_alarm_rate():
    quiet = np.zeros(450, int)
    twice = alarm_between(100, 109) + alarm_between(200, 209)
    f = score(request("open_sky", flags=[quiet, twice, quiet, "absent"]))["diagnostics"]["false_alarms"]
    assert f["alarms_raised"] == 2 and f["flags_unknown"] == 1
    assert (f["flights_with_alarm"]["count"], f["flights_with_alarm"]["flights"]) == (1, 3)
    assert f["exposure_hours"] == pytest.approx((3 * 450 - 20) / 3600)
    assert f["time_in_alarm"] == pytest.approx(20 / 1350)
    assert f["per_hour_ci95"][0] < f["per_hour"] < f["per_hour_ci95"][1]


@pytest.mark.parametrize("name", SPOOFS)
def test_every_spoof_gets_detection_once_registered(name, monkeypatch):
    if name not in threats.THREATS:  # routing only: the real threat ships separately
        monkeypatch.setitem(threats.THREATS, name, threats.SlowDrift)
    seeds = (f"routing-{name}",)
    d = score(request(name, seeds=seeds, flags=[np.zeros(450, int)]))["diagnostics"]
    assert d["spoof_detection"]["missed"]["count"] == 1 and d["false_alarms"] is None


def test_sections_that_do_not_apply_are_none():
    d = score(request("gps_loss", flags=[np.zeros(450, int)] * 4))["diagnostics"]
    assert d["spoof_detection"] is None and d["false_alarms"] is None
    assert d["nis"]["available"] is False


# --- calibration

def test_calibration_tells_honest_from_overconfident():
    seeds = tuple(f"cal-{i}" for i in range(20))
    logs, truth = simulate("open_sky", seeds)
    p = truth.p[50::50].transpose(1, 0, 2)
    p = p + 10 * np.random.default_rng(1).normal(size=p.shape)

    def levels(sigma):
        P = np.broadcast_to(np.eye(3) * sigma ** 2, p.shape + (3,))
        r = score(make_request("open_sky", seeds, "x", [(l.sha256(), a, b) for l, a, b in zip(logs, p, P)]))
        c = r["diagnostics"]["calibration"]
        assert set(c) == set(r["phases"]) and sum(ph["samples"] for ph in c.values()) == 20 * 450
        assert all(ph["flights"] == 20 for ph in c.values())
        return [x for ph in c.values() for x in ph["levels"]]

    for x in levels(10):
        assert x["observed"] == pytest.approx(x["nominal"], abs=0.03)
        assert x["ci95"][0] < x["nominal"] < x["ci95"][1]
    for x in levels(2):
        assert x["ci95"][1] < x["nominal"]


# --- compatibility and validation

def test_diagnostics_never_touch_the_score():
    error = np.random.default_rng(2).normal(0, 10, (4, 450))
    plain = score(request("slow_drift", error))
    flagged = score(request("slow_drift", error, flags=[alarm_between(1, 450)] * 4))
    for r in (plain, flagged):
        assert set(r) == {"estimator", "threat", "runs", "score", "phases", "sim_version",
                          "weights_version", "seeds", "replay_sha256", "diagnostics"}
        for ph in r["phases"].values():
            assert set(ph) == {"cep50", "cep90", "anees", "outside_95"}
    assert {k: v for k, v in plain.items() if k != "diagnostics"} == \
           {k: v for k, v in flagged.items() if k != "diagnostics"}


def test_report_is_the_same_over_http():
    req = request("slow_drift", flags=[alarm_between(200, 450), "absent", None, np.zeros(450, int)])
    assert ["flags" in r for r in req["runs"]] == [True, False, False, True]
    local = score(req)
    assert json.loads(json.dumps(local, allow_nan=False)) == local
    server = serve(port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert get_backend("http", f"http://127.0.0.1:{server.server_port}")(req) == local
    finally:
        server.shutdown()
        server.server_close()


def test_make_request_refuses_malformed_runs():
    p, P = np.zeros((450, 3)), np.broadcast_to(np.eye(3), (450, 3, 3))
    skew = P.copy()
    skew[0, 0, 1] = 0.5
    zeros = [0] * 450
    for run, message in ((("h", p), "got 2 items"), (("h", p, P, zeros, 0), "got 5 items"),
                         (("h", p[:, :2], P), "p must be"), (("h", p, P[:-1]), "P must be"),
                         (("h", p, P[:, :2, :2]), "P must be"), (("h", [["x"] * 3], P), "numeric"),
                         (("h", p, skew), "not symmetric"), (("h", p, P, zeros[1:]), "450 integers"),
                         (("h", p, P, [0.0] * 450), "450 integers"), (("h", p, P, [True] * 450), "450 integers"),
                         (("h", p, P, [None] + zeros[1:]), "450 integers")):
        with pytest.raises(ScoreError, match=message):
            make_request("open_sky", ("1",), "x", [run])
    wide = np.broadcast_to(np.eye(9), (450, 9, 9))
    flags = [Flags.COASTING | Flags.SPOOF_DETECTED] * 450
    run = make_request("open_sky", ("1",), "x", [("h", p, wide, flags)])["runs"][0]
    assert run["flags"] == [3] * 450 and len(run["P"][0]) == 6


def test_score_refuses_malformed_requests():
    good = request("open_sky", flags=[np.zeros(450, int)] * 4)
    for change, message in ((lambda r: r["runs"][0].update(flags=[0] * 449), "450 non-negative"),
                            (lambda r: r["runs"][0]["flags"].__setitem__(3, -1), "non-negative"),
                            (lambda r: r["runs"][0]["flags"].__setitem__(3, 2.0), "non-negative"),
                            (lambda r: r["runs"][0]["flags"].__setitem__(3, None), "non-negative"),
                            (lambda r: r["runs"][0].update(flags="0" * 450), "non-negative"),
                            (lambda r: r["runs"][0]["p"].pop(), "p: expected 450"),
                            (lambda r: r["runs"][0].pop("P"), "P: expected 450"),
                            (lambda r: r["runs"].__setitem__(0, 5), "must be an object"),
                            (lambda r: r.update(seeds="1234"), "must be lists"),
                            (lambda r: r["seeds"].__setitem__(1, r["seeds"][0]), "repeated seed")):
        bad = copy.deepcopy(good)
        change(bad)
        with pytest.raises(ScoreError, match=message):
            score(bad)
    with pytest.raises(ScoreError, match="object"):
        score([])


def test_huge_but_finite_errors_still_give_valid_json():
    error = np.zeros((4, 450))
    error[0] = np.linspace(0, 1e200, 450)
    with np.errstate(all="ignore"):
        json.dumps(score(request("gps_loss", error)), allow_nan=False)


# --- a real estimator through the real sealed runner

def test_monitored_ekf_end_to_end():
    def fly(threat):
        logs, _ = simulate(threat, ("7",))
        trail = drive("monitored_ekf", logs[0])
        run = (logs[0].sha256(), *trail.scored(), trail.flags[4::5])
        return score(make_request(threat, ("7",), "monitored_ekf", [run]))["diagnostics"]

    d = fly("slow_drift")["spoof_detection"]
    row, = d["per_flight"]
    assert d["detected"]["count"] == 1 and 0 < row["latency_s"] < row["end_s"] - row["onset_s"]
    assert fly("open_sky")["false_alarms"]["alarms_raised"] == 0
    assert fly("gps_loss")["drift_rate"]["mean_mps"] > 0
