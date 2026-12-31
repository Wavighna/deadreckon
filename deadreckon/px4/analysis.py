"""Turns a PX4 log into the same Flight that the ArduPilot analysis uses, so both get the same verdicts."""
from __future__ import annotations

import re

import numpy as np

from .. import geo
from ..ardupilot import analysis
from ..ardupilot.analysis import HZ, Stuttered
from .ulog import read

# What the adapter asks PX4 to log: topic -> shortest interval in ms (0: every sample).
TOPICS = {"vehicle_global_position_groundtruth": 100, "vehicle_attitude_groundtruth": 100,
          "vehicle_global_position": 100, "estimator_states": 200, "estimator_aid_src_gnss_pos": 0,
          "estimator_aid_src_gnss_vel": 0, "estimator_status_flags": 0, "estimator_selector_status": 0,
          "vehicle_status": 0, "failsafe_flags": 0, "sensor_gps": 0, "vehicle_air_data": 200, "debug_vect": 0}
WORTH = re.compile(r"mission|takeoff|land|return|failsafe|failure|gps|gnss|position|velocity|disarm|deadreckon: attack", re.I)

# Changes in PX4's own flags, put into words. PX4 reports these as numbered events, not text. Where releases
# disagree on a name, both are given, the newer first.
FLAGS = (
    ("vehicle_status", "failsafe", True, "PX4 entered failsafe"),
    ("failsafe_flags", "global_position_invalid", True, "PX4 global position invalid: position lost"),
    ("failsafe_flags", "position_accuracy_low|local_position_accuracy_low", True, "PX4 position accuracy low: position variance high"),
    ("estimator_status_flags", "cs_gnss_pos", False, "EKF2 stopped aiding from GPS position"),
    ("estimator_status_flags", "cs_gnss_vel", False, "EKF2 stopped aiding from GPS velocity"),
    ("estimator_status_flags", "cs_inertial_dead_reckoning", True, "EKF2 dead reckoning"),
    ("estimator_status_flags", "cs_wind_dead_reckoning", True, "EKF2 wind dead reckoning"),
)
MODES = {2: "Position", 3: "Mission", 4: "Loiter", 5: "Return", 12: "Descend", 13: "Termination",
         14: "Offboard", 17: "Takeoff", 18: "Land"}


def check_timing(gps, record, dropouts, start, end):
    """The receiver runs on simulated time that the simulator waits for, so a gap means a broken run."""
    for what, t in (("GPS fixes", gps), ("deadreckon records", record)):
        t = t[(t >= start) & (t <= end)].astype(float)
        if len(t) < 7.9 * (end - start) / 1e6 or np.diff(t).max() > 250e3:
            raise Stuttered(f"gaps in the {what}: {len(t)} of {8 * (end - start) / 1e6:.0f}")
    if dropouts:
        raise Stuttered(f"PX4's logger dropped data {dropouts} times")


class Flight(analysis.Flight):
    def __init__(self, log, home):
        d, said, dropouts = read(log, TOPICS)
        said = [(a, re.sub(r"^\[\w+\] ", "", m)) for a, m in said]  # PX4 puts the module's name in front

        def topic(name, i=0):
            if (name, i) not in d:
                raise Stuttered(f"the log has no {name}")
            return d[name, i]

        def marker(suffix):
            found = [t for t, m in said if m == "deadreckon: " + suffix]
            if len(found) != 1:
                raise Stuttered(f"expected one {suffix!r} marker, got {len(found)}")
            return found[0]

        start, end = marker("flying"), marker("test complete")
        if end <= start:
            raise Stuttered("invalid flight marker order")
        if ("sensor_gps", 1) in d:
            raise ValueError("PX4 had two GPS receivers; the test needs exactly one")
        record = topic("debug_vect")
        record = record[record["name"] == b"deadreck"] if record["name"].dtype.kind == "S" and record["name"].ndim == 1 else record
        check_timing(topic("sensor_gps")["timestamp"], record["timestamp"], dropouts, start, end)
        clock = lambda x: (x["timestamp"].astype(float) - start) / 1e6

        self.t = t = np.arange(0, (end - start) / 1e6, 1 / HZ)
        origin, R = geo.ecef(*home[:3]), geo.ned_to_ecef(*home[:2])

        def ned(x):
            p = geo.mtv(R, geo.ecef(x["lat"], x["lon"], x["alt"].astype(float)) - origin)
            return np.stack([np.interp(t, clock(x), p[:, i]) for i in range(3)], -1)

        def held(x, value):
            """The latest value at each time."""
            return value[np.searchsorted(clock(x), t, side="right").clip(1, len(x)) - 1]

        self.truth, self.belief = ned(topic("vehicle_global_position_groundtruth")), ned(topic("vehicle_global_position"))
        position = topic("vehicle_global_position")
        self.lost = (held(position, position["lat_lon_valid"]) == 0 if "lat_lon_valid" in position.dtype.names
                     else np.zeros(len(t), bool))
        self._freeze()
        att = topic("vehicle_attitude_groundtruth")
        self.q_truth = held(att, att["q"]).astype(float)

        # PX4 can run several filters; use the one that was in charge at each moment.
        chosen = np.zeros(len(t), int)
        if ("estimator_selector_status", 0) in d:
            s = d["estimator_selector_status", 0]
            chosen = held(s, s["primary_instance"]).astype(int).clip(0, 3)
        self.var, ratio = np.empty((len(t), 3)), np.empty(len(t))
        for i in np.unique(chosen):
            now, x = chosen == i, topic("estimator_states", i)
            self.var[now] = held(x, x["covariances"][:, 6:9])[now]
            worst = [held(y, y["test_ratio"].max(1))[now] for y in (topic("estimator_aid_src_gnss_pos", i),
                                                                    topic("estimator_aid_src_gnss_vel", i))]
            ratio[now] = np.maximum(*worst)
        # PX4 logs the squared ratio and ArduPilot its root. Both reject GPS above 1.
        self.ratio = np.sqrt(ratio)

        self.messages = [((a - start) / 1e6, m) for a, m in said if a >= start and WORTH.search(m) and ".ulg" not in m]
        main = int(chosen[0])
        for name, field, bad, words in FLAGS:
            x = topic(name, main if name.startswith("estimator") else 0)
            names = [n for n in field.split("|") if n in x.dtype.names]
            if not names:
                raise ValueError(f"this PX4's {name} has no {field}; its log cannot be judged")
            v = x[names[0]].astype(bool)
            for k in np.flatnonzero((v[1:] == bad) & (v[:-1] != bad)) + 1:
                self.messages.append((float(clock(x)[k]), words))
        s = topic("vehicle_status")
        for k in np.flatnonzero(np.diff(s["nav_state"].astype(int))) + 1:
            self.messages.append((float(clock(s)[k]), f"PX4 mode: {MODES.get(int(s['nav_state'][k]), int(s['nav_state'][k]))}"))
        self.messages = sorted(m for m in self.messages if m[0] >= 0)

        on = record["x"] > 0
        self.spoof = (float(clock(record)[on][0]), float(clock(record)[on][-1])) if on.any() else None
        self._errors()
