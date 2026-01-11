"""Initial alignment: the handover every inertial system needs before it can start."""
from __future__ import annotations

import numpy as np

from .. import geo
from ..rng import normals

SIGMA = np.array([1.5, 1.5, 2.0, 0.05, 0.05, 0.05, 5e-4, 5e-4, 3e-3])  # p, v, tilt/heading
LSB = 1e-7


def align(seeds, truth):
    """Integer counts, (N, 10): position, velocity, quaternion."""
    e = SIGMA * normals(seeds, "align", (1, 9))[0]
    q = geo.qmul(geo.qexp(e[:, 6:]), truth.q[0])
    x = np.concatenate([truth.p[0] + e[:, :3], truth.v[0] + e[:, 3:6], q], -1)
    return np.rint(x / LSB).astype(np.int64)
