"""Everything around PX4's simulator, plus a real flight when DEADRECKON_SITL=1."""
import os
import signal
import struct
import subprocess
import sys

import numpy as np
import pytest

from deadreckon.ardupilot import run
from deadreckon.ardupilot.sitl import HOME, SCENARIOS, Scenario, SimulationFailed, default_mission
from deadreckon.px4 import install, sitl
from deadreckon.px4.ulog import read

real = pytest.mark.skipif(not os.environ.get("DEADRECKON_SITL"), reason="set DEADRECKON_SITL=1 to fly PX4")


def record(kind, body):
    return struct.pack("<HB", len(body), ord(kind)) + body


def test_ulog_reader(tmp_path):
    head = b"ULog\x01\x12\x35\x01" + struct.pack("<Q", 0)
    log = head + record("F", b"thing:uint64_t timestamp;float[2] x;bool ok;uint8_t[3] _padding0;")
    log += record("A", struct.pack("<BH", 0, 5) + b"thing") + record("A", struct.pack("<BH", 1, 6) + b"other")
    row = lambda t, a, b, ok: record("D", struct.pack("<HQff?", 5, t, a, b, ok))
    log += row(10, 1, 2, True) + record("L", b"6" + struct.pack("<Q", 12) + b"hello\t") + record("D", struct.pack("<H", 6) + b"zz")
    log += record("O", b"\x01\x00") + row(20, 3, 4, False) + row(30, 5, 6, True)[:9]
    path = tmp_path / "x.ulg"
    path.write_bytes(log)
    topics, messages, dropouts = read(path, {"thing"})
    x = topics["thing", 0]
    assert set(topics) == {("thing", 0)} and messages == [(12, "hello")] and dropouts == 1
    assert x["timestamp"].tolist() == [10, 20] and x["x"].tolist() == [[1, 2], [3, 4]] and x["ok"].tolist() == [True, False]
    (tmp_path / "bad").write_bytes(b"nope")
    with pytest.raises(ValueError):
        read(tmp_path / "bad", {"thing"})


def test_both_autopilots_fly_the_same_mission():
    text = default_mission("plane")
    theirs = [r.split() for r in text.splitlines()[2:]]
    ours = [r.split() for r in sitl._mission(text, HOME).splitlines()]
    assert [(r[3], r[8], r[9]) for r in theirs] == [(r[0], r[1], r[2]) for r in ours]
    assert ours[-1][0] == "177" and float(ours[-1][4]) == 1  # ArduPilot counts home as item 0, PX4 does not
    with pytest.raises(SimulationFailed, match="command 31"):
        sitl._mission("QGC WPL 110\nhome\n1 0 3 31 0 0 0 0 1 2 3 1\n", HOME)


def test_inputs_decide_the_fingerprint(tmp_path):
    def digest(vehicle="plane", scenario=SCENARIOS["slow_drift"], params=(), seed=1):
        return sitl.prepare(tmp_path / "w", vehicle, scenario, default_mission("plane"), dict(params), seed)
    assert digest() == digest()
    all_of_them = {digest(), digest("copter"), digest(scenario=SCENARIOS["jump"]), digest(params={"EKF2_GPS_P_GATE": 3}), digest(seed=2)}
    assert len(all_of_them) == 5
    settings = (tmp_path / "w" / "bin" / "px4-rc.sihsim").read_text()
    assert settings.index("MIS_TKO_LAND_REQ") < settings.index("simulator_sih start")


def test_what_a_simulator_cannot_do_is_said_not_skipped(tmp_path):
    assert "gyro_bias" in run.supported("ardupilot") and "gyro_bias" not in run.supported("px4")
    with pytest.raises(SimulationFailed, match="cannot produce"):
        sitl.prepare(tmp_path / "w", "plane", Scenario(faults=(("gyro_bias", 1.0),)), default_mission("plane"), {})


