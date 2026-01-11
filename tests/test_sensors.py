import numpy as np

from deadreckon import threats
from deadreckon.env import simulate
from deadreckon.nav.ins import INS
from deadreckon.nav.loose_ekf import least_squares_fix
from deadreckon.sensors import TACTICAL, imu_errors
from deadreckon.types import Gnss


def allan(rate, dt, tau):
    m = int(round(tau / dt))
    means = rate[: len(rate) // m * m].reshape(-1, m, *rate.shape[1:]).mean(1)
    return np.sqrt(0.5 * (np.diff(means, axis=0) ** 2).mean(0))


def test_white_noise_matches_datasheet():
    dt = 0.02
    gyro, accel = imu_errors(tuple(range(8)), 60_000, dt, TACTICAL)
    # At one second white noise dominates, so the Allan deviation is the random-walk coefficient.
    for err, coeff in ((gyro, TACTICAL.arw), (accel, TACTICAL.vrw)):
        assert abs(allan(err / dt, dt, 1.0).mean() / coeff - 1) < 0.05


def test_bias_matches_datasheet():
    seconds, spec = 40, TACTICAL
    gyro, accel = imu_errors(tuple(range(400)), seconds * 50, 0.02, spec)
    for err, turn_on, inrun, walk in ((gyro, spec.gyro_turn_on, spec.gyro_inrun, spec.arw),
                                      (accel, spec.accel_turn_on, spec.accel_inrun, spec.vrw)):
        expected = np.sqrt(turn_on ** 2 + inrun ** 2 + walk ** 2 / seconds)  # white noise averages down
        assert abs(err.mean(0).std() / 0.02 / expected - 1) < 0.07


def test_spoof_is_coherent():
    """The fix moves by exactly the false offset: no satellite disagrees with the others."""
    seeds = ("coherent",)
    (clean,), truth = simulate("open_sky", seeds)
    (spoofed,), _ = simulate("slow_drift", seeds)
    ins = INS()
    ins.reset(clean.home, 0.0)
    t = np.arange(1.0, 451.0)
    offset, _ = threats.get("slow_drift").spoof(seeds, t)
    gnss = [[m for m in log if isinstance(m, Gnss)] for log in (clean, spoofed)]
    for k in (50, 200, 250, 300):
        ins.p = truth.p[(k + 1) * 50, 0]
        a, b = (least_squares_fix(g[k], ins)[0] for g in gnss)
        assert np.abs(b - a - offset[k, 0]).max() < 0.05


def test_threat_timing_varies_by_seed():
    edges = threats.get("slow_drift").phases(tuple(range(50)))
    assert len(set(edges[:, 1])) > 20 and (np.diff(edges, axis=1) >= 30).all()
