"""WGS84 and rotation maths shared by the simulator and the estimators.

Everything works on arrays with any leading batch shape.
"""
from __future__ import annotations

import numpy as np

A = 6378137.0
F = 1 / 298.257223563
E2 = F * (2 - F)
GM = 3.986004418e14
J2 = 1.082629821e-3
OMEGA = 7.292115e-5


def ecef(lat_deg, lon_deg, alt):
    lat, lon = np.radians(lat_deg), np.radians(lon_deg)
    n = A / np.sqrt(1 - E2 * np.sin(lat) ** 2)
    return np.stack([(n + alt) * np.cos(lat) * np.cos(lon),
                     (n + alt) * np.cos(lat) * np.sin(lon),
                     (n * (1 - E2) + alt) * np.sin(lat)], -1)


def ned_to_ecef(lat_deg, lon_deg):
    """Rotation whose columns are the north, east and down axes in ECEF."""
    lat, lon = np.radians(lat_deg), np.radians(lon_deg)
    sa, ca, so, co = np.sin(lat), np.cos(lat), np.sin(lon), np.cos(lon)
    z = np.zeros_like(sa)
    return np.stack([np.stack([-sa * co, -so, -ca * co], -1),
                     np.stack([-sa * so, co, -ca * so], -1),
                     np.stack([ca, z, -sa], -1)], -2)


def mv(m, v):
    """Matrix times vector without BLAS, so results do not depend on the BLAS build."""
    return np.stack([m[..., i, 0] * v[..., 0] + m[..., i, 1] * v[..., 1] + m[..., i, 2] * v[..., 2]
                     for i in range(3)], -1)


def mtv(m, v):
    return np.stack([m[..., 0, i] * v[..., 0] + m[..., 1, i] * v[..., 1] + m[..., 2, i] * v[..., 2]
                     for i in range(3)], -1)


def cross(a, b):
    return np.stack([a[..., 1] * b[..., 2] - a[..., 2] * b[..., 1],
                     a[..., 2] * b[..., 0] - a[..., 0] * b[..., 2],
                     a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]], -1)


def gravity_ecef(r):
    """Gravity including the centrifugal term, J2 model."""
    x, y, z = r[..., 0], r[..., 1], r[..., 2]
    r2 = x * x + y * y + z * z
    k = GM / (r2 * np.sqrt(r2))
    j = 1.5 * J2 * A * A / r2
    s = 5 * z * z / r2
    return np.stack([-k * x * (1 + j * (1 - s)) + OMEGA ** 2 * x,
                     -k * y * (1 + j * (1 - s)) + OMEGA ** 2 * y,
                     -k * z * (1 + j * (3 - s))], -1)


def gravity_ned(p, home_ecef, R):
    return mtv(R, gravity_ecef(home_ecef + mv(R, p)))


def earth_rate_ned(R):
    return OMEGA * R[..., 2, :]


def qmul(a, b):
    aw, ax, ay, az = (a[..., i] for i in range(4))
    bw, bx, by, bz = (b[..., i] for i in range(4))
    return np.stack([aw * bw - ax * bx - ay * by - az * bz,
                     aw * bx + ax * bw + ay * bz - az * by,
                     aw * by - ax * bz + ay * bw + az * bx,
                     aw * bz + ax * by - ay * bx + az * bw], -1)


def qconj(q):
    return q * np.array([1.0, -1.0, -1.0, -1.0])


def qexp(rv):
    """Rotation vector to quaternion."""
    a = np.sqrt(rv[..., 0] ** 2 + rv[..., 1] ** 2 + rv[..., 2] ** 2)
    small = a < 1e-9
    k = np.where(small, 0.5, np.sin(a / 2) / np.where(small, 1.0, a))
    return np.concatenate([np.cos(a / 2)[..., None], k[..., None] * rv], -1)


def qlog(q):
    """Quaternion to rotation vector, for rotations well below 180 degrees."""
    q = np.where(q[..., :1] < 0, -q, q)
    s = np.sqrt(q[..., 1] ** 2 + q[..., 2] ** 2 + q[..., 3] ** 2)
    small = s < 1e-12
    k = np.where(small, 2.0, 2 * np.arctan2(s, q[..., 0]) / np.where(small, 1.0, s))
    return k[..., None] * q[..., 1:]


def qrot(q):
    """Quaternion to rotation matrix."""
    w, x, y, z = (q[..., i] for i in range(4))
    return np.stack([
        np.stack([1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)], -1),
        np.stack([2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)], -1),
        np.stack([2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)], -1)], -2)


def qeuler(roll, pitch, yaw):
    cr, sr = np.cos(roll / 2), np.sin(roll / 2)
    cp, sp = np.cos(pitch / 2), np.sin(pitch / 2)
    cy, sy = np.cos(yaw / 2), np.sin(yaw / 2)
    return np.stack([cr * cp * cy + sr * sp * sy, sr * cp * cy - cr * sp * sy,
                     cr * sp * cy + sr * cp * sy, cr * cp * sy - sr * sp * cy], -1)
