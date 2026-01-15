"""The GPS-loss threat: the fix disappears for a window and the aircraft coasts on inertial."""
import numpy as np

from deadreckon import threats
from deadreckon.env import simulate


def test_blackout_marks_only_the_outage_window():
    th = threats.get("gps_loss")
    seeds = ("100", "101")
    edges = th.phases(seeds)              # (N, 4): [0, start, stop, duration]
    t = np.linspace(0, th.duration, 60)
    black = th.blackout(seeds, t)         # (E, N)
    assert black.shape == (60, 2)
    for i in range(2):
        want = (t >= edges[i, 1]) & (t <= edges[i, 2])
        assert np.array_equal(black[:, i], want)
        assert black[:, i].any()          # the outage is non-empty
        assert not black[0, i] and not black[-1, i]  # signal present before and after


def test_base_threats_keep_the_signal():
    assert threats.get("slow_drift").blackout(("1",), np.array([1.0, 2.0])) is None
    assert threats.get("open_sky").blackout(("1",), np.array([1.0, 2.0])) is None


def _empty_epochs(log):
    return sum(1 for (sats, *_rest) in log.gnss if len(sats) == 0)


def test_simulate_drops_every_satellite_during_the_outage():
    seeds = ("100", "101")
    lost, _ = simulate("gps_loss", seeds)
    clear, _ = simulate("slow_drift", seeds)
    for log in lost:
        assert _empty_epochs(log) > 0     # the outage leaves epochs with no satellites
    for log in clear:
        assert _empty_epochs(log) == 0    # without an outage, some satellite is always up
