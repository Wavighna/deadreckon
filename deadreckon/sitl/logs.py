"""Reduce DataFlash and ULog to the same clock, with explicit gaps and fix verification."""
from __future__ import annotations

import numpy as np

from .. import geo
from ..ardupilot import dflog, install
from ..ardupilot.sitl import SimulationFailed
from . import HEIGHT, HOME, OUTAGE, px4

HZ = 5
# Eight seconds of stable hover, nominal 12 seconds of loss, 14 seconds of recovery.
GRID = np.arange(-8 * HZ, (OUTAGE + 14) * HZ + 1) / HZ


def _ned(lat, lon, alt):
    return geo.mtv(geo.ned_to_ecef(*HOME[:2]), geo.ecef(lat, lon, np.asarray(alt, float))
                   - geo.ecef(*HOME[:3]))


def _ap(log):
    d = dflog.read(log, {"MSG", "DSF", "GPS", "SIM", "POS", "XKV1", "MODE"})
    if any(name not in d for name in ("MSG", "GPS", "SIM", "POS", "XKV1", "MODE")):
        raise SimulationFailed("incomplete ArduCopter log")
    if "DSF" in d and np.any(d["DSF"]["Dp"]):
        raise SimulationFailed("lost DataFlash records")

    def times(name):
        return d[name]["TimeUS"].astype(float) / 1e6

    def marker(text):
        matches = times("MSG")[np.char.endswith(d["MSG"]["Message"], "deadreckon: " + text)]
        if len(matches) != 1:
            raise SimulationFailed(f"missing or ambiguous {text} event")
        return float(matches[0])

    if not any("ArduCopter V" + install.VERSION in m and install.COMMIT[:8] in m for m in d["MSG"]["Message"]):
        raise SimulationFailed("wrong ArduCopter version in log")

    def position(name):
        p = d[name]
        return times(name), _ned(p["Lat"], p["Lng"], p["Alt"])

    gps = d["GPS"]
    idx = gps["I"] == 0
    # Use the autopilot's explicit failsafe event, not diagnostic chatter or an arbitrary threshold.
    events = times("MSG")[np.char.find(d["MSG"]["Message"], "EKF Failsafe:") >= 0]
    v = d["XKV1"]
    return dict(window=[marker("window open"), marker("window closed")], truth=position("SIM"),
                estimate=position("POS"), valid=np.ones(len(times("POS")), bool),
                gps=(times("GPS")[idx], gps["Status"][idx] >= 3), failsafe=events,
                uncertainty=(times("XKV1"), np.sqrt(np.maximum(v["V07"], v["V08"]))),
                uncertainty_label="sqrt of larger reported N/E position variance (m)")


def _px(log, meta):
    try:
        from pyulog import ULog
    except ImportError:
        raise SimulationFailed("PX4 logs require the sitl extra (pyulog)") from None
    names = ["vehicle_global_position", "vehicle_global_position_groundtruth",
             "vehicle_gps_position", "vehicle_status"]
    u = ULog(str(log), names)
    if u.msg_info_dict.get("ver_sw") != px4.COMMIT:
        raise SimulationFailed("wrong PX4 revision in ULog")
    if u.dropouts or u.file_corruption:
        raise SimulationFailed("lost or corrupt ULog records")
    try:
        pos, sim, gps, status = (u.get_dataset(name).data for name in names)
    except (KeyError, IndexError, StopIteration):
        raise SimulationFailed("missing required ULog topic") from None

    def times(topic):
        return topic["timestamp"].astype(float) / 1e6

    def position(topic):
        return times(topic), _ned(topic["lat"], topic["lon"], topic["alt"])

    return dict(window=meta["window_s"], truth=position(sim), estimate=position(pos),
                valid=pos["lat_lon_valid"].astype(bool) & pos["alt_valid"].astype(bool),
                gps=(times(gps), gps["fix_type"] >= 3),
                failsafe=times(status)[status["failsafe"].astype(bool)],
                uncertainty=(times(pos), pos["eph"]), uncertainty_label="PX4 reported EPH (m)")


