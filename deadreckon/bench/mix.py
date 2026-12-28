"""The published mixes: how a campaign or a hunt draws its scenarios. Every draw comes from a named random stream.

A scenario is text (threats/spec.py), so whatever is drawn here can be run again by hand.
"""
from __future__ import annotations

import math

from ..rng import Stream
from ..threats import spec

# family: (relative weight, {setting: (lowest, highest, "log" or "even" or "choice")}). Settings not listed keep
# their defaults. These are what we chose to test, not how often such things happen to real aircraft.
FAULTS = {
    "drift": (4, {"accel": (0.005, 0.5, "log"), "speed": (0.5, 15, "log"), "cap": ((0, 0, 30, 100, 300, 1000), None, "choice"),
                  "heading": (0, 360, "even")}),
    "jump": (3, {"size": (5, 1000, "log"), "heading": (0, 360, "even")}),
    "replay": (3, {"delay": (1, 85, "log")}),
    "loss": (3, {"every": ((0, 0, 15, 30, 60, 120), None, "choice"), "lost": (1, 60, "log")}),
    "altitude": (2, {"accel": (0.002, 0.2, "log"), "speed": (-5, 5, "even"), "cap": ((0, 0, 50, 200), None, "choice")}),
    "gyro_bias": (2, {"size": (1, 500, "log"), "axis": ((0, 1, 2), None, "choice")}),
    "accel_bias": (2, {"size": (0.5, 100, "log"), "axis": ((0, 1, 2), None, "choice")}),
    "gyro_scale": (1, {"size": (100, 20000, "log")}),
    "gyro_stuck": (1, {"lasts": (0.02, 10, "log")}),
    "imu_noise": (1, {"times": (2, 50, "log")}),
}
HOW_MANY = (0.6, 0.3, 0.1)  # chance that one, two or three faults act together


def _draw(u, lo, hi, how):
    if how == "choice":
        return float(lo[min(int(u * len(lo)), len(lo) - 1)])
    x = math.exp(math.log(lo) + u * math.log(hi / lo)) if how == "log" else lo + u * (hi - lo)
    return float(f"{x:.3g}")


def conditions(s: Stream) -> dict:
    """Weather, airspeed, IMU quality and fault timing."""
    u = s.uniform((6,))
    return {"gust": _draw(u[0], 0.3, 3, "log"), "speed": 0.0 if u[1] < 0.5 else _draw(2 * u[1] - 1, 30, 75, "even"),
            "imu": 1.0 if u[2] < 0.85 else _draw((u[2] - 0.85) / 0.15, 1, 10, "log"),
            "start": round(_draw(u[3], 60, 180, "even")), "length": round(_draw(u[4], 20, 240, "even"))}


def faults(s: Stream) -> dict:
    """One, two or three families with their settings. No family appears twice."""
    u, names, out = s.uniform(), list(FAULTS), {}
    for _ in range(1 + (u > HOW_MANY[0]) + (u > HOW_MANY[0] + HOW_MANY[1])):
        x = s.uniform() * sum(FAULTS[f][0] for f in names)
        for f in names:
            x -= FAULTS[f][0]
            if x <= 0:
                break
        names.remove(f)
        out[f] = {k: _draw(float(s.uniform()), *how) for k, how in FAULTS[f][1].items()}
    return out


def write(parts: dict) -> str:
    """Canonical text. It is the text that is flown, so nothing is lost to rounding."""
    return spec.canonical(spec.write(parts))
