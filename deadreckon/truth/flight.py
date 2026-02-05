"""Seeded 6-DoF fixed-wing trajectories and the IMU increments that exactly produce them.

A guidance loop flies a loop of waypoints with bank, climb and speed lags plus turbulence.
Specific force and body rate are then derived from the resulting motion, including gravity and
Earth rotation, so a perfect strapdown integration of a perfect IMU returns to the truth.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .. import geo
from ..rng import gauss_markov, normals, uniforms
from ..types import GeoPoint

DT = 0.02  # IMU period, s
SUB = 2    # truth steps per IMU sample
G = 9.80665
WAYPOINTS = 7


@dataclass(frozen=True)
class Truth:
    t: np.ndarray       # (T+1,)
    p: np.ndarray       # (T+1, N, 3) NED m
    v: np.ndarray       # (T+1, N, 3) NED m/s
    q: np.ndarray       # (T+1, N, 4) body to NED
    dtheta: np.ndarray  # (T, N, 3) ideal increments ending at t[1:]
    dv: np.ndarray      # (T, N, 3)
    home: tuple         # N GeoPoints


def _wrap(a):
    return a - 2 * np.pi * np.round(a / (2 * np.pi))


def _route(seeds):
    """An irregular loop of waypoints that starts and ends near home."""
    u = uniforms(seeds, "route", (WAYPOINTS, 3))
    start = uniforms(seeds, "route-start", (2,))
    turn = np.where(start[:, 1] < 0.5, -1.0, 1.0)[:, None]
    ang = 2 * np.pi * (np.arange(WAYPOINTS) + 0.45 * (u[..., 0] - 0.5)) / WAYPOINTS
    rad = 2300 + 1500 * u[..., 1]
    ang = 2 * np.pi * start[:, :1] + turn * ang
    ring = np.stack([rad * np.cos(ang), rad * np.sin(ang)], -1)
    wp = ring - ring[:, :1]  # the first waypoint is home
    alt = 350 + 350 * u[..., 2]
    return wp, alt


def fly(seeds, duration: float, gusts=1.0, speed=0.0) -> Truth:
    """`gusts` scales the turbulence. `speed` fixes the commanded airspeed; 0 lets it vary by seed. Each is
    one number, or one per seed."""
    n = len(seeds)
    h = DT / SUB
    steps = int(round(duration / DT)) * SUB
    idx = np.arange(n)

    place = uniforms(seeds, "home", (3,))
    lat, lon = -55 + 110 * place[:, 0], -180 + 360 * place[:, 1]
    alt0 = 500 * place[:, 2]

    wp, walt = _route(seeds)
    target = np.ones(n, int)
    speed_cmd = uniforms(seeds, "speed", (), 48, 60)
    speed_cmd = np.where(np.asarray(speed) > 0, speed, speed_cmd)

    # Turbulence: Gauss-Markov, smoothed again so that body rates stay finite.
    gust = gauss_markov(normals(seeds, "gust", (steps + 1, 4)), h, 1.5, 1.0)
    for k in range(1, len(gust)):
        gust[k] = gust[k - 1] + (gust[k] - gust[k - 1]) * (h / 0.25)
    if np.any(np.asarray(gusts) != 1):
        gust *= np.broadcast_to(gusts, (n,))[:, None]

    pn, pe, up = np.zeros(n), np.zeros(n), walt[:, 0].copy()
    V = speed_cmd.copy()
    d = wp[idx, target]
    chi = np.arctan2(d[:, 1], d[:, 0])
    gamma, phi, phid = np.zeros(n), np.zeros(n), np.zeros(n)

    P = np.empty((steps + 1, n, 3))
    S = np.empty((steps + 1, n, 4))  # V, chi, gamma, phi
    vn = ve = vu = None
    for k in range(steps + 1):
        cg = np.cos(gamma)
        n1, e1, u1 = V * cg * np.cos(chi), V * cg * np.sin(chi), V * np.sin(gamma)
        if k:
            pn = pn + 0.5 * h * (vn + n1)
            pe = pe + 0.5 * h * (ve + e1)
            up = up + 0.5 * h * (vu + u1)
        vn, ve, vu = n1, e1, u1
        P[k, :, 0], P[k, :, 1], P[k, :, 2] = pn, pe, -up
        S[k, :, 0], S[k, :, 1], S[k, :, 2], S[k, :, 3] = V, chi, gamma, phi

        dn, de = wp[idx, target, 0] - pn, wp[idx, target, 1] - pe
        target = np.where(dn * dn + de * de < 350.0 ** 2, (target + 1) % WAYPOINTS, target)
        err = _wrap(np.arctan2(de, dn) - chi)
        phi_cmd = np.clip(1.2 * err, -0.6, 0.6)
        gamma_cmd = np.clip(0.004 * (walt[idx, target] - up), -0.1, 0.1)
        phid = phid + h * (4.0 * (phi_cmd - phi) - 3.2 * phid)
        phi = phi + h * phid
        gamma = gamma + h * (gamma_cmd - gamma) / 2.0
        chi = chi + h * G * np.tan(phi) / V
        V = V + h * ((speed_cmd - V) / 5.0 + 0.4 * gust[k, :, 0])

    V, chi, gamma, phi = (S[..., i] for i in range(4))
    vel = np.stack([V * np.cos(gamma) * np.cos(chi), V * np.cos(gamma) * np.sin(chi),
                    -V * np.sin(gamma)], -1)
    aoa = 0.05 / np.cos(phi) + 0.006 * gust[..., 1]
    q = geo.qeuler(phi + 0.012 * gust[..., 2], gamma + aoa * np.cos(phi), chi + 0.006 * gust[..., 3])

    # Invert the navigation equations to get what an ideal IMU would have measured.
    home = geo.ecef(lat, lon, alt0)
    R = geo.ned_to_ecef(lat, lon)
    w = geo.earth_rate_ned(R)
    pm, vm = 0.5 * (P[1:] + P[:-1]), 0.5 * (vel[1:] + vel[:-1])
    dv_n = vel[1:] - vel[:-1] + h * (2 * geo.cross(np.broadcast_to(w, vm.shape), vm)
                                     - geo.gravity_ned(pm, home, R))
    step = geo.qmul(geo.qconj(q[:-1]), geo.qmul(np.broadcast_to(geo.qexp(w * h), q[1:].shape), q[1:]))
    dth = geo.qlog(step)

    # Combine sub-steps the way real IMUs do, with coning and sculling compensation: the exact
    # rotation over the sample, and velocity change referred to the attitude halfway through it.
    dth = dth.reshape(steps // SUB, SUB, n, 3)
    dv_n = dv_n.reshape(steps // SUB, SUB, n, 3)
    turn = geo.qexp(dth[:, 0])
    for i in range(1, SUB):
        turn = geo.qmul(turn, geo.qexp(dth[:, i]))
    dtheta = geo.qlog(turn)
    q_mid = geo.qmul(q[:-1:SUB], geo.qexp(0.5 * dtheta))
    dv = geo.mtv(geo.qrot(q_mid), dv_n.sum(1))

    return Truth(t=np.arange(steps // SUB + 1) * DT, p=P[::SUB], v=vel[::SUB], q=q[::SUB],
                 dtheta=dtheta, dv=dv,
                 home=tuple(GeoPoint(float(a), float(b), float(c)) for a, b, c in zip(lat, lon, alt0)))
