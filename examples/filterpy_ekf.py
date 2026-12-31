"""A navigation filter built on a third-party library, FilterPy, connected to deadreckon.

    pip install "deadreckon[examples] @ git+https://github.com/Wavighna/deadreckon.git"
    deadreckon bench --seed 7 --estimator examples/filterpy_ekf.py:FilterpyEKF

FilterPy (Roger Labbe, MIT licence, version 1.4.5) supplies the Kalman predict and update. This file
supplies what every integration has to: strapdown inertial navigation, a GNSS fix from pseudoranges, and
the 15 error states that join them (position, velocity, attitude, gyro bias, accelerometer bias). It
shares no code with deadreckon's own filters, only its map projection in `deadreckon.geo`.

`Ungated` is the same filter without an innovation check: a real "before" for the release comparison in
docs/release-gate.md.
"""
import numpy as np
from filterpy.kalman import KalmanFilter

from deadreckon import Align, Gnss, Imu, NavSolution, geo

DEG, G = np.pi / 180, 9.80665
STEP = 10  # IMU samples per covariance step
ARW, VRW = 0.1 * DEG / 60, 0.05 / 60        # rad/sqrt(s), m/s/sqrt(s): the IMU's datasheet
GYRO_BIAS, ACCEL_BIAS = 3.1 * DEG / 3600, 1e-3 * G
SCALE = 2e-4                                # error proportional to motion
SIGMA_PR, SIGMA_PRR = 1.2, 0.05             # m and m/s for one satellite
SIGMA_SLOW = 1.0                            # m; GNSS error that lasts minutes, which averaging cannot remove


def skew(a):
    return np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])


def rotation(rv):
    """Rodrigues' formula."""
    angle = np.linalg.norm(rv)
    K = skew(rv)
    if angle < 1e-9:
        return np.eye(3) + K
    return np.eye(3) + np.sin(angle) / angle * K + (1 - np.cos(angle)) / angle ** 2 * K @ K


def quaternion(C):
    """[w, x, y, z] from the largest eigenvector, which is safe at any attitude."""
    K = np.array([[np.trace(C), C[2, 1] - C[1, 2], C[0, 2] - C[2, 0], C[1, 0] - C[0, 1]], [0] * 4, [0] * 4, [0] * 4], float)
    K[1:, 1:] = C + C.T - np.eye(3) * np.trace(C)
    K[1:, 0] = K[0, 1:]
    q = np.linalg.eigh(K)[1][:, -1]
    return q if q[0] >= 0 else -q


class FilterpyEKF:
    gate = 25.0  # chi-square with 6 degrees of freedom, about 3 in 10,000

    def reset(self, home, t0):
        self.R, self.origin = geo.ned_to_ecef(home.lat, home.lon), geo.ecef(home.lat, home.lon, home.alt)
        self.earth = geo.earth_rate_ned(self.R)
        self.p, self.v, self.C = np.zeros(3), np.zeros(3), np.eye(3)
        self.bg, self.ba, self.slow = np.zeros(3), np.zeros(3), np.zeros((3, 3))
        self.kf = KalmanFilter(dim_x=15, dim_z=6)
        self.kf.H = np.zeros((6, 15))
        self.kf.H[:3, :3] = self.kf.H[3:, 3:6] = np.eye(3)
        self.clear()

    def clear(self):
        self.n, self.dt, self.moved, self.turned = 0, 0.0, np.zeros(3), 0.0

    def update(self, m):
        if isinstance(m, Align):
            self.p, self.v, self.C = m.p.copy(), m.v.copy(), geo.qrot(m.q)
            self.kf.P = np.diag(np.r_[np.zeros(9), np.full(3, GYRO_BIAS ** 2), np.full(3, ACCEL_BIAS ** 2)])
            self.kf.P[:9, :9] = m.P
        elif isinstance(m, Imu):
            self.inertial(m)
            if self.n == STEP:
                self.covariance()
        elif isinstance(m, Gnss) and len(m.pr) >= 4:
            self.covariance()
            self.satellites(m)
        P = self.kf.P[:3, :3] + self.slow
        return NavSolution(self.p, self.v, quaternion(self.C), 0.5 * (P + P.T))

    def inertial(self, m):
        turn, push = m.dtheta - self.bg * m.dt, m.dv - self.ba * m.dt
        dv = self.C @ rotation(turn / 2) @ push  # attitude halfway through the step
        g = geo.gravity_ned(self.p, self.origin, self.R)
        old = self.v
        self.v = old + dv + (g - 2 * np.cross(self.earth, old)) * m.dt
        self.p = self.p + (old + self.v) / 2 * m.dt
        self.C = rotation(-self.earth * m.dt) @ self.C @ rotation(turn)
        self.n, self.dt = self.n + 1, self.dt + m.dt
        self.moved, self.turned = self.moved + dv, self.turned + np.abs(turn).sum()

    def covariance(self):
        if not self.n:
            return
        dt, F = self.dt, np.eye(15)
        F[:3, 3:6] = np.eye(3) * dt
        F[3:6, 6:9] = -skew(self.moved)
        F[3:6, 12:15] = F[6:9, 9:12] = -self.C * dt
        F[:3, 6:9] = -skew(self.moved) * dt / 2
        q = np.zeros(15)
        q[3:6] = VRW ** 2 * dt + (SCALE * np.abs(self.moved).max()) ** 2
        q[6:9] = ARW ** 2 * dt + (SCALE * self.turned) ** 2
        q[9:12], q[12:15] = (GYRO_BIAS * 0.02) ** 2 * dt, (ACCEL_BIAS * 0.005) ** 2 * dt
        self.kf.predict(F=F, Q=np.diag(q))
        u = np.linalg.svd(self.C)
        self.C = u[0] @ u[2]  # undo rounding: the nearest rotation
        self.clear()

    def satellites(self, m):
        sat, vel = (m.sat_pos - self.origin) @ self.R, m.sat_vel @ self.R
        p, clock = self.p, 0.0
        for _ in range(4):
            away = p - sat
            distance = np.linalg.norm(away, axis=1)
            A = np.column_stack([away / distance[:, None], np.ones(len(distance))])
            step = np.linalg.lstsq(A, m.pr - distance - clock, rcond=None)[0]
            p, clock = p + step[:3], clock + step[3]
        v = np.linalg.lstsq(A, m.prr + (A[:, :3] * vel).sum(1), rcond=None)[0][:3]
        N = np.linalg.inv(A.T @ A)[:3, :3]
        self.slow = SIGMA_SLOW ** 2 * N
        R = np.zeros((6, 6))
        R[:3, :3], R[3:, 3:] = SIGMA_PR ** 2 * N, SIGMA_PRR ** 2 * N
        z = np.r_[p - self.p, v - self.v]
        S = self.kf.H @ self.kf.P @ self.kf.H.T + R
        if self.gate and z @ np.linalg.solve(S, z) > self.gate:
            return
        self.kf.x = np.zeros((15, 1))
        self.kf.update(z, R=R)
        x = self.kf.x.ravel()
        self.p, self.v, self.C = self.p + x[:3], self.v + x[3:6], rotation(x[6:9]) @ self.C
        self.bg, self.ba = self.bg + x[9:12], self.ba + x[12:15]


class Ungated(FilterpyEKF):
    gate = None
