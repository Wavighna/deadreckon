"""Adjustable attacks: the text describes them completely, and each does what it says and nothing else."""
import numpy as np
import pytest

from deadreckon import threats
from deadreckon.env import simulate
from deadreckon.sensors.imu import LSB_THETA, LSB_V
from deadreckon.threats import spec

SEEDS = ("1", "2")


def run(text):
    return simulate(text, SEEDS)


def test_the_text_round_trips_and_defaults_are_left_out():
    assert spec.canonical(" flight:gust=2 + jump:size=80,heading=90 ") == "jump:size=80+flight:gust=2"
    assert spec.canonical(spec.canonical("drift:cap=150")) == "drift:cap=150"


@pytest.mark.parametrize("bad", ["nope", "jump:size", "jump:volume=3", "jump:size=nan", "jump:size=1e9", "jump+jump", "", "jump:size=-1"])
def test_anything_unclear_is_refused(bad):
    with pytest.raises(ValueError):
        threats.get(bad)


def test_doing_nothing_is_exactly_the_open_sky():
    quiet = run("open_sky")[0]
    for text in ("flight", "jump:size=0", "drift:speed=0", "gyro_bias:size=0", "imu_noise:times=1"):
        assert [a.sha256() for a in run(text)[0]] == [a.sha256() for a in quiet], text


def test_gps_attacks_leave_the_imu_alone_and_the_reverse():
    quiet, _ = run("open_sky")
    for text, gps, imu in (("jump", True, False), ("altitude", True, False), ("replay", True, False), ("loss", True, False),
                           ("gyro_bias", False, True), ("accel_bias", False, True), ("gyro_stuck", False, True),
                           ("gyro_scale", False, True), ("imu_noise", False, True)):
        for a, b in zip(run(text)[0], quiet):
            same_gps = all(np.array_equal(x, y) for e, f in zip(a.gnss, b.gnss) for x, y in zip(e, f))
            assert same_gps != gps and np.array_equal(a.imu, b.imu) != imu, text


def test_nothing_changes_outside_the_attack_window():
    quiet, _ = run("open_sky")
    edges = threats.get("jump").phases(SEEDS)
    for text in ("jump+gyro_bias", "replay+accel_bias", "loss:every=20"):
        for i, (a, b) in enumerate(zip(run(text)[0], quiet)):
            for e, (x, y) in enumerate(zip(a.gnss, b.gnss)):
                if not edges[i, 1] <= e + 1 <= edges[i, 2]:
                    assert all(np.array_equal(p, q) for p, q in zip(x, y)), (text, e)
            k = np.flatnonzero((a.imu != b.imu).any(1)) * 0.02 + 0.02
            assert not len(k) or (k.min() >= edges[i, 1] - 1e-6 and k.max() <= edges[i, 2] + 1e-6)


def test_an_imu_bias_has_the_size_it_claims():
    a, b = run("gyro_bias:size=36,axis=1+accel_bias:size=2,axis=2")[0][0], run("open_sky")[0][0]
    d = (a.imu - b.imu).max(0)
    assert d[1] * LSB_THETA / 0.02 == pytest.approx(np.radians(36) / 3600, rel=0.02)
    assert d[5] * LSB_V / 0.02 == pytest.approx(2 * 9.80665e-3, rel=0.02)


def test_a_replay_repeats_what_the_sky_really_was():
    a, b = run("replay:delay=20+flight:start=100,length=60")[0][0], run("open_sky")[0][0]
    for x, y in zip(a.gnss[119], b.gnss[99]):  # t = 120 s hears t = 100 s
        assert np.array_equal(x, y)


def test_conditions_change_the_flight():
    slow, fast = (run(f"flight:speed={v}")[1] for v in (45, 75))
    assert np.hypot(*slow.v[:, 0, :2].T).mean() == pytest.approx(45, abs=2)
    assert np.hypot(*fast.v[:, 0, :2].T).mean() == pytest.approx(75, abs=2)
    calm, rough = (run(f"flight:gust={g}")[1] for g in (0, 3))
    assert np.std(np.diff(rough.v[:, 0, 0])) > np.std(np.diff(calm.v[:, 0, 0]))
