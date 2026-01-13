"""The seeded-search judging logic, tested without spawning the simulator."""
from types import SimpleNamespace

import numpy as np

from deadreckon.bench import search
from deadreckon.types import Align, Imu


def test_unsafe_run_needs_the_error_to_last():
    assert not search._unsafe_run(np.zeros(100, bool))
    blip = np.zeros(100, bool)
    blip[40:44] = True  # under a second at 5 Hz
    assert not search._unsafe_run(blip)
    blip[40:50] = True  # two seconds
    assert search._unsafe_run(blip)


class DriftingEst:
    """Believes it is drifting east at a fixed rate, ignoring every measurement."""
    def reset(self, home, t0):
        self.t = t0

    def update(self, m):
        if isinstance(m, Imu):
            self.t = m.t
        return SimpleNamespace(p=np.array([0.0, 20.0 * self.t, 0.0]))  # 20 m/s east of truth


class FakeLog:
    """A stand-in MeasurementLog: a home and a stream of measurements."""
    home = SimpleNamespace(lat=0.0, lon=0.0, alt=0.0)

    def __init__(self, seconds=4.0):
        self.seconds = seconds

    def __iter__(self):
        yield Align(0.0, np.zeros(3), np.zeros(3), np.array([1.0, 0, 0, 0]), np.eye(3))
        for k in range(int(self.seconds * 50)):
            yield Imu((k + 1) * 0.02, 0.02, np.zeros(3), np.zeros(3))


def test_one_flight_flags_a_drift_and_finds_the_worst_error():
    t = np.linspace(0, 4, 50)
    truth = np.zeros((50, 2))  # truth sits at the origin; the estimator runs away from it
    r = search.one_flight(DriftingEst, FakeLog(), t, truth, window=(0.0, 4.0), limit=50.0)
    assert r["unsafe"] and r["worst_error_m"] > 70  # 20 m/s * ~4 s


def test_one_flight_stays_safe_when_the_error_is_small():
    class Steady(DriftingEst):
        def update(self, m):
            if isinstance(m, Imu):
                self.t = m.t
            return SimpleNamespace(p=np.array([0.0, 1.0, 0.0]))  # always 1 m off
    t = np.linspace(0, 4, 50)
    r = search.one_flight(Steady, FakeLog(), t, np.zeros((50, 2)), (0.0, 4.0), 50.0)
    assert not r["unsafe"] and r["worst_error_m"] < 2


def test_summary_counts_and_cost():
    rows = [{"seed": "1", "unsafe": True, "worst_error_m": 500.0},
            {"seed": "2", "unsafe": False, "worst_error_m": 12.0},
            {"seed": "3", "unsafe": True, "worst_error_m": 80.0}]
    timing = {"flights": 3, "workers": 5, "wall_s": 1.0, "core_seconds": 5.0,
              "flights_per_core_s": 0.6, "million_flights_core_hours": 463.0}
    s = search.summary(rows, timing, "slow_drift", "monitored_ekf", 50.0)
    assert s["unsafe"] == 2 and s["unsafe_fraction"] == round(2 / 3, 4)
    assert s["worst_error_m"] == 500.0 and s["worst_seed"] == "1"
    assert s["unsafe_seeds"] == ["1", "3"] and s["cost"] is timing
