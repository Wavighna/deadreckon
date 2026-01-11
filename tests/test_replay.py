import numpy as np

from deadreckon.env import simulate

# If this changes, bump SIM_VERSION: every published number is now from a different benchmark.
GOLDEN = "3e0282b2f8c110cc25c5ca93027af0cf9ce96d36bf77b9cb2f75fe4268711ef3"


def test_golden_hash():
    (log,), _ = simulate("slow_drift", ("7",))
    assert log.sha256() == GOLDEN


def test_batch_does_not_change_a_run():
    alone, _ = simulate("slow_drift", ("7",))
    batch, _ = simulate("slow_drift", ("3", "7", "a long secret seed"))
    assert batch[1].sha256() == alone[0].sha256()
    assert len({log.sha256() for log in batch}) == 3


def test_threat_only_touches_gnss():
    (a,), _ = simulate("open_sky", ("7",))
    (b,), _ = simulate("slow_drift", ("7",))
    assert np.array_equal(a.imu, b.imu) and np.array_equal(a.align, b.align)
    assert a.sha256() != b.sha256()
