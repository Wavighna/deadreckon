"""Everything around the simulator, plus real flights when DEADRECKON_SITL=1."""
import copy
import json
import os
import struct
from dataclasses import asdict
from types import SimpleNamespace

import numpy as np
import pytest

from deadreckon.ardupilot import analysis, edge, report, run, sitl
from deadreckon.ardupilot.dflog import read

real = pytest.mark.skipif(not os.environ.get("DEADRECKON_SITL"), reason="set DEADRECKON_SITL=1 to fly ArduPilot")


def fake_flight(drift=0.0, messages=(), t_end=390, spoof=(90.0, 330.0), ratio=0.2, claim=0.5):
    t = np.arange(0, t_end, 0.2)
    truth = np.stack([20 * t, 0 * t, 0 * t - 100], -1)
    on = (t >= spoof[0]) & (t <= spoof[1])
    lie = drift * np.where(on, t - spoof[0], 0)
    return SimpleNamespace(t=t, truth=truth, belief=truth + np.stack([0 * t, lie, 0 * t], -1), miss=np.abs(lie),
                           miss_up=0 * t, claim=0 * t + claim, ratio=0 * t + ratio, var=np.ones((len(t), 3)) * 0.04,
                           spoof=spoof, lost=None, messages=list(messages), q_truth=np.tile([1.0, 0, 0, 0], (len(t), 1)))


def test_dataflash_reader(tmp_path):
    def fmt(kind, size, name, types, cols):
        return b"\xa3\x95\x80" + struct.pack("<BB4s16s64s", kind, size, name, types, cols)
    row = lambda t, lat, c: b"\xa3\x95\x01" + struct.pack("<Qic", t, lat, c)
    log = fmt(128, 89, b"FMT", b"BBnNZ", b"Type,Length,Name,Format,Columns") + fmt(1, 16, b"TST", b"QLB", b"TimeUS,Lat,N")
    path = tmp_path / "x.BIN"
    path.write_bytes(log + row(5, -353632610, b"\x07") + b"junk" + row(9, 10_000_000, b"\x08") + row(11, 0, b"\x09")[:6])
    d = read(path, {"TST"})["TST"]
    assert d["TimeUS"].tolist() == [5, 9] and d["N"].tolist() == [7, 8]
    assert d["Lat"] == pytest.approx([-35.363261, 1.0])


@pytest.mark.parametrize("line", ["EK3_GATE,5", "EK3_GATE 5", "EK3_GATE\t5.0  # note", "1\t1\tEK3_GATE\t5\t9"])
def test_parameter_formats(line):
    assert sitl.read_params("# saved\n" + line + "\n") == {"EK3_GATE": 5.0}


def test_hardware_parameters_are_left_out():
    used, ignored = sitl.split_params({"EK3_SRC1_POSZ": 3, "FS_EKF_ACTION": 1, "INS_ACCOFFS_X": 1, "GPS_TYPE": 2,
                                       "SERIAL3_PROTOCOL": 1, "SIM_SPEEDUP": 1, "RLL_RATE_P": 1})
    assert set(used) == {"EK3_SRC1_POSZ", "FS_EKF_ACTION"} and len(ignored) == 5
    assert not {k for k, _ in sitl.RELAY} & {k for k, _ in sitl.RELAY if sitl.NAVIGATION.match(k)}


def test_missions():
    m = sitl.default_mission("plane")
    assert sitl.mission_home(m)[:2] == pytest.approx(sitl.HOME[:2])
    for bad in ("{}", "QGC WPL 110\n", "QGC WPL 110\n0 1 0 16 0 0 0 0 0 0 0 1\n"):
        with pytest.raises(sitl.SimulationFailed):
            sitl.mission_home(bad)


def test_inputs_decide_the_fingerprint(tmp_path):
    def digest(**change):
        a = {"vehicle": "plane", "scenario": sitl.SCENARIOS["slow_drift"], "mission": "m", "params": {}, **change}
        return sitl.prepare(tmp_path / "w", **a)
    assert digest() == digest()
    assert len({digest(), digest(params={"EK3_GATE": 5}), digest(mission="n"), digest(scenario=sitl.SCENARIOS["jump"])}) == 4