def observed_window(gps, window, outage):
    """Require one observed interval bounded by healthy fixes, or a wholly healthy control."""
    times, ok = gps
    start, end = window
    if not np.isfinite([start, end]).all() or abs(end - start - OUTAGE) > 1:
        raise SimulationFailed("incorrect commanded loss window")
    if (len(times) < 2 or len(times) != len(ok) or not np.isfinite(times).all()
            or times[0] > start - 8 or times[-1] < end + 13 or np.any(np.diff(times) < 0)):
        raise SimulationFailed("GPS data do not cover the comparison")
    active = (times >= start - 8) & (times <= end + 13)
    samples = times[active]
    good = ok[active]
    if len(samples) < 2 or np.diff(samples).max() > 0.45:
        raise SimulationFailed("GPS records missing in analysis window")
    missing = np.flatnonzero(~good)
    if not outage:
        if len(missing):
            raise SimulationFailed("control lost its GPS fix")
        return start, end
    if not len(missing) or missing[0] == 0 or missing[-1] == len(good) - 1 or np.any(np.diff(missing) != 1):
        raise SimulationFailed("expected one observed GPS loss and recovery")
    on, off = samples[missing[0]], samples[missing[-1] + 1]
    if abs(on - start) > 1.5 or abs(off - end) > 1.5 or abs(off - on - OUTAGE) > 1.5:
        raise SimulationFailed("GPS loss timing outside tolerance")
    return float(on), float(off)


def _sample(clock, timeline, valid, max_gap=0.35):
    t, pos = timeline
    if len(t) < 2 or len(pos) != len(t) or len(valid) != len(t) or np.any(np.diff(t) <= 0) or not np.isfinite(t).all():
        raise SimulationFailed("non-increasing or empty position clock")
    j = np.clip(np.searchsorted(t, clock), 1, len(t) - 1)
    keep = (valid[j - 1] & valid[j] & (clock >= t[0]) & (clock <= t[-1])
            & (t[j] - t[j - 1] <= max_gap))
    xyz = np.stack([np.interp(clock, t, axis) for axis in pos.T], axis=1)
    keep &= np.isfinite(xyz).all(axis=1)
    return xyz, keep


def _number(x):
    return round(float(x), 4)


def summarize(data, outage):
    start, stop = observed_window(data["gps"], data["window"], outage)
    t = GRID + start
    truth, good = _sample(t, data["truth"], np.ones(len(data["truth"][0]), bool))
    if not good.all() or abs(np.median(-truth[GRID < 0, 2]) - HEIGHT) > 3:
        raise SimulationFailed("incomplete truth or hover altitude out of tolerance")
    pos, available = _sample(t, data["estimate"], data["valid"])
    if not available[GRID < 0].all():
        raise SimulationFailed("position invalid before the test")
    err = pos - truth
    horizontal = np.hypot(err[:, 0], err[:, 1])
    vertical = np.abs(err[:, 2])
    after = GRID >= 0
    observed = available & after
    bad = observed & ((horizontal > 50) | (vertical > 20))
    sustained = np.flatnonzero(np.lib.stride_tricks.sliding_window_view(bad, HZ + 1).all(axis=1))
    failsafe = data["failsafe"]
    if np.any((failsafe >= t[0]) & (failsafe < start)):
        raise SimulationFailed("failsafe already active before window")
    failsafe = failsafe[(failsafe >= start) & (failsafe <= t[-1])]
    ut, uncertainty = data["uncertainty"]
    u = np.searchsorted(ut, t, side="right") - 1
    scale = [None if k < 0 or ts - ut[k] > 1.25 or not np.isfinite(uncertainty[k])
             else _number(uncertainty[k]) for k, ts in zip(u, t)]
    return {
        "case": "gps_loss" if outage else "control",
        "observed_loss_s": _number(stop - start) if outage else 0,
        "window_start_log_s": _number(start),
        "unavailable_s": _number(np.count_nonzero(~available & after) / HZ),
        "failsafe_s": _number(failsafe[0] - start) if len(failsafe) else None,
        "breach_s": _number(GRID[sustained[0]]) if len(sustained) else None,
        "max_horizontal_m": _number(horizontal[observed].max()) if observed.any() else None,
        "max_vertical_m": _number(vertical[observed].max()) if observed.any() else None,
        "lowest_height_m": _number((-truth[after, 2]).min()),
        "series": {"t": GRID.tolist(), "truth_ned_m": truth.round(3).tolist(),
                   "estimate_ned_m": [p if ok else None for p, ok in zip(pos.round(3).tolist(), available)],
                   "uncertainty_m": scale, "uncertainty_label": data["uncertainty_label"]},
    }


def analyze(path, meta, outage):
    data = _px(path, meta) if meta["autopilot"] == "PX4" else _ap(path)
    return {**summarize(data, outage), "log_sha256": install.sha256(path), "build": meta}
