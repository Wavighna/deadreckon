"""IMU errors parameterised the way datasheets do: Allan-variance coefficients."""
from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from ..rng import gauss_markov, normals

DEG = np.pi / 180
LSB_THETA = 1e-8  # rad
LSB_V = 1e-6      # m/s


@dataclass(frozen=True)
class ImuSpec:
    arw: float           # angle random walk, rad/sqrt(s)
    vrw: float           # velocity random walk, m/s/sqrt(s)
    gyro_turn_on: float  # constant bias, rad/s, 1 sigma
    accel_turn_on: float # constant bias, m/s^2, 1 sigma
    gyro_inrun: float    # slowly wandering bias, rad/s, 1 sigma
    accel_inrun: float   # m/s^2, 1 sigma
    tau: float           # correlation time of the in-run bias, s
    scale: float         # scale-factor error, 1 sigma

    def worse(self, times):
        """The same sensor with every error this many times larger. `times` may be one number per seed."""
        times = np.asarray(times, float)
        if (times == 1).all():
            return self
        times = times[:, None] if times.ndim else times  # lines up with (steps, N, 3)
        return replace(self, **{k: getattr(self, k) * times for k in vars(self) if k != "tau"})


TACTICAL = ImuSpec(arw=0.1 * DEG / 60, vrw=0.05 / 60, gyro_turn_on=3 * DEG / 3600,
                   accel_turn_on=1e-3 * 9.80665, gyro_inrun=0.7 * DEG / 3600,
                   accel_inrun=5e-5 * 9.80665, tau=300.0, scale=2e-4)


def imu_errors(seeds, steps, dt, spec: ImuSpec, noise=None):
    """Additive increment errors, each (steps, N, 3). `noise` optionally multiplies the white part, (steps, N)."""
    out = []
    for name, walk, turn_on, inrun in (("gyro", spec.arw, spec.gyro_turn_on, spec.gyro_inrun),
                                       ("accel", spec.vrw, spec.accel_turn_on, spec.accel_inrun)):
        white = walk * np.sqrt(dt) * normals(seeds, f"{name}-white", (steps, 3))
        if noise is not None:
            white = white * noise[..., None]
        const = turn_on * normals(seeds, f"{name}-turn-on", (1, 3))
        wander = gauss_markov(normals(seeds, f"{name}-inrun", (steps, 3)), dt, spec.tau, inrun)
        out.append(white + (const + wander) * dt)
    return out


def erred(seeds, truth, spec: ImuSpec = TACTICAL, noise=None):
    """Increments with the sensor's normal errors, before rounding: dtheta and dv, each (T, N, 3)."""
    dt = truth.t[1] - truth.t[0]
    eg, ea = imu_errors(seeds, len(truth.dv), dt, spec, noise)
    kg = 1 + spec.scale * normals(seeds, "gyro-scale", (1, 3))
    ka = 1 + spec.scale * normals(seeds, "accel-scale", (1, 3))
    return truth.dtheta * kg + eg, truth.dv * ka + ea


def counts(dtheta, dv):
    """What the sensor sends: integers, (T, N, 6), delta-angle then delta-velocity."""
    return np.concatenate([np.rint(dtheta / LSB_THETA), np.rint(dv / LSB_V)], -1).astype(np.int64)