def test_unsafe_is_when_the_error_lasts():
    r = analysis.findings(fake_flight(drift=1.0), fake_flight(), 50, 20)
    assert r["unsafe_after_spoof_start"] == pytest.approx(50.2, abs=0.3)
    assert r["noticed_at"] is None and r["worst_error_m"] == pytest.approx(240, abs=1)
    blip = np.zeros(100, bool)
    blip[50:53] = True
    assert analysis.first_lasting(np.arange(100) / 5, blip) is None


def test_our_own_log_lines_are_not_the_autopilot_doubting():
    ours = [(90.1, "deadreckon: spoof on"), (330.1, "deadreckon: spoof off")]
    assert analysis.findings(fake_flight(1.0, ours), fake_flight(), 50, 20)["noticed_at"] is None
    theirs = ours + [(120.0, "EKF3 lane switch 1")]
    r = analysis.findings(fake_flight(1.0, theirs), fake_flight(), 50, 20)
    assert r["noticed_at"] == 120.0 and r["noticed_during_spoof"]


def timing_records(gaps_ms, dropped=0):
    t = np.cumsum(np.asarray(gaps_ms, float)) * 1000
    return {"DRSP": {"TimeUS": t, "Delta": np.asarray(gaps_ms)}, "DSF": {"Dp": np.array([dropped])}}, 0, float(t[-1])


def test_flights_the_computer_could_not_keep_up_with_are_rejected():
    analysis.check_timing(*timing_records([200] * 1000 + [400] * 2))
    for bad in (timing_records([200] * 900 + [400] * 50), timing_records([200] * 1000, dropped=7),
                timing_records([244] * 1000)):
        with pytest.raises(analysis.Stuttered):
            analysis.check_timing(*bad)


def test_a_rejected_flight_is_flown_again_more_slowly(monkeypatch, tmp_path):
    speeds = []
    monkeypatch.setattr(sitl, "fly", lambda b, w, v, h, speed, timeout: speeds.append(speed))

    def flight(log, home):
        if len(speeds) < 3:
            raise analysis.Stuttered("late")
        return "good"
    monkeypatch.setattr(run, "Flight", flight)
    test = {"vehicle": "plane", "mission": "m", "params": {}, "home": sitl.HOME, "speedup": 20}
    assert run._fly("b", tmp_path / "w", test, sitl.SCENARIOS["jump"])[2] == "good" and speeds == [20, 10, 5]


def test_missing_flight_marker_requires_a_retry(monkeypatch):
    data = {key: {} for key in analysis.WANTED}
    data["MSG"] = {"Message": np.array(["deadreckon: test complete"]), "TimeUS": np.array([100])}
    monkeypatch.setattr(analysis, "read", lambda *args: data)
    with pytest.raises(analysis.Stuttered, match="flying"):
        analysis.Flight("incomplete", sitl.HOME)


def test_a_position_the_autopilot_disowns_is_not_scored_as_wrong():
    f = fake_flight(drift=1.0)
    f.lost = f.t >= 100  # 10 s in, when it is 10 m off
    r = analysis.findings(f, fake_flight(), 50, 20)
    assert r["unsafe_at"] is None and r["position_lost_at"] == pytest.approx(100, abs=.3) and r["worst_error_m"] < 11
    assert report.verdict("It", r)[0] == "The autopilot gave up its position"
    f.miss_up = np.where(f.t > 150, 30.0, 0)  # its altitude is still its own claim
    assert analysis.findings(f, fake_flight(), 50, 20)["unsafe_at"] == pytest.approx(150, abs=.5)


def test_computer_name_never_reaches_a_report():
    assert not analysis.WORTH.search("Someones-MacBook-Air.local") and not analysis.is_doubt("Someones-MacBook-Air.local")


def test_bisect_brackets_the_boundary():
    boundary = 123.4
    safe_below, unsafe_at, probes = edge.bisect(lambda m: m >= boundary, hi=300.0, grain=10.0)
    assert safe_below < boundary <= unsafe_at
    assert unsafe_at - safe_below <= 10.0
    assert all((m >= boundary) == bad for m, bad in probes)


def fake_fly(threshold):
    """fly_spoofed/fly_control pair where a flight is just its magnitude, unsafe at or above threshold."""
    def fly_spoofed(scenario):
        return "fp", getattr(scenario, edge.KNOB["jump"][0])
    return fly_spoofed, (lambda: 0.0)


def patched_findings(monkeypatch, threshold):
    monkeypatch.setattr(edge, "findings", lambda flight, control, limit, limit_up, scenario=None:
                        {"unsafe_at": 1.0 if flight >= threshold else None})


