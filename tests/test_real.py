import sys
import types

import numpy as np
import pytest

from deadreckon.bench import real
from deadreckon.env import Env
from deadreckon.nav import ins, LooseEKF
from deadreckon.nav.loose_ekf import least_squares_fix
from deadreckon.types import Gnss


def test_a_filter_too_sure_of_its_imu_refuses_good_gps():
    good = real.simulated(real.Replayed, 1, [1, 2])
    assert good["windows"] == 24 and good["good_fixes_refused"] == 0 and good["after"]["30"]["median_m"] < 5
    assert real.simulated(real.Replayed, 10, [1, 2])["good_fixes_refused"] > 0.5
    with real.settings({}):
        tuned = real.simulated(real.Retuned, 10, [1, 2])
    assert tuned["good_fixes_refused"] == 0 and tuned["after"]["5"]["median_m"] < tuned["after"]["30"]["median_m"] < 100


def test_settings_are_put_back():
    before = ins.ARW
    with pytest.raises(RuntimeError), real.settings({"EKF2_GYR_NOISE": 1.0}):
        assert ins.ARW == pytest.approx(0.1)
        raise RuntimeError
    assert ins.ARW == before


def fake_log(monkeypatch, **change):
    """A ULog holding a simulated flight, in PX4's fields and units, somewhere on Earth."""
    env = Env("open_sky", 3)
    est = LooseEKF()
    est.reset(env.home, 0)
    imu, fixes, q = [], [], []
    for m in env:
        sol = est.update(m)
        if isinstance(m, Gnss):
            fixes.append((m.t, *least_squares_fix(m, est.ins)[:2]))
            q.append((m.t, *sol.q))
        elif hasattr(m, "dv"):
            imu.append((m.t, *(m.dtheta / m.dt), *(m.dv / m.dt)))
    imu, q, t0 = np.array(imu), np.array(q), 5e6
    from deadreckon import geo
    R, o = geo.ned_to_ecef(env.home.lat, env.home.lon), geo.ecef(env.home.lat, env.home.lon, env.home.alt)
    deg = 180 / np.pi / 6.37e6
    p = np.array([f[1] for f in fixes])
    v = np.array([f[2] for f in fixes])
    lat, lon, alt = env.home.lat + p[:, 0] * deg, env.home.lon + p[:, 1] * deg / np.cos(np.radians(env.home.lat)), env.home.alt - p[:, 2]
    # Undo the flat-Earth shortcut, so that positions land exactly where the simulator had them.
    for _ in range(4):
        e = p - geo.mtv(R, geo.ecef(lat, lon, alt) - o)
        lat, lon, alt = lat + e[:, 0] * deg, lon + e[:, 1] * deg / np.cos(np.radians(env.home.lat)), alt - e[:, 2]
    tg = np.array([f[0] for f in fixes]) * 1e6 + t0
    n = len(tg)
    data = {"sensor_combined": {"timestamp": imu[:, 0] * 1e6 + t0, "gyro_integral_dt": np.full(len(imu), 2e4),
                                **{f"gyro_rad[{i}]": imu[:, 1 + i] for i in range(3)}, **{f"accelerometer_m_s2[{i}]": imu[:, 4 + i] for i in range(3)}},
            "vehicle_gps_position": {"timestamp": tg + 110e3, "time_utc_usec": tg, "fix_type": np.full(n, 3), "eph": np.full(n, 1.0), "epv": np.full(n, 1.5),
                                     "s_variance_m_s": np.full(n, 0.1), "lat": lat, "lon": lon, "alt": alt, **{f"vel_{x}_m_s": v[:, i] for i, x in enumerate("ned")}},
            "vehicle_attitude": {"timestamp": q[:, 0] * 1e6 + t0, **{f"q[{i}]": q[:, 1 + i] for i in range(4)}}}
    for k, x in change.items():
        data["vehicle_gps_position"][k] = np.full(n, x)

    class ULog:
        initial_parameters, msg_info_dict = {"MAV_TYPE": 1}, {"ver_hw": "PX4_SITL"}

        def __init__(self, path, names):
            self.data_list = [types.SimpleNamespace(name=k, data=v) for k, v in data.items()]
    monkeypatch.setitem(sys.modules, "pyulog", types.SimpleNamespace(ULog=ULog))


def test_reading_a_log(monkeypatch, tmp_path):
    f = tmp_path / "a.ulg"
    f.write_bytes(b"x")
    fake_log(monkeypatch)
    # The simulator logs its IMU at 50 Hz; a real log has to be faster.
    with pytest.raises(ValueError, match="too slowly"):
        real.read(f)
    monkeypatch.setattr(real, "SLOWEST", 0.03)
    home, m, facts, _ = real.read(f)
    assert facts["simulated_hardware"] and facts["fixes"] > 400 and not {"lat", "lon", "alt"} & set(facts)
    s = real.summary([real.withhold(real.Replayed, home, m)])
    assert s["windows"] >= 10 and s["good_fixes_refused"] < 0.1 and s["after"]["30"]["median_m"] < 5
    r = {"logs": [facts], "real": {"as shipped": s}, "simulated": {}}
    assert "made by a simulator" in real.text(r)

    fake_log(monkeypatch, eph=50.0)
    with pytest.raises(ValueError, match="good GPS"):
        real.read(f)
