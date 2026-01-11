import numpy as np
import pytest

from deadreckon import geo
from deadreckon.nav.ins import INS
from deadreckon.truth import DT, fly
from deadreckon.types import Align, Imu


@pytest.mark.parametrize("lat, expected", [(0.0, 9.780325), (45.0, 9.806199), (90.0, 9.832185)])
def test_gravity_matches_wgs84(lat, expected):
    g = geo.gravity_ecef(geo.ecef(lat, 10.0, 0.0))
    # The model stops at J2. The missing J4 term is worth up to 1.2e-4 m/s^2, at the poles.
    assert np.linalg.norm(g) == pytest.approx(expected, abs=1.5e-4)


def test_perfect_imu_reproduces_truth():
    """The strapdown integrator and the truth model agree, so every error is a sensor error."""
    tr = fly(("strapdown",), 450.0)
    ins = INS()
    ins.reset(tr.home[0], 0.0)
    ins.align(Align(0.0, tr.p[0, 0], tr.v[0, 0], tr.q[0, 0], np.eye(9) * 1e-12))
    for k in range(len(tr.dv)):
        ins.propagate(Imu((k + 1) * DT, DT, tr.dtheta[k, 0], tr.dv[k, 0]))
    assert np.linalg.norm(ins.p - tr.p[-1, 0]) < 0.5
    assert np.linalg.norm(ins.v - tr.v[-1, 0]) < 0.005


def test_flight_is_flyable():
    tr = fly(tuple(f"f{i}" for i in range(16)), 450.0)
    load = np.linalg.norm(tr.dv, axis=-1) / DT / 9.80665
    assert 0.4 < load.min() and load.max() < 2.0
    assert (-tr.p[..., 2]).min() > 100  # metres above home
    assert np.degrees(np.abs(tr.dtheta).max() / DT) < 90