def edge_test():
    return {"scenario_name": "jump", "scenario": asdict(sitl.SCENARIOS["jump"]), "limit": 50, "limit_vertical": 20}


def test_find_locates_the_edge(monkeypatch):
    patched_findings(monkeypatch, 120.0)
    spoofed, control = fake_fly(120.0)
    e = edge.find(edge_test(), spoofed, control)
    assert e["found"] and e["safe_below"] < 120.0 <= e["edge"] and e["edge"] - e["safe_below"] <= e["grain"]
    assert "unsafe by" in edge.describe(e)


def test_an_edge_that_is_only_the_users_limit_is_called_out(monkeypatch):
    """ArduPlane swallows every jump whole, so bisecting against a 50 m limit "finds" 50 m."""
    monkeypatch.setattr(edge, "findings", lambda flight, control, limit, limit_up, scenario=None:
                        {"unsafe_at": 1.0 if flight > limit else None, "believed_fraction": 1.0})
    e = edge.find(edge_test(), *fake_fly(50))
    assert e["safe_below"] <= 50 < e["edge"] and e["limit_in_disguise"]
    assert "No edge inside the autopilot" in edge.describe(e)


def test_find_reports_no_edge_when_nothing_breaks(monkeypatch):
    patched_findings(monkeypatch, 10_000.0)  # above the scenario's full strength
    spoofed, control = fake_fly(10_000.0)
    e = edge.find(edge_test(), spoofed, control)
    assert not e["found"] and e["tried_up_to"] == sitl.SCENARIOS["jump"].jump
    assert "No edge" in edge.describe(e)



def make_test(**change):
    return {"vehicle": "plane", "ardupilot": "4.7.3", "scenario_name": "slow_drift",
            "scenario": asdict(sitl.SCENARIOS["slow_drift"]), "params": {}, "mission": "m",
            "custom_params": False, "custom_mission": False, "fingerprint": "f", "binary_sha256": "b",
            "deadreckon": "0", **change}


def test_report_carries_its_own_test(tmp_path):
    f, c = fake_flight(1.0, [(100.0, "<script>alert(1)</script> EKF variance")]), fake_flight()
    r = analysis.findings(f, c, 50, 20)
    test = make_test(mission="</script><b>")
    report.write(tmp_path / "r.html", f, c, r, test)
    page = (tmp_path / "r.html").read_text(encoding="utf-8")
    assert "{{" not in page.split('<script type="text/plain"')[0]
    assert "<script>alert(1)" not in page
    assert report.embedded_test(page) == json.loads(json.dumps({"test": test, "result": r}))


@pytest.mark.parametrize("flight, words", [
    (fake_flight(0.0), "stayed safe"), (fake_flight(1.0), "no sign of doubt"),
    (fake_flight(1.0, [(331.0, "EKF variance")]), "only once the genuine signal returned"),
    (fake_flight(1.0, [(95.0, "EKF variance")]), "still used the false position anyway"),
])
def test_verdict_matches_the_flight(flight, words):
    assert words in " ".join(report.verdict("ArduPlane", analysis.findings(flight, fake_flight(), 50, 20)))


def test_comparison_accepts_jitter_and_catches_change():
    old = {"unsafe_at": 160.0, "noticed_at": None, "worst_error_m": 495.0, "worst_vertical_error_m": 0.1}
    near, far = {**old, "unsafe_at": 160.6, "worst_error_m": 490.0}, {**old, "noticed_at": 95.0}
    assert all(row[3] for row in run.compare(old, near))
    assert not all(row[3] for row in run.compare(old, copy.deepcopy(far)))


@real
@pytest.mark.parametrize("vehicle", ["plane", "copter"])
def test_real_flight_repeats(vehicle, tmp_path):
    from deadreckon.bench.cli import main
    assert main(["ardupilot", "--vehicle", vehicle, "--out", str(tmp_path / "a"), "--no-open"]) == 0
    r = json.loads((tmp_path / "a/report.json").read_text(encoding="utf-8"))["result"]
    assert 150 < r["unsafe_at"] < 175 and r["worst_error_m"] > 400 and not r["noticed_during_spoof"]
    assert r["control_worst_error_m"] < 10
    assert main(["ardupilot", "--repeat", str(tmp_path / "a/report.html"), "--out", str(tmp_path / "b"), "--no-open"]) == 0
