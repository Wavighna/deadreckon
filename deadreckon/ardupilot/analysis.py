"""Turns a DataFlash log into an answer: when did navigation become unsafe, and did the autopilot know?"""
from __future__ import annotations

import re

import numpy as np

from .. import geo
from .dflog import read

WANTED = {"SIM", "POS", "XKF1", "XKF4", "XKV1", "MSG", "DRSP", "DSF"}
HZ = 5
HOLD = 1.0       # s an error must last to count
CHI2_95 = 5.991  # chi-square, 2 degrees of freedom

# Messages from the autopilot that mean it doubts its own navigation.
DOUBT = re.compile(r"lane switch|DCM active|variance|failsafe|glitch|stopped aiding|dead.?reckon|"
                   r"EKF\d? (primary|unhealthy)|unhealthy|bad (position|velocity)|position lost|compass error", re.I)
# Of everything else, what is worth showing. An allow-list, because logs also hold the computer's name.
WORTH = re.compile(r"EKF3? |AHRS: |Reached waypoint|Reached command|takeoff complete|RTL|Land|Fence|Crash|"
                   r"Disarm|Terrain|deadreckon: spoof", re.I)


def is_doubt(message: str) -> bool:
    """Whether the autopilot is questioning its navigation. Our own log lines do not count."""
    return not message.startswith("deadreckon") and bool(DOUBT.search(message))


class Stuttered(RuntimeError):
    """The computer could not keep up, so the flight is not a fair test."""


def check_timing(d, start, end):
    """The autopilot must have had a fix every 200 ms, as from a healthy receiver, and logged everything."""
    r = d["DRSP"]
    late = r["Delta"][(r["TimeUS"] >= start) & (r["TimeUS"] <= end)] > 245  # ArduPilot's own limit
    if len(late) < 4.9 * (end - start) / 1e6 or late.mean() > 0.005:
        raise Stuttered(f"{late.sum()} of {len(late)} GPS fixes arrived late, {round(5 * (int(end) - int(start)) / 1e6)} expected")
    if "DSF" in d and d["DSF"]["Dp"][-1]:
        raise Stuttered(f"{d['DSF']['Dp'][-1]} log records were dropped")


class Flight:
    """Truth, belief and claimed accuracy on one 5 Hz clock that starts when the aircraft is flying.

    `lost` is True where the autopilot says it has no position. It can't be wrong about a position it disowns, so
    horizontal error isn't scored there; `belief` keeps the last one it gave. Altitude is known and scored throughout."""
    lost = None

    def __init__(self, log, home):
        d = read(log, WANTED)
        missing = WANTED - {"DSF"} - set(d)
        if missing:
            raise ValueError(f"the log has no {', '.join(sorted(missing))} records; check LOG_BITMASK and EK3_ENABLE")
        text = d["MSG"]["Message"]
        def marker(suffix):
            indices = np.flatnonzero(np.char.endswith(text, "deadreckon: " + suffix))
            if len(indices) != 1:
                raise Stuttered(f"expected one {suffix!r} marker, got {len(indices)}")
            return d["MSG"]["TimeUS"][indices[0]]

        start, end = marker("flying"), marker("test complete")
        if end <= start:
            raise Stuttered("invalid flight marker order")
        check_timing(d, start, end)

        def clock(name, rows=slice(None)):
            return (d[name]["TimeUS"][rows].astype(float) - float(start)) / 1e6

        self.t = t = np.arange(0, (float(end) - float(start)) / 1e6, 1 / HZ)
        lat, lon, alt = home[:3]
        origin, R = geo.ecef(lat, lon, alt), geo.ned_to_ecef(lat, lon)

        def ned(name):
            m, x = d[name], clock(name)
            p = geo.mtv(R, geo.ecef(m["Lat"], m["Lng"], m["Alt"].astype(float)) - origin)
            return np.stack([np.interp(t, x, p[:, i]) for i in range(3)], -1)

        self.truth, self.belief = ned("SIM"), ned("POS")
        self.q_truth = np.stack([d["SIM"][f"Q{i}"] for i in (1, 2, 3, 4)], -1)[
            np.searchsorted(clock("SIM"), t).clip(0, len(d["SIM"]["Q1"]) - 1)].astype(float)

        # Claimed variance: ArduPilot logs the diagonal, for its primary filter, twice a second.
        v, k = d["XKV1"], np.searchsorted(clock("XKV1"), t, side="right").clip(1, len(d["XKV1"]["V07"])) - 1
        self.var = np.stack([v["V07"][k], v["V08"][k], v["V09"][k]], -1).astype(float)

        # Innovation test ratios of the primary filter. The autopilot rejects GPS above 1.
        x = d["XKF4"]
        main = x["C"] == x["PI"]
        if not main.any():
            raise Stuttered("no primary filter samples in XKF4")
        n = np.searchsorted(clock("XKF4", main), t, side="right").clip(1, main.sum()) - 1
        self.ratio = np.maximum(x["SP"][main][n], x["SV"][main][n]).astype(float)

        self._fill_gaps(d, clock, x, main)
        m = clock("MSG")
        self.messages = [(float(a), str(b)) for a, b in zip(m, text) if a >= 0 and (WORTH.search(b) or is_doubt(b))]
        if self.lost.any():
            self.messages.append((float(t[np.argmax(self.lost)]), "Autopilot stopped reporting a position: position lost"))
            self.messages.sort()
        s = clock("DRSP")
        on = d["DRSP"]["On"].astype(bool)
        self.spoof = (float(s[on][0]), float(s[on][-1])) if on.any() else None
        self._errors()

    def _fill_gaps(self, d, clock, x, main):
        """ArduPilot stops logging POS once it has no position. Holding the last one would invent an error."""
        t, sent = self.t, clock("POS")
        last = np.searchsorted(sent, t, side="right") - 1
        self.lost = t - sent[last.clip(0)] > 1.0
        if not self.lost.any():
            return
        e = d["XKF1"]
        chosen = x["PI"][main][np.searchsorted(clock("XKF4", main), t, side="right").clip(1, main.sum()) - 1]
        for core in np.unique(chosen[self.lost]):
            rows, now = e["C"] == core, self.lost & (chosen == core)
            if not rows.any():
                raise Stuttered(f"the log has no estimate from filter {core}")
            down = lambda when: np.interp(when, clock("XKF1", rows), e["PD"][rows].astype(float))
            began = sent[last[now]]
            self.belief[now, 2] = np.interp(began, t, self.belief[:, 2]) + down(t[now]) - down(began)
        self._freeze()

    def _freeze(self):
        """Keeps the last position the autopilot vouched for."""
        for k in np.flatnonzero(self.lost):
            if k:
                self.belief[k, :2] = self.belief[k - 1, :2]

    def _errors(self):
        err = self.belief - self.truth
        self.miss = np.hypot(err[:, 0], err[:, 1])
        self.miss_up = np.abs(err[:, 2])
        self.claim = np.sqrt(CHI2_95 * self.var[:, :2].max(1))


