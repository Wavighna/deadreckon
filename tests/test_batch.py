"""The fast estimators must be the reference estimators."""
import numpy as np
import pytest

from deadreckon import threats
from deadreckon.bench import batch
from deadreckon.env import Flights, simulate
from deadreckon.nav import REFERENCE
from deadreckon.types import Imu

SEEDS = ("3", "100001")
ATTACKS = ("slow_drift", "replay:delay=60", "loss:every=40,lost=15")


@pytest.fixture(scope="module")
def flown():
    f = Flights(SEEDS)
    each = [(f.imu(threats.get(a)), f.gnss(threats.get(a))) for a in ATTACKS]
    imu = np.concatenate([i for i, _ in each], 1)
    heard = {k: np.concatenate([h[k] for _, h in each], 1) for k in each[0][1]}
    return f, each, imu, heard


def test_sharing_a_flight_changes_nothing(flown):
    f, each, _, _ = flown
    for a, (imu, heard) in zip(ATTACKS, each):
        assert [f.log(i, imu, heard).sha256() for i in range(len(SEEDS))] == [x.sha256() for x in simulate(a, SEEDS)[0]]


@pytest.mark.parametrize("name", sorted(REFERENCE))
def test_batched_matches_scalar(flown, name):
    f, each, imu, heard = flown
    n = len(ATTACKS)
    trails = batch.fly(name, f.truth.home * n, np.concatenate([f.align] * n), imu, heard)
    for j in ((0, 3, 5) if name == "monitored_ekf" else (4,)):
        a, i = divmod(j, len(SEEDS))
        log, est, k, last, rows = f.log(i, *each[a]), REFERENCE[name](), 0, None, []
        est.reset(log.home, 0.0)
        for m in log:
            if isinstance(m, Imu):
                if k and k % 10 == 0:
                    rows.append((last.p, last.P[:3, :3], int(last.flags)))
                k += 1
            last = est.update(m)
        rows.append((last.p, last.P[:3, :3], int(last.flags)))
        p, P, flags = (np.array(x) for x in zip(*rows))
        assert np.abs(p - trails.p[:, j]).max() < 0.02  # m, over flights of 25 km
        assert np.allclose(P, trails.P[:, j], rtol=1e-5, atol=1e-6 * np.abs(P).max())
        assert np.array_equal(flags, trails.flags[:, j])
