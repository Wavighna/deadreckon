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
    """PX4's own noise settings from the log, turned into this filter's terms. Chosen before looking at any result.

    PX4 states noise per 10 ms filter step; this filter wants it per root second.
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

def read(path):
    """(home, [measurements], facts, parameters) from a PX4 log. Facts hold no position, name or serial number."""
    try:
        from pyulog import ULog
    except ImportError:
        raise ValueError("reading ULog files needs: pip install 'deadreckon[sitl]'") from None
    log = ULog(str(path), ["sensor_combined", "vehicle_gps_position", "vehicle_attitude", "estimator_sensor_bias"])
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

    delay = float(log.initial_parameters.get("EKF2_GPS_DELAY", 110)) / 1e3
    scale = 1.0 if np.abs(g["lat"]).max() <= 90 else 1e-7
    lat, lon, alt = g["lat"] * scale, g["lon"] * scale, g["alt"] * (1.0 if scale == 1 else 1e-3)
    fresh = np.r_[True, np.diff(g["time_utc_usec"].astype(float)) != 0]
    good = fresh & (g["fix_type"] >= 3) & (g["eph"] < 5)
    if good.sum() < 60:
        raise ValueError("fewer than 60 good GPS fixes")
    tg = g["timestamp"] / 1e6 - delay
    first = np.flatnonzero(good)[0]
    home = GeoPoint(float(lat[first]), float(lon[first]), float(alt[first]))
    R, origin = geo.ned_to_ecef(home.lat, home.lon), geo.ecef(home.lat, home.lon, home.alt)
    p = geo.mtv(R, geo.ecef(lat, lon, np.asarray(alt, float)) - origin)
    v = np.column_stack([g[f"vel_{x}_m_s"] for x in "ned"]).astype(float)

    t0 = tg[first]
    fixes = [Fix(tg[i] - t0, p[i], v[i], np.diag(np.r_[[g["eph"][i] ** 2 / 2] * 2, g["epv"][i] ** 2]) / (SIGMA_CODE ** 2 + SIGMA_SLOW ** 2),
                 float(g["s_variance_m_s"][i])) for i in np.flatnonzero(good)]
    ta = a["timestamp"] / 1e6
    k = int(np.abs(ta - t0).argmin())
    q = np.array([a[f"q[{i}]"][k] for i in range(4)], float)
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
             "simulated_hardware": "SITL" in str(log.msg_info_dict.get("ver_hw", "")).upper(),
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
                rows.append((m.t - opened, float(np.hypot(*(cut.ins.p - at)[:2])),
                             float(np.sqrt(CHI2_95 * np.linalg.eigvalsh(cut.ins.P[:2, :2])[-1])), opened, was))
                if m.t - opened >= AFTER[-1]:
                    cut = None
            est.update(m)
            if cut is None and m.t >= WARM_UP:
                cut, opened, was = copy.deepcopy(est), m.t, int(bool(est.ins.flags))
        else:
            est.update(m)
            if cut is not None:
                cut.update(m)
    # Keep whole windows only, so that every duration is measured on the same ones.
    whole = {r[3] for r in rows if r[0] >= AFTER[-1] - 0.01}
    return [r for r in rows if r[3] in whole], est.rejected, est.fixes


def summary(flights):
    rows = [r for f in flights for r in f[0]]
    out = {"windows": len({(i, r[3]) for i, f in enumerate(flights) for r in f[0]}),
           "good_fixes_refused": round(sum(f[1] for f in flights) / max(1, sum(f[2] for f in flights)), 4), "after": {}}
    for s in AFTER:
        near = {}
        for i, f in enumerate(flights):
            for r in f[0]:
                best = near.get((i, r[3]))
                if best is None or abs(r[0] - s) < abs(best[0] - s):
                    near[i, r[3]] = r
        e, c = np.array([r[1] for r in near.values()]), np.array([r[2] for r in near.values()])
        if len(e):
            out["after"][str(s)] = {"median_m": round(float(np.median(e)), 2), "p90_m": round(float(np.percentile(e, 90)), 2),
                                    "median_claimed_95_m": round(float(np.median(c)), 2), "inside_claim": round(float((e <= c).mean()), 3)}
    return out


def simulated(kind, times, seeds):
    logs, _ = simulate("open_sky" if times == 1 else f"flight:imu={times:g}", tuple(str(s) for s in seeds))
    return summary([withhold(kind, log.home, log) for log in logs])


def compare(paths, seeds=8, say=print):
    out = {"kind": "navigation filter on recorded sensors, GPS withheld in software", "logs": [], "real": {}, "simulated": {}}
    logs = []
    for p in paths:
        home, m, facts, params = read(p)
        out["logs"].append({"file": Path(p).name, **facts})
        logs.append((home, m, params))
    say("log read; replaying")
    out["real"]["as shipped"] = summary([withhold(Replayed, h, m) for h, m, _ in logs])
    flown = []
    for h, m, params in logs:
        with settings(params) as used:
            flown.append(withhold(Retuned, h, m))
    out["real"]["with PX4's noise settings"] = summary(flown)
    out["settings"] = {k: float(f"{v:.4g}") for k, v in used.items()}
    for times in (1, 10):
        say(f"simulating the same test with an IMU {times:g} times its datasheet error")
        out["simulated"][f"as shipped, IMU x{times}"] = simulated(Replayed, times, range(1, seeds + 1))
    with settings(logs[-1][2]):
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
    return "\n".join(lines) + "\n\nMedian drift in metres after each time without GPS. 'Refused' is the share of good fixes the filter rejected.\n" \
        "'Inside claim' is how often the drift at the end stayed inside the filter's own 95% radius."


def add_arguments(p):
    p.add_argument("log", nargs="+", help="PX4 .ulg files")
    p.add_argument("--runs", type=int, default=8, help="simulated flights to compare with")
    p.add_argument("--out", help="write the numbers here as JSON (no positions)")


def main(a) -> int:
    r = compare(a.log, a.runs)
    print(text(r))
    if a.out:
        Path(a.out).write_text(json.dumps(r, indent=1) + "\n", encoding="utf-8")
    return 0