def first_lasting(t, bad, hold=HOLD):
    """First time `bad` begins and stays true for `hold` seconds."""
    n = int(hold * HZ) + 1
    if len(bad) < n:
        return None
    run = np.lib.stride_tricks.sliding_window_view(bad, n).all(1)
    return float(t[np.argmax(run)]) if run.any() else None


def distance_to_path(p, path):
    """Horizontal distance from each point to a polyline."""
    a, b = path[:-1, :2], path[1:, :2]
    ab = b - a
    long = (ab ** 2).sum(1)
    a, ab, long = a[long > 0], ab[long > 0], long[long > 0]
    out = np.empty(len(p))
    for i, x in enumerate(p[:, :2]):
        s = (((x - a) * ab).sum(1) / long).clip(0, 1)
        out[i] = np.sqrt((((a + s[:, None] * ab) - x) ** 2).sum(1).min())
    return out


def findings(f: Flight, control: Flight, limit: float, limit_up: float, scenario=None) -> dict:
    """The numbers in the report. Times are seconds after take-off."""
    if f.spoof is None:
        raise Stuttered("the flight ended before the attack began")
    t, (on, off) = f.t, f.spoof
    during, after = (t >= on) & (t <= off), t > off
    lost = np.zeros(len(t), bool) if f.lost is None else f.lost
    miss = np.where(lost, 0, f.miss)
    unsafe = first_lasting(t, (t >= on) & ((miss > limit) | (f.miss_up > limit_up)))
    doubts = sorted([a for a, m in f.messages if a >= on and is_doubt(m)]
                    + [x for x in [first_lasting(t, (t >= on) & (f.ratio >= 1))] if x is not None])
    noticed = doubts[0] if doubts else None
    bad_after = after & ((miss > limit) | (f.miss_up > limit_up))
    safe_again = None
    if unsafe is not None and not bad_after[-HZ:].any():
        safe_again = float(t[np.flatnonzero(bad_after)[-1] + 1]) if bad_after.any() else off
    worst = int(np.argmax(np.where(during, np.maximum(miss / limit, f.miss_up / limit_up), -1)))
    gone = lost & (t >= on)
    off_route = distance_to_path(f.truth, control.truth)
    believed = None
    if scenario is not None:  # over the last quarter of the spoof, once any transient has settled
        tail = (t >= off - (off - on) / 4) & (t <= off)
        lie = np.array([scenario.offset(x - on) for x in t[tail]])
        if len(lie) and lie.min() > 0:
            err = f.belief[tail] - f.truth[tail]
            n, e, up = scenario.dir
            believed = float(np.median((err[:, 0] * n + err[:, 1] * e - err[:, 2] * up) / lie))
    return {
        "unsafe_at": unsafe,
        "unsafe_after_spoof_start": None if unsafe is None else unsafe - on,
        "noticed_at": noticed,
        "noticed_during_spoof": noticed is not None and noticed <= off,
        "spoof_start": on, "spoof_end": off, "safe_again_at": safe_again,
        "worst_at": float(t[worst]),
        "worst_error_m": float(miss[worst]), "worst_vertical_error_m": float(f.miss_up[worst]),
        "claimed_95_at_worst_m": float(f.claim[worst]),
        "position_lost_at": float(t[np.argmax(gone)]) if gone.any() else None,
        "highest_test_ratio_during_spoof": float(f.ratio[during].max()),
        "furthest_off_route_m": float(off_route[during].max()),
        "control_worst_error_m": float(control.miss.max()),
        "control_worst_vertical_error_m": float(control.miss_up.max()),
        "limit_m": limit, "limit_vertical_m": limit_up,
        # The aircraft came down before the test was over, by its own decision or by accident.
        "came_down_at": float(t[-1]) if t[-1] < control.t[-1] - 2 else None,
        "believed_fraction": believed,  # 1: took on the whole false offset; 0: ignored it
    }
