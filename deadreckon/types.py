"""The whole extension surface. Frames and units are in CONSTRAINTS.md section 2."""
from __future__ import annotations

from dataclasses import dataclass
from enum import IntFlag
from typing import Protocol, Union, runtime_checkable

import numpy as np


@dataclass(frozen=True)
class GeoPoint:
    lat: float  # degrees, WGS84
    lon: float  # degrees
    alt: float  # metres above the ellipsoid


@dataclass(frozen=True)
class Align:
    """Initial state handed over at start-up. Noisy; P is its 9x9 covariance."""
    t: float
    p: np.ndarray
    v: np.ndarray
    q: np.ndarray
    P: np.ndarray


@dataclass(frozen=True)
class Imu:
    """Increments accumulated over the dt seconds ending at t, in body axes."""
    t: float
    dt: float
    dtheta: np.ndarray  # rad
    dv: np.ndarray      # m/s, specific force only (gravity is not removed)


@dataclass(frozen=True)
class Gnss:
    """One epoch, one row per satellite. Satellite states are Earth-fixed (ECEF)."""
    t: float
    prn: np.ndarray      # (n,)
    pr: np.ndarray       # (n,) m, includes receiver clock
    prr: np.ndarray      # (n,) m/s
    sat_pos: np.ndarray  # (n,3) m
    sat_vel: np.ndarray  # (n,3) m/s


Measurement = Union[Align, Imu, Gnss]


class Flags(IntFlag):
    NOMINAL = 0
    COASTING = 1        # not using GNSS right now
    SPOOF_DETECTED = 2  # believes GNSS is lying


@dataclass(frozen=True)
class NavSolution:
    p: np.ndarray  # (3,) NED metres from home
    v: np.ndarray  # (3,) NED m/s
    q: np.ndarray  # (4,) body to NED, [w,x,y,z]
    P: np.ndarray  # 3x3, 6x6 or 9x9; required, not optional
    flags: int = Flags.NOMINAL


@runtime_checkable
class Estimator(Protocol):
    def reset(self, home: GeoPoint, t0: float) -> None: ...
    def update(self, m: Measurement) -> NavSolution: ...
