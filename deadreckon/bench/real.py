"""`deadreckon real LOG.ulg`: is the simulator anything like a real sensor log?

A real log has no truth in it, so this withholds GPS instead of inventing some. The reference filter runs on the
log's own IMU and GPS. Every 30 seconds a copy of it is cut off from GPS, and its drift is measured against the
fixes it was not shown. The same is then done to simulated flights, with the same code.

Reads PX4 ULog files. Positions are never written out, only distances.
"""
from __future__ import annotations

import copy
import hashlib
import json
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .. import geo
from ..env import simulate
from ..nav import LooseEKF, ins
from ..nav.loose_ekf import SIGMA_CODE, SIGMA_SLOW, H, least_squares_fix
from ..types import Align, GeoPoint, Gnss, Imu

AFTER = (5, 10, 20, 30)  # seconds without GPS
WARM_UP = 90.0
CHI2_95 = 5.991
SLOWEST = 0.012  # seconds between IMU samples


@dataclass(frozen=True)
class Fix:
    """What a receiver in a log reports: a position and velocity, not raw ranges."""
    t: float
    p: np.ndarray
    v: np.ndarray
    N: np.ndarray       # position covariance in the units LooseEKF expects
    speed_sigma: float


class Replayed(LooseEKF):
    """LooseEKF with the receiver's own fix in place of its least-squares one. Nothing else is changed."""
    fixes = rejected = 0

    def fix(self, m):
        if not isinstance(m, Fix):
            return super().fix(m)
        dt, self.t_gnss = m.t - self.t_gnss, m.t
        if not self.ins.P[15, 15]:
            self.ins.P[15:, 15:] = SIGMA_SLOW ** 2 * m.N
        return (m.p, m.v, m.N), dt

    def update(self, m):
        if isinstance(m, (Fix, Gnss)):
            self.ins.flush()
            self.on_gnss(m)
            self.fixes += 1
            self.rejected += bool(self.ins.flags)
            return self.ins.solution()
        return super().update(m)


class Retuned(Replayed):
    """The same filter told how noisy a small autopilot's sensors are. See `settings`."""

    def on_gnss(self, m):
        self.sigma = getattr(m, "speed_sigma", 0.25)
        super().on_gnss(m)

    def innovation(self, ins_, fix):
        p, v, N = fix
        r = np.r_[p - ins_.p - ins_.bn, v - ins_.v]
        R = np.zeros((6, 6))
        R[:3, :3], R[3:, 3:] = SIGMA_CODE ** 2 * N, self.sigma ** 2 * np.eye(3)
        S = H @ ins_.P @ H.T + R
        return r, S, float(r @ np.linalg.solve(S, r))


@contextmanager
def settings(log_params):
    """A sensitivity test using PX4 parameters, not a reconstruction of the onboard estimator.

    Assume a 10 ms filter step to map noise to this implementation's units.
    """
    g = lambda name, default: float(log_params.get(name, default))
    step = 0.1  # sqrt(0.01 s)
    new = {"ARW": g("EKF2_GYR_NOISE", 0.015) * step, "VRW": g("EKF2_ACC_NOISE", 0.35) * step,
           "GYRO_BIAS": g("EKF2_GBIAS_INIT", 0.1), "ACCEL_BIAS": g("EKF2_ABIAS_INIT", 0.2),
           "GYRO_INRUN": g("EKF2_GYR_B_NOISE", 1e-3) * step * np.sqrt(ins.TAU_INRUN / 2),
           "ACCEL_INRUN": g("EKF2_ACC_B_NOISE", 3e-3) * step * np.sqrt(ins.TAU_INRUN / 2)}
    old = {k: getattr(ins, k) for k in new}
    try:
        vars(ins).update(new)
        yield new
    finally:
        vars(ins).update(old)


# --- reading a log

def _positions(g):
    """Older PX4 logged deg E7 and millimetres. SensorGps uses explicit SI fields."""
    keys = ("latitude_deg", "longitude_deg", "altitude_msl_m")
    if all(k in g for k in keys):
        return tuple(np.asarray(g[k], float) for k in keys)
    if all(k in g for k in ("lat", "lon", "alt")):
        integer = np.issubdtype(np.asarray(g["lat"]).dtype, np.integer)
        scale = (1e-7, 1e-7, 1e-3) if integer else (1, 1, 1)
        return tuple(np.asarray(g[k], float) * unit for k, unit in zip(("lat", "lon", "alt"), scale))
    raise ValueError("unrecognised PX4 GPS coordinate fields")