def test_hardware_parameters_are_left_out():
    used, ignored = sitl.split_params({"EKF2_GPS_P_GATE": 5, "EKF2_HGT_REF": 1, "COM_POS_FS_EPH": 5, "NAV_RCL_ACT": 2,
                                       "EKF2_GPS_POS_X": 1, "EKF2_GPS_DELAY": 110, "CAL_ACC0_ID": 1, "MC_ROLLRATE_P": 1})
    assert set(used) == {"EKF2_GPS_P_GATE", "EKF2_HGT_REF", "COM_POS_FS_EPH", "NAV_RCL_ACT"} and len(ignored) == 4


def test_a_changed_module_is_never_tested_with_an_old_build(tmp_path, monkeypatch):
    before = install.module_hash()
    (tmp_path / "module").mkdir()
    (tmp_path / "module" / "x.cpp").write_text("changed")
    monkeypatch.setattr(install, "DATA", tmp_path)
    assert install.module_hash() != before


@real
def test_px4_believes_a_slow_drift_and_its_control_does_not_drift(tmp_path):
    from deadreckon.bench.cli import main
    assert main(["px4", "--vehicle", "copter", "--no-open", "--out", str(tmp_path / "r")]) == 0
    import json
    r = json.loads((tmp_path / "r" / "report.json").read_text())["result"]
    assert r["believed_fraction"] > 0.95 and r["worst_error_m"] == pytest.approx(495, abs=10)
    assert r["control_worst_error_m"] < 3 and np.isfinite(r["claimed_95_at_worst_m"])
    assert main(["px4", "--repeat", str(tmp_path / "r" / "report.json"), "--no-open", "--out", str(tmp_path / "again")]) == 0


def stand_in(monkeypatch):
    """Runs the "PX4 binary" as a Python script in a real child process: Windows cannot start a #! file."""
    popen = subprocess.Popen

    def start(cmd, *, env, **kw):
        if os.name == "nt":  # Python needs this to start there, and fly() passes on only what PX4 needs
            env = {**env, "SYSTEMROOT": os.environ["SYSTEMROOT"]}
        return popen([sys.executable, *cmd], env=env, **kw)

    monkeypatch.setattr(sitl.subprocess, "Popen", start)
    if os.name == "nt":  # no process groups; fly() has already terminated the child itself by then
        monkeypatch.setattr(os, "killpg", lambda pid, sig: None, raising=False)
        monkeypatch.setattr(signal, "SIGKILL", signal.SIGTERM, raising=False)


def test_a_simulation_that_goes_quiet_is_discarded_and_counted(tmp_path, monkeypatch):
    """PX4's simulated timers can stop for good. Such a flight must be repeated, never judged."""
    from deadreckon.px4 import sitl
    root = tmp_path / "build"
    (root / "bin").mkdir(parents=True)
    (root / "etc" / "init.d-posix").mkdir(parents=True)
    (root / "etc" / "init.d-posix" / "rcS").write_text("")
    fake = root / "bin" / "px4"
    stand_in(monkeypatch)
    quiet = ("import pathlib, time\npathlib.Path({!r}).write_text({!r})\n"
             "print('Startup script returned successfully', flush=True)\ntime.sleep(60)\n")
    fake.write_text(quiet.format("progress.txt", "12.0\n"), encoding="utf-8")
    monkeypatch.setattr(sitl, "SILENCE", 0.5)
    monkeypatch.setattr(sitl, "ATTEMPTS", 2)
    monkeypatch.setattr(sitl, "stalls", [])
    work = tmp_path / "w"
    sitl.prepare(work, "copter", sitl.Scenario(), default_mission("copter"), {})
    with pytest.raises(SimulationFailed, match="stalled 2 times"):
        sitl.fly(fake, work, "copter", sitl.HOME)
    assert sitl.stalls == ["PX4's simulation went quiet 12.0 s in"] * 2
    said = "simulator stalled: its barometer or compass stopped publishing"
    fake.write_text(quiet.format("result.txt", said + "\n"), encoding="utf-8")
    with pytest.raises(SimulationFailed, match="stalled 2 times"):
        sitl.fly(fake, work, "copter", sitl.HOME)
    assert len(sitl.stalls) == 4 and sitl.stalls[2:] == [said] * 2
