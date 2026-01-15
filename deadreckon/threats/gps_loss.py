"""GPS loss: the satellites simply go away for a while, and the aircraft must coast on inertial.

No false signal, nothing to detect — the honest question is how far the navigation drifts before the
fix returns, and whether the filter admits the growing uncertainty. The outage reuses the same per-seed
window as the spoof threats, so a loss and a spoof over the same seed line up in time.
"""
from __future__ import annotations

import numpy as np

from .slow_drift import OpenSky


class GpsLoss(OpenSky):
    # Phase names stay the generic clean / during / after of every threat, so the scorer's phase
    # weights (keyed by name, versioned in weights.yaml) apply unchanged. The middle phase is the outage.
    def blackout(self, seeds, t):
        """(E, N) boolean, matching the sensor's epoch-by-seed layout: True where the fix is lost."""
        edges = self.phases(seeds)
        t = np.asarray(t)[:, None]  # (E, 1) against edges' (N,) -> (E, N)
        return (t >= edges[:, 1]) & (t <= edges[:, 2])
