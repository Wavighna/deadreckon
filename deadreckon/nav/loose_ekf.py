"""Loose-coupled EKF: a least-squares GNSS fix corrects the inertial solution, behind a gate."""
from __future__ import annotations

import numpy as np

from ..types import Align, Flags, Gnss, Imu, Measurement, NavSolution
from .ins import INS, TAU_GNSS

SIGMA_CODE, SIGMA_SLOW, SIGMA_RATE = 0.5, 1.0, 0.05
GATE = 30.0  # chi-square, 6 degrees of freedom, about 4e-5

H = np.zeros((6, 18))
H[:3, :3] = H[:3, 15:18] = H[3:, 3:6] = np.eye(3)


def least_squares_fix(m: Gnss, ins: INS):
    """Position, velocity and the unit-noise position covariance, in NED."""
    sat = (m.sat_pos - ins.origin) @ ins.R
    vel = m.sat_vel @ ins.R
    p, clock = ins.p, 0.0
    for _ in range(3):
        los = sat - p
        rng = np.sqrt((los * los).sum(1))
        A = np.column_stack([-los / rng[:, None], np.ones(len(rng))])
        N = np.linalg.inv(A.T @ A)
        dx = N @ (A.T @ (m.pr - rng - clock))
        p, clock = p + dx[:3], clock + dx[3]
    sol = N @ (A.T @ (m.prr + (A[:, :3] * vel).sum(1)))
    return p, sol[:3], N[:3, :3]


class LooseEKF:
    """The filter most people ship. Its gate rejects jumps, and that is all it rejects."""

    def reset(self, home, t0):
        self.ins = INS()
        self.ins.reset(home, t0)
        self.t_gnss = t0

    def update(self, m: Measurement) -> NavSolution:
        if isinstance(m, Imu):
            self.ins.propagate(m)
        elif isinstance(m, Gnss) and len(m.pr) >= 4:
            self.ins.flush()
            self.on_gnss(m)
        elif isinstance(m, Align):
            self.ins.align(m)
        return self.ins.solution()

    def innovation(self, ins: INS, fix):
        p, v, N = fix
        r = np.r_[p - ins.p - ins.bn, v - ins.v]
        R = np.zeros((6, 6))
        R[:3, :3], R[3:, 3:] = SIGMA_CODE ** 2 * N, SIGMA_RATE ** 2 * N
        S = H @ ins.P @ H.T + R
        return r, S, float(r @ np.linalg.solve(S, r))

    def age_gnss_error(self, ins: INS, N, dt):
        """Gauss-Markov step for the slowly varying GNSS position error."""
        a = np.exp(-dt / TAU_GNSS)
        ins.bn = a * ins.bn
        ins.P[15:, :] *= a
        ins.P[:, 15:] *= a
        ins.P[15:, 15:] += SIGMA_SLOW ** 2 * (1 - a * a) * N

    def fix(self, m: Gnss):
        fix = least_squares_fix(m, self.ins)
        dt, self.t_gnss = m.t - self.t_gnss, m.t
        if not self.ins.P[15, 15]:  # first epoch: start at the steady state
            self.ins.P[15:, 15:] = SIGMA_SLOW ** 2 * fix[2]
        return fix, dt

    def on_gnss(self, m: Gnss):
        fix, dt = self.fix(m)
        self.age_gnss_error(self.ins, fix[2], dt)
        r, S, nis = self.innovation(self.ins, fix)
        if nis < GATE:
            self.ins.correct(r, S, H)
            self.ins.flags = Flags.NOMINAL
        else:
            self.ins.flags = Flags.COASTING
