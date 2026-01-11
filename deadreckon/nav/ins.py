"""Strapdown inertial navigation with an 18-state error covariance.

Error state, truth minus estimate, all in NED:
    0:3 position, 3:6 velocity, 6:9 attitude, 9:12 gyro bias, 12:15 accel bias,
    15:18 slowly varying GNSS position error
"""
from __future__ import annotations

import copy

import numpy as np

from .. import geo
from ..types import Align, Flags, Imu, NavSolution

DEG = np.pi / 180

# Datasheet values an integrator would be given for this IMU and receiver.
ARW, VRW = 0.1 * DEG / 60, 0.05 / 60
GYRO_BIAS, ACCEL_BIAS = 3.1 * DEG / 3600, 1.0e-3 * 9.80665
GYRO_INRUN, ACCEL_INRUN, TAU_INRUN = 0.7 * DEG / 3600, 5e-5 * 9.80665, 300.0
SCALE = 2e-4
TAU_GNSS = 300.0


def skew(a):
    return np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])


def exp_so3(rv):
    """Rotation matrix for a small rotation vector (fourth-order series)."""
    x, y, z = rv
    a2 = x * x + y * y + z * z
    s, c = 1 - a2 / 6 * (1 - a2 / 20), 0.5 - a2 / 24
    return np.array([[1 - c * (y * y + z * z), c * x * y - s * z, c * x * z + s * y],
                     [c * x * y + s * z, 1 - c * (x * x + z * z), c * y * z - s * x],
                     [c * x * z - s * y, c * y * z + s * x, 1 - c * (x * x + y * y)]])


def to_quat(C):
    w = np.sqrt(max(0.0, 1 + C[0, 0] + C[1, 1] + C[2, 2])) / 2
    if w > 0.1:
        k = 0.25 / w
        return np.array([w, k * (C[2, 1] - C[1, 2]), k * (C[0, 2] - C[2, 0]), k * (C[1, 0] - C[0, 1])])
    i = int(np.argmax(np.diag(C)))
    j, k = (i + 1) % 3, (i + 2) % 3
    s = 2 * np.sqrt(1 + C[i, i] - C[j, j] - C[k, k])
    q = np.empty(4)
    q[0], q[1 + i] = (C[k, j] - C[j, k]) / s, s / 4
    q[1 + j], q[1 + k] = (C[j, i] + C[i, j]) / s, (C[k, i] + C[i, k]) / s
    return q


class INS:
    cov_every = 10  # IMU samples per covariance step

    def reset(self, home, t0):
        self.R = geo.ned_to_ecef(home.lat, home.lon)
        self.origin = geo.ecef(home.lat, home.lon, home.alt)
        self.w = geo.earth_rate_ned(self.R)
        self.W = skew(self.w)
        self.p, self.v, self.C = np.zeros(3), np.zeros(3), np.eye(3)
        self.bg, self.ba, self.bn = np.zeros(3), np.zeros(3), np.zeros(3)
        self.P = np.diag(np.r_[np.full(3, 1e4), np.full(3, 1e4), np.full(3, 1.0),
                               np.full(3, GYRO_BIAS ** 2), np.full(3, ACCEL_BIAS ** 2), np.zeros(3)])
        self.flags = Flags.NOMINAL
        self._clear()

    def _clear(self):
        self._n, self._dt, self._dvn, self._turn = 0, 0.0, np.zeros(3), 0.0
        self.g = geo.gravity_ned(self.p, self.origin, self.R)
        self._Cw = exp_so3(-self.w * 0.02)
        self._Cw_dt = 0.02

    def fork(self):
        """An independent copy, including everything learned so far."""
        return copy.deepcopy(self)

    def align(self, m: Align):
        self.p, self.v, self.C = m.p.copy(), m.v.copy(), geo.qrot(m.q)
        self.P[:9, :] = 0
        self.P[:, :9] = 0
        self.P[:9, :9] = m.P
        self._clear()

    def propagate(self, m: Imu):
        dt = m.dt
        if dt != self._Cw_dt:
            self._Cw, self._Cw_dt = exp_so3(-self.w * dt), dt
        dth = m.dtheta - self.bg * dt
        dv = m.dv - self.ba * dt
        dvn = self.C @ (dv + 0.5 * cross(dth, dv))
        v0 = self.v
        self.v = v0 + dvn + (self.g - 2 * cross(self.w, v0)) * dt
        self.p = self.p + 0.5 * dt * (v0 + self.v)
        self.C = self._Cw @ self.C @ exp_so3(dth)
        self._n += 1
        self._dt += dt
        self._dvn += dvn
        self._turn += abs(dth[0]) + abs(dth[1]) + abs(dth[2])
        if self._n >= self.cov_every:
            self.flush()

    # Accelerate, NumPy's BLAS on macOS, raises spurious floating-point flags in matmul. Solutions
    # are checked for finiteness by the runner, so a real problem still voids the run.
    @np.errstate(all="ignore")
    def flush(self):
        """Bring the covariance up to the current time."""
        dt = self._dt
        if dt == 0:
            return
        F = np.zeros((18, 18))
        F[0:3, 3:6] = np.eye(3) * dt
        F[3:6, 6:9] = -skew(self._dvn)
        F[3:6, 3:6] = -2 * self.W * dt
        schuler = 9.8 / 6.37e6
        F[3, 0] = F[4, 1] = -schuler * dt
        F[5, 2] = 2 * schuler * dt
        F[3:6, 12:15] = -self.C * dt
        F[6:9, 6:9] = -self.W * dt
        F[6:9, 9:12] = -self.C * dt
        Phi = np.eye(18) + F + 0.5 * F @ F
        P = Phi @ self.P @ Phi.T
        d = np.zeros(18)
        d[3:6] = VRW ** 2 * dt + (SCALE * np.abs(self._dvn).max()) ** 2
        d[6:9] = ARW ** 2 * dt + (SCALE * self._turn) ** 2
        d[9:12] = 2 * GYRO_INRUN ** 2 * dt / TAU_INRUN
        d[12:15] = 2 * ACCEL_INRUN ** 2 * dt / TAU_INRUN
        P[np.arange(18), np.arange(18)] += d
        self.P = 0.5 * (P + P.T)
        # Re-orthonormalise the attitude and refresh gravity.
        self.C = 1.5 * self.C - 0.5 * self.C @ self.C.T @ self.C
        self._clear()

    @np.errstate(all="ignore")
    def correct(self, r, S, H):
        """Kalman update with innovation r, its covariance S and observation matrix H."""
        K = np.linalg.solve(S, H @ self.P).T
        x = K @ r
        R = S - H @ self.P @ H.T
        A = np.eye(18) - K @ H
        self.P = A @ self.P @ A.T + K @ R @ K.T
        self.P = 0.5 * (self.P + self.P.T)
        self.p, self.v = self.p + x[0:3], self.v + x[3:6]
        self.C = exp_so3(x[6:9]) @ self.C
        self.bg, self.ba, self.bn = self.bg + x[9:12], self.ba + x[12:15], self.bn + x[15:18]

    def solution(self):
        return NavSolution(self.p, self.v, to_quat(self.C), self.P[:9, :9], int(self.flags))


def cross(a, b):
    return np.array([a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]])