def _facts(data, params, hardware):
    status = data.get("vehicle_status", {})
    simulated = (any(tag in str(hardware).upper() for tag in ("SITL", "HITL", "SIMULATION"))
                 or bool(params.get("SYS_HITL", 0)) or bool(np.any(status.get("hil_state", 0))))
    land = data.get("vehicle_land_detected", {})
    airborne = None
    if "landed" in land and len(land["landed"]) > 1:
        # Only intervals between logged reports, never extrapolate to the end of a log.
        dt = np.diff(np.asarray(land["timestamp"], float)) / 1e6
        airborne = round(float(dt[~np.asarray(land["landed"][:-1], bool)].sum()), 1)
    return {"simulated_hardware": simulated, "reported_airborne_s": airborne,
            "hil_status_logged": "hil_state" in status}

def read(path):
    """(home, [measurements], facts, parameters) from a PX4 log. Facts hold no position, name or serial number."""
    try:
        from pyulog import ULog
    except ImportError:
        raise ValueError("reading ULog files needs: pip install 'deadreckon[sitl]'") from None
    log = ULog(str(path), ["sensor_combined", "vehicle_gps_position", "vehicle_attitude", "estimator_sensor_bias",
                           "vehicle_status", "vehicle_land_detected"])
    data = {}
    for d in log.data_list:
        data.setdefault(d.name, d.data)
    missing = {"sensor_combined", "vehicle_gps_position", "vehicle_attitude"} - set(data)
    if missing:
        raise ValueError(f"the log has no {', '.join(sorted(missing))}")
    s, g, a = (data[k] for k in ("sensor_combined", "vehicle_gps_position", "vehicle_attitude"))

    t = s["timestamp"] / 1e6
    gyro = np.column_stack([s[f"gyro_rad[{i}]"] for i in range(3)])
    accel = np.column_stack([s[f"accelerometer_m_s2[{i}]"] for i in range(3)])
    if len(t) < 1000 or np.median(np.diff(t)) > SLOWEST:
        raise ValueError("the IMU was logged too slowly to replay (it needs 85 Hz or more)")

    if not (np.isfinite(gyro).all() and np.isfinite(accel).all() and np.isfinite(t).all()
            and (np.diff(t) > 0).all()):
        raise ValueError("invalid IMU samples or timestamps")
    delay = float(log.initial_parameters.get("EKF2_GPS_DELAY", 110)) / 1e3
    lat, lon, alt = _positions(g)
    v = np.column_stack([g[f"vel_{x}_m_s"] for x in "ned"]).astype(float)
    fresh = np.r_[True, np.diff(g["time_utc_usec"].astype(float)) > 0]
    good = (fresh & (g["fix_type"] >= 3) & (g["fix_type"] <= 6)
            & (g["eph"] > 0) & (g["eph"] < 5) & (g["epv"] > 0) & np.isfinite(g["epv"])
            & (g["s_variance_m_s"] > 0) & np.isfinite(g["s_variance_m_s"])
            & (np.abs(lat) <= 90) & (np.abs(lon) <= 180) & np.isfinite(alt)
            & np.isfinite(v).all(axis=1) & np.asarray(g.get("vel_ned_valid", True), bool))
    if good.sum() < 60:
        raise ValueError("fewer than 60 good GPS fixes")
    tg = g["timestamp"] / 1e6 - delay
    first = np.flatnonzero(good)[0]
    home = GeoPoint(float(lat[first]), float(lon[first]), float(alt[first]))
    R, origin = geo.ned_to_ecef(home.lat, home.lon), geo.ecef(home.lat, home.lon, home.alt)
    p = geo.mtv(R, geo.ecef(lat, lon, np.asarray(alt, float)) - origin)
    if np.any(np.diff(tg[good]) <= 0) or not np.isfinite(tg[good]).all():
        raise ValueError("non-increasing GPS timestamps")
    t0 = tg[first]
    fixes = [Fix(tg[i] - t0, p[i], v[i], np.diag(np.r_[[g["eph"][i] ** 2 / 2] * 2, g["epv"][i] ** 2]) / (SIGMA_CODE ** 2 + SIGMA_SLOW ** 2),
                 float(g["s_variance_m_s"][i])) for i in np.flatnonzero(good)]
    ta = a["timestamp"] / 1e6
    k = int(np.abs(ta - t0).argmin())
    q = np.array([a[f"q[{i}]"][k] for i in range(4)], float)
    if not np.isfinite(q).all() or np.linalg.norm(q) < 0.5 or abs(ta[k] - t0) > 1:
        raise ValueError("no valid initial attitude near the first fix")
    first_sigma = np.r_[[g["eph"][first]] * 2, g["epv"][first], [fixes[0].speed_sigma] * 3, np.radians([2, 2, 10])]
    out, j = [Align(0.0, p[first], v[first], q / np.linalg.norm(q), np.diag(first_sigma ** 2))], 1
    for i in range(int(np.searchsorted(t, t0)) + 1, len(t)):
        dt = t[i] - t[i - 1]
        if dt > 0.2:
            raise ValueError(f"the IMU log has a {dt:.1f} s hole")
        while j < len(fixes) and fixes[j].t <= t[i - 1] - t0:
            out.append(fixes[j])
            j += 1
        out.append(Imu(t[i] - t0, dt, gyro[i] * dt, accel[i] * dt))  # a dropped sample is bridged with the next one
    params, bias = log.initial_parameters, data.get("estimator_sensor_bias")
    facts = {"sha256": hashlib.sha256(Path(path).read_bytes()).hexdigest(), "vehicle_type": int(params.get("MAV_TYPE", -1)),
             "hardware": log.msg_info_dict.get("ver_hw"), "software": log.msg_info_dict.get("ver_sw"),
             **_facts(data, params, log.msg_info_dict.get("ver_hw")),
             "gps_layout": "degrees" if "latitude_deg" in g else "legacy",
             "longest_imu_interval_s": round(float(np.diff(t).max()), 6),
             "longest_fix_interval_s": round(float(np.diff(tg[good]).max()), 3),
             "seconds": round(float(t[-1] - t0), 1), "imu_hz": round(1 / float(np.median(np.diff(t))), 1), "fixes": len(fixes),
             "imu_samples_dropped": round(1 - float(s["gyro_integral_dt"].sum()) / 1e6 / float(t[-1] - t[0]), 4),
             "median_reported_eph_m": round(float(np.median(g["eph"][good])), 2), "gps_delay_s": delay,
             "median_speed_m_s": round(float(np.median(np.linalg.norm(v[good][:, :2], axis=1))), 2),
             "top_speed_m_s": round(float(np.linalg.norm(v[good][:, :2], axis=1).max()), 2)}
    if bias is not None:
        for name in ("gyro", "accel"):
            x = np.column_stack([bias[f"{name}_bias[{i}]"] for i in range(3)])
            facts[f"px4_{name}_bias_estimate"] = round(float(np.linalg.norm(np.median(x[len(x) // 2:], axis=0))), 5)
    return home, out, facts, params


# --- the test

def withhold(kind, home, measurements):
    """Fly it once; at every window cut a copy off from GPS. Rows of drift, and how the filter treated good fixes."""
    est = kind()
    est.reset(home, 0.0)
    rows, cut, opened, was = [], None, None, 0
    for m in measurements:
        if isinstance(m, (Fix, Gnss)):
            if cut is not None:
                at = m.p if isinstance(m, Fix) else least_squares_fix(m, cut.ins)[0]
                cut.ins.flush()
                est.ins.flush()
                # Compare the cut branch and the uncut prediction to the same unseen fix.
                residual = float(np.hypot(*(est.ins.p - at)[:2]))
                rows.append((m.t - opened, float(np.hypot(*(cut.ins.p - at)[:2])),
                             float(np.sqrt(CHI2_95 * np.linalg.eigvalsh(cut.ins.P[:2, :2])[-1])), opened, was, residual))
                if m.t - opened >= AFTER[-1]:
                    cut = None
            est.update(m)
            if cut is None and m.t >= WARM_UP:
                cut, opened, was = copy.deepcopy(est), m.t, int(bool(est.ins.flags))
        else:
            est.update(m)
            if cut is not None:
                cut.update(m)
    return _complete(rows), est.rejected, est.fixes


MAX_OFFSET_S = 0.5


def _complete(rows):
    """Retain one actual fix near each endpoint. Never extrapolate across absent fixes."""
    windows = {}
    for row in rows:
        window = windows.setdefault(row[3], {})
        for s in AFTER:
            delta = abs(row[0] - s)
            if delta <= MAX_OFFSET_S and (s not in window or delta < abs(window[s][0] - s)):
                window[s] = row
    return [window[s] for window in windows.values() if len(window) == len(AFTER) for s in AFTER]


def summary(flights, *, split=True):
    windows = [np.asarray(f[0], dtype=float).reshape(-1, len(AFTER), 6) for f in flights]
    all_rows = np.concatenate(windows) if windows else np.empty((0, len(AFTER), 6))
    out = {"windows": len(all_rows), "windows_per_log": [len(w) for w in windows],
           "fixes": sum(f[2] for f in flights), "fixes_refused": sum(f[1] for f in flights),
           "good_fixes_refused": round(sum(f[1] for f in flights) / max(1, sum(f[2] for f in flights)), 4),
           "already_coasting": int(all_rows[:, 0, 4].sum()), "after": {}}
    if len(all_rows):
        if not np.isfinite(all_rows).all():
            raise ValueError("non-finite withheld-fix comparison")
        for j, s in enumerate(AFTER):
            dt, e, c, _, _, uncut = all_rows[:, j, :].T
            out["after"][str(s)] = {"median_m": round(float(np.median(e)), 2),
                                    "p90_m": round(float(np.percentile(e, 90)), 2),
                                    "uncut_prediction_median_m": round(float(np.median(uncut)), 2),
                                    "max_time_offset_s": round(float(np.max(abs(dt - s))), 3),
                                    "median_claimed_95_m": round(float(np.median(c)), 2),
                                    "inside_claim": round(float((e <= c).mean()), 3)}
    if split:
        # Keep the unconditional figures. This extra stratum isolates loss from prior divergence.
        subset = [([r for r in f[0] if not r[4]], 0, 0) for f in flights]
        conditional = summary(subset, split=False)
        out["accepted_at_start"] = {k: conditional[k] for k in ("windows", "windows_per_log", "after")}
    return out


def simulated(kind, times, seeds):
    logs, _ = simulate("open_sky" if times == 1 else f"flight:imu={times:g}", tuple(str(s) for s in seeds))
    return summary([withhold(kind, log.home, log) for log in logs])


def compare(paths, seeds=8, say=print):
    if not paths or seeds < 1:
        raise ValueError("supply a log and at least one simulation seed")
    out = {"kind": "navigation filter on recorded sensors, GPS withheld in software",
           "logs": [], "real": {}, "simulated": {}, "warm_up_s": WARM_UP, "max_offset_s": MAX_OFFSET_S,
           "simulated_seeds": list(range(1, seeds + 1))}
    logs = []
    for p in paths:
        home, m, facts, params = read(p)
        if any(s["sha256"] == facts["sha256"] for s in out["logs"]):
            raise ValueError("duplicate log")
        with settings(params) as used:
            noise = {k: float(v) for k, v in used.items()}
        if logs and noise != out["settings"]:
            raise ValueError("different IMU noise settings, compare these logs separately")
        out["settings"] = noise
        out["logs"].append(facts)
        logs.append((home, m, params))
    say("log read; replaying")
    baseline = [withhold(Replayed, h, m) for h, m, _ in logs]
    out["real"]["as shipped"] = summary(baseline)
    flown = []
    for h, m, params in logs:
        with settings(params):
            flown.append(withhold(Retuned, h, m))
    out["real"]["with PX4's noise settings"] = summary(flown)
    for i, facts in enumerate(out["logs"]):
        facts["as_shipped"] = summary([baseline[i]])
        facts["retuned"] = summary([flown[i]])
    if not out["real"]["as shipped"]["windows"]:
        raise ValueError("no complete windows with all GPS reference fixes after warm-up")
    for times in (1, 10):
        say(f"simulating the same test with an IMU {times:g} times its datasheet error")
        out["simulated"][f"as shipped, IMU x{times}"] = simulated(Replayed, times, range(1, seeds + 1))
    with settings(logs[0][2]):
        out["simulated"]["with PX4's noise settings, IMU x10"] = simulated(Retuned, 10, range(1, seeds + 1))
    return out


def text(r) -> str:
    lines = [f"{'':46}{'windows':>8}{'refused':>9}" + "".join(f"{s:>7} s" for s in AFTER) + f"{'inside claim':>14}"]
    for group in ("real", "simulated"):
        for name, s in r[group].items():
            lines.append(f"{group + ', ' + name:46}{s['windows']:>8}{100 * s['good_fixes_refused']:>8.1f}%" + "".join(
                f"{s['after'][str(k)]['median_m']:>9.1f}" if str(k) in s["after"] else f"{'n/a':>9}" for k in AFTER)
                + (f"{100 * s['after'][str(AFTER[-1])]['inside_claim']:>13.0f}%" if str(AFTER[-1]) in s["after"] else ""))
    if any(x["simulated_hardware"] for x in r["logs"]):
        lines.append("NOTE: a log here was itself made by a simulator. It says nothing about real sensors.")
    for label, s in r["real"].items():
        lines.append(f"{label} started {s['already_coasting']} of {s['windows']} windows with a rejected fix.")
    return "\n".join(lines) + "\n\nMedian distance from a withheld fix in metres, including error present before cutoff. 'Refused' counts rejected reference fixes.\n" \
        "'Inside claim' is how often the final distance stayed inside the filter's own 95% radius."


def add_arguments(p):
    p.add_argument("log", nargs="+", help="PX4 .ulg files")
    p.add_argument("--runs", type=int, default=8, help="simulated flights to compare with")
    p.add_argument("--out", help="write the numbers here as JSON (no positions)")


def main(a) -> int:
    r = compare(a.log, a.runs)
    print(text(r))
    if a.out:
        Path(a.out).write_text(json.dumps(r, indent=1, allow_nan=False) + "\n", encoding="utf-8")
    return 0
