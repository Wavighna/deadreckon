"""The smallest estimator that scores: trust the last GNSS-free guess, and say how unsure you are.

    deadreckon bench --seed 7 --estimator examples/my_estimator.py:ConstantVelocity
"""
import numpy as np

from deadreckon import Align, NavSolution


class ConstantVelocity:
    def reset(self, home, t0):
        self.p, self.v, self.q = np.zeros(3), np.zeros(3), np.array([1.0, 0, 0, 0])
        self.t0 = t0

    def update(self, m):
        if isinstance(m, Align):
            self.p0, self.v, self.q, self.t0 = m.p, m.v, m.q, m.t
        age = m.t - self.t0
        p = self.p0 + self.v * age
        sigma = 2.0 + 60.0 * age  # it will turn, and we would not know
        return NavSolution(p, self.v, self.q, np.eye(3) * sigma ** 2)
