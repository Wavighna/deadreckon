from __future__ import annotations

import numpy as np

from ..rng import uniforms


class OpenSky:
    """The control: nothing happens. Same length and phases, so results compare directly."""
    duration = 450.0
    phase_names = ("clean", "drift", "release")

    def phases(self, seeds):
        """Phase edges in whole seconds, (N, 4). Drawn per seed so that no estimator can
        hard-code when to stop trusting GNSS."""
        u = uniforms(seeds, "phase-times", (2,))
        start = np.rint(90 + 60 * u[:, 0])
        stop = start + np.rint(210 + 60 * u[:, 1])
        return np.stack([np.zeros_like(start), start, stop, np.full_like(start, self.duration)], -1)

    def spoof(self, seeds, t):
        return None

    def blackout(self, seeds, t):
        """(E, N) boolean of epochs where the fix is lost; None means the signal is always present."""
        return None

    # What the parametrised attacks in spec.py can also change. Nothing, here.
    conditions = {"gust": 1.0, "speed": 0.0, "imu": 1.0}

    def rewind(self, seeds, t):
        return None

    def extra_noise(self, seeds, t):
        return None

    def imu_fault(self, seeds, t, dt, dtheta, dv):
        pass


class SlowDrift(OpenSky):
    """A coherent spoofer walks the position away gently enough to pass every innovation gate.

    The false offset starts at zero, accelerates at 1-4 cm/s^2 up to 2-5 m/s, then the spoofer
    switches off and the authentic signal comes back.
    """

    def spoof(self, seeds, t):
        u = uniforms(seeds, "slow-drift", (3,))
        heading, acc, top = 2 * np.pi * u[:, 0], 0.01 + 0.03 * u[:, 1], 2 + 3 * u[:, 2]
        edges = self.phases(seeds)
        t = np.asarray(t)[:, None]
        tau = np.clip(t - edges[:, 1], 0, None)
        ramp = top / acc
        dist = np.where(tau < ramp, 0.5 * acc * tau ** 2, top * (tau - 0.5 * ramp))
        rate = np.minimum(acc * tau, top)
        on = t <= edges[:, 2]
        axis = np.stack([np.cos(heading), np.sin(heading), np.zeros_like(heading)], -1)
        return (dist * on)[..., None] * axis, (rate * on)[..., None] * axis
