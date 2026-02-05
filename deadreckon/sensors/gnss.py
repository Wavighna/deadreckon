"""GNSS pseudorange and range rate from a synthetic 30-satellite constellation.

Geometry is evaluated at the instant of reception: light time and Sagnac are treated as already
corrected, as in most receiver outputs. What is left is clock, slowly varying error and noise.
"""
from __future__ import annotations

import numpy as np

from .. import geo
from ..rng import gauss_markov, normals, uniforms

LSB_RANGE, LSB_RATE = 0.01, 1e-3       # m, m/s
LSB_SAT_POS, LSB_SAT_VEL = 0.125, 1e-4  # m, m/s
ORBIT_R = 26_560_000.0
ORBIT_RATE = np.sqrt(geo.GM / ORBIT_R ** 3)
INCL = np.radians(55.0)
PLANES, SLOTS = 6, 5
MASK_DEG = 10.0
SIGMA_SLOW, TAU_SLOW = 1.0, 300.0  # residual atmosphere and multipath, m
SIGMA_CODE, SIGMA_RATE = 0.5, 0.05


class Constellation:
    n = PLANES * SLOTS

    def __init__(self, seeds):
        self.epoch = uniforms(seeds, "sky", (), 0.0, 86164.0)

    def state(self, t):
        """Quantised ECEF position and velocity counts at times t: (E, N, S, 3) each."""
        plane, slot = np.divmod(np.arange(self.n), SLOTS)
        time = (np.asarray(t)[:, None] + self.epoch)[..., None]
        u = 2 * np.pi * (slot / SLOTS + plane / self.n) + ORBIT_RATE * time
        lan = 2 * np.pi * plane / PLANES - geo.OMEGA * time
        cu, su, cl, sl, ci, si = np.cos(u), np.sin(u), np.cos(lan), np.sin(lan), np.cos(INCL), np.sin(INCL)
        x, y = cu * cl - su * ci * sl, cu * sl + su * ci * cl
        pos = ORBIT_R * np.stack([x, y, su * si], -1)
        vel = ORBIT_R * np.stack([ORBIT_RATE * (-su * cl - cu * ci * sl) + geo.OMEGA * y,
                                  ORBIT_RATE * (-su * sl + cu * ci * cl) - geo.OMEGA * x,
                                  ORBIT_RATE * cu * si], -1)
        return np.rint(pos / LSB_SAT_POS).astype(np.int64), np.rint(vel / LSB_SAT_VEL).astype(np.int64)


class Sky:
    """What every receiver would hear along a true flight. `heard` adds a spoofer to it.

    Times t, and true NED p, v of shape (E, N, 3).
    """

    def __init__(self, seeds, t, p, v, home):
        lat, lon = np.array([g.lat for g in home]), np.array([g.lon for g in home])
        self.R, self.origin = geo.ned_to_ecef(lat, lon), geo.ecef(lat, lon, np.array([g.alt for g in home]))
        self.p, self.v = p, v
        con = Constellation(seeds)
        self.ps, self.vs = con.state(t)
        self.sat_p, self.sat_v = self.ps * LSB_SAT_POS, self.vs * LSB_SAT_VEL
        los, self.rng, self.rate = self._ranges(p, v)
        up = -self.R[:, :, 2]
        self.visible = (los * up[None, :, None]).sum(-1) / self.rng > np.sin(np.radians(MASK_DEG))

        e, s = len(t), con.n
        dt = t[1] - t[0]
        drift = normals(seeds, "clock-drift", (1,)) + 0.02 * np.cumsum(normals(seeds, "clock-walk", (e,)), 0)
        bias = 100 * normals(seeds, "clock-bias", (1,)) + np.cumsum(drift, 0) * dt
        slow = gauss_markov(normals(seeds, "gnss-slow", (e, s)), dt, TAU_SLOW, SIGMA_SLOW)
        self.bias, self.slow, self.drift = bias[..., None], slow, drift[..., None]
        self.code = SIGMA_CODE * normals(seeds, "gnss-code", (e, s))
        self.doppler = SIGMA_RATE * normals(seeds, "gnss-rate", (e, s))

    def _ranges(self, pn, vn, i=slice(None)):
        los = self.sat_p[:, i] - (self.origin[i] + geo.mv(self.R[i], pn))[:, :, None]
        rng = np.sqrt((los * los).sum(-1))
        rate = (los * (self.sat_v[:, i] - geo.mv(self.R[i], vn)[:, :, None])).sum(-1) / rng
        return los, rng, rate

    def heard(self, spoof=None, i=slice(None)):
        """Counts for the flights `i` (all of them, unless given a list of indices). `spoof` is an optional
        (dp, dv) pair, (E, N, 3): the false motion that a coherent spoofer adds. Every satellite is shifted
        consistently, so residual checks see nothing."""
        rng, rate = self.rng[:, i], self.rate[:, i]
        if spoof is not None:
            _, rng, rate = self._ranges(self.p[:, i] + spoof[0], self.v[:, i] + spoof[1], i)
        pr = rng + self.bias[:, i] + self.slow[:, i] + self.code[:, i]
        prr = rate + self.drift[:, i] + self.doppler[:, i]
        return {"visible": self.visible[:, i].copy(), "pr": np.rint(pr / LSB_RANGE).astype(np.int64),
                "prr": np.rint(prr / LSB_RATE).astype(np.int64), "sat_pos": self.ps[:, i], "sat_vel": self.vs[:, i]}

