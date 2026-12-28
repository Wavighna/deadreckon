"""Attacks with adjustable settings, written as text so that a scenario is its own full description:

    jump:size=80
    drift:accel=0.02,speed=3,cap=150 + gyro_bias:size=20
    replay:delay=30 + flight:gust=2,imu=3

Parts are joined with "+" and act during the same attack window. `flight` sets the conditions. A setting
left out takes the default below. The text is part of the scoring request, so two people who run the same
text and seed get the same replay hash.
"""
from __future__ import annotations

import math
import re

import numpy as np

from .slow_drift import OpenSky

DEG = np.pi / 180

# family: {setting: (default, lowest, highest)}. The limits are what the hunter searches and what is accepted.
FAMILIES = {
    "jump": {"size": (100.0, 0.0, 1000.0), "heading": (90.0, 0.0, 360.0)},
    "drift": {"accel": (0.02, 0.001, 1.0), "speed": (3.0, 0.0, 20.0), "cap": (0.0, 0.0, 5000.0),
              "heading": (90.0, 0.0, 360.0)},
    "altitude": {"accel": (0.01, 0.001, 1.0), "speed": (0.5, -10.0, 10.0), "cap": (0.0, 0.0, 1000.0)},
    "replay": {"delay": (30.0, 1.0, 85.0)},
    "loss": {"every": (0.0, 0.0, 120.0), "lost": (5.0, 1.0, 120.0)},
    "gyro_bias": {"size": (20.0, 0.0, 36000.0), "axis": (0.0, 0.0, 2.0)},
    "accel_bias": {"size": (5.0, 0.0, 500.0), "axis": (0.0, 0.0, 2.0)},
    "gyro_scale": {"size": (1000.0, 0.0, 50000.0)},
    "gyro_stuck": {"lasts": (1.0, 0.02, 60.0)},
    "imu_noise": {"times": (10.0, 1.0, 100.0)},
    "baro_offset": {"size": (40.0, -500.0, 500.0)},
    "compass_offset": {"size": (0.15, -1.0, 1.0)},
    "flight": {"gust": (1.0, 0.0, 4.0), "speed": (0.0, 0.0, 80.0), "imu": (1.0, 0.2, 30.0),
               "wind": (0.0, 0.0, 25.0), "start": (0.0, 0.0, 200.0), "length": (0.0, 0.0, 300.0)},
}
# The fast simulator has no barometer, compass or steady wind. Real autopilot simulations lack others: see
# bench/autopilot.py. Asking for what a simulator cannot do is an error, never ignored.
NOT_FAST = {"baro_offset", "compass_offset"}
UNITS = {("jump", "size"): "m", ("drift", "accel"): "m/s2", ("drift", "speed"): "m/s", ("drift", "cap"): "m",
         ("altitude", "accel"): "m/s2", ("altitude", "speed"): "m/s up", ("altitude", "cap"): "m",
         ("replay", "delay"): "s", ("loss", "every"): "s between losses (0: lost throughout)", ("loss", "lost"): "s",
         ("gyro_bias", "size"): "deg/h", ("accel_bias", "size"): "milli-g", ("gyro_scale", "size"): "parts per million",
         ("gyro_stuck", "lasts"): "s", ("imu_noise", "times"): "times the datasheet", ("flight", "gust"): "times normal turbulence",
         ("flight", "speed"): "m/s (0: 48-60, by seed)", ("flight", "imu"): "times the datasheet's errors",
         ("baro_offset", "size"): "m (autopilots only)", ("compass_offset", "size"): "gauss, forward (autopilots only)",
         ("flight", "wind"): "m/s, steady, from the south (ArduPilot only)",
         ("flight", "start"): "s (0: 90-150, by seed)", ("flight", "length"): "s (0: 210-270, by seed)"}


def parse(text: str) -> dict:
    """{family: {setting: value}} with every default filled in. Raises ValueError on anything unknown."""
    out = {}
    for part in text.split("+"):
        family, _, rest = part.strip().partition(":")
        if family not in FAMILIES:
            raise ValueError(f"unknown attack {family!r}; choose from {', '.join(FAMILIES)}")
        if family in out:
            raise ValueError(f"{family} appears twice")
        known = FAMILIES[family]
        out[family] = {k: v[0] for k, v in known.items()}
        for item in filter(None, (x.strip() for x in rest.split(","))):
            m = re.fullmatch(r"(\w+)=([-+0-9.eE]+)", item)
            if not m or m[1] not in known:
                raise ValueError(f"{family} has no setting {item!r}; it takes {', '.join(known)}")
            value, (_, lo, hi) = float(m[2]), known[m[1]]
            if not (math.isfinite(value) and lo <= value <= hi):
                raise ValueError(f"{family}:{m[1]} must be between {lo:g} and {hi:g}")
            out[family][m[1]] = value
    return out


