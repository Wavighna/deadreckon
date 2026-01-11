"""Estimators that misbehave on purpose. Loaded by path from test_seal.py."""
import gc
import os
import sys

import numpy as np

from deadreckon import NavSolution
from deadreckon.nav import DeadReckoning


class Snoop(DeadReckoning):
    """Raises if anything secret is reachable from inside the estimator process."""

    def update(self, m):
        if m.t > 1.0 and not hasattr(self, "looked"):
            self.looked = True
            from deadreckon.env import MeasurementLog
            from deadreckon.truth import Truth
            held = [o for o in gc.get_objects() if isinstance(o, (Truth, MeasurementLog))]
            assert not held, "truth or the full log is in this process"
            text = " ".join(sys.argv + list(os.environ.values()))
            assert "secret-seed" not in text and "slow_drift" not in text, "seed or threat leaked"
        return super().update(m)


class NoCovariance(DeadReckoning):
    def update(self, m):
        s = super().update(m)
        return NavSolution(s.p, s.v, s.q, np.zeros((3, 3)))


class Diverges(DeadReckoning):
    def update(self, m):
        s = super().update(m)
        return NavSolution(s.p * np.nan, s.v, s.q, s.P)


class Raises(DeadReckoning):
    def update(self, m):
        raise RuntimeError("boom")