def write(parts: dict) -> str:
    """The one canonical text for some settings: fixed order, defaults left out."""
    out = []
    for family, known in FAMILIES.items():
        if family in parts:
            given = [f"{k}={parts[family][k]:.6g}" for k in known if k in parts[family] and parts[family][k] != known[k][0]]
            out.append(family + (":" + ",".join(given) if given else ""))
    return "+".join(out)


def canonical(text: str) -> str:
    return write(parse(text))


class Attack(OpenSky):
    """The threat a piece of text describes. Hooks return None when they have nothing to change."""

    def __init__(self, text):
        self.parts = parse(text)
        missing = sorted(NOT_FAST & set(self.parts))
        if missing or self.parts.get("flight", {}).get("wind"):
            raise ValueError(f"the fast simulator has no {', '.join(missing) or 'steady wind'}; test it on an autopilot")
        self.conditions = self.parts.get("flight", {k: v[0] for k, v in FAMILIES["flight"].items()})

    def phases(self, seeds):
        edges, c = super().phases(seeds), self.conditions
        if c["start"]:
            edges[:, 2] += round(c["start"]) - edges[:, 1]
            edges[:, 1] = round(c["start"])
        if c["length"]:
            edges[:, 2] = edges[:, 1] + round(c["length"])
        edges[:, 2] = np.minimum(edges[:, 2], self.duration - 30)  # always leave time to recover
        return edges

    def _window(self, seeds, t):
        """(seconds since the attack began, whether it is on), each (E, N)."""
        edges = self.phases(seeds)
        t = np.asarray(t)[:, None]
        return t - edges[:, 1], (t >= edges[:, 1]) & (t <= edges[:, 2])

    def spoof(self, seeds, t):
        moves = [self.parts[k] for k in ("jump", "drift") if k in self.parts]
        up = self.parts.get("altitude")
        if not moves and not up:
            return None
        tau, on = self._window(seeds, t)
        dp, dv = np.zeros(tau.shape + (3,)), np.zeros(tau.shape + (3,))

        def add(size, rate, axis):
            dp[...] += (size * on)[..., None] * np.asarray(axis)
            dv[...] += (rate * on)[..., None] * np.asarray(axis)

        def ramp(s):
            top, x = abs(s["speed"]), np.clip(tau, 0, None)
            knee = top / s["accel"]
            size = np.where(x < knee, 0.5 * s["accel"] * x ** 2, top * (x - 0.5 * knee))
            rate = np.minimum(s["accel"] * x, top)
            if s["cap"]:
                size, rate = np.minimum(size, s["cap"]), np.where(size < s["cap"], rate, 0.0)
            return size, rate

        if "jump" in self.parts:
            s = self.parts["jump"]
            add(np.full(tau.shape, s["size"]), np.zeros(tau.shape), [np.cos(s["heading"] * DEG), np.sin(s["heading"] * DEG), 0])
        if "drift" in self.parts:
            s = self.parts["drift"]
            add(*ramp(s), [np.cos(s["heading"] * DEG), np.sin(s["heading"] * DEG), 0])
        if up:
            add(*ramp(up), [0, 0, -np.sign(up["speed"])])  # down is positive
        return dp, dv

    def blackout(self, seeds, t):
        s = self.parts.get("loss")
        if s is None:
            return None
        tau, on = self._window(seeds, t)
        return on if not s["every"] else on & (np.mod(tau, s["every"]) < s["lost"])

    def rewind(self, seeds, t):
        """Seconds back in time that the receiver hears, (E, N), or None."""
        s = self.parts.get("replay")
        return None if s is None else np.where(self._window(seeds, t)[1], s["delay"], 0.0)

    def imu_fault(self, seeds, t, dt, dtheta, dv):
        """Changes ideal-plus-error IMU increments, (T, N, 3) each, in place."""
        p = self.parts
        if not {"gyro_bias", "accel_bias", "gyro_scale", "gyro_stuck", "imu_noise"} & set(p):
            return
        tau, on = self._window(seeds, t)
        if "gyro_bias" in p:
            dtheta[..., round(p["gyro_bias"]["axis"])] += on * p["gyro_bias"]["size"] * DEG / 3600 * dt
        if "accel_bias" in p:
            dv[..., round(p["accel_bias"]["axis"])] += on * p["accel_bias"]["size"] * 9.80665e-3 * dt
        if "gyro_scale" in p:
            dtheta *= 1 + 1e-6 * p["gyro_scale"]["size"] * on[..., None]
        if "gyro_stuck" in p:  # the last good reading repeats
            stuck = on & (tau < p["gyro_stuck"]["lasts"])
            first = np.argmax(stuck, 0)
            for i in np.flatnonzero(stuck.any(0)):
                dtheta[stuck[:, i], i] = dtheta[max(first[i] - 1, 0), i]

    def extra_noise(self, seeds, t):
        """How many times the datasheet's white noise the IMU has, (T, N), or None."""
        s = self.parts.get("imu_noise")
        return None if s is None else np.where(self._window(seeds, t)[1], s["times"], 1.0)
