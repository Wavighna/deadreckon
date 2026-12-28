"""The hunter's view of ArduPilot and PX4: complete flights in their own simulators, truth from their own logs.

These are full autopilot flights, never mixed with navigation-only counts. Timing varies a little between
runs, so a failure must happen on every one of `repeats` flights before it is kept.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from ..ardupilot import run as flying, sitl as ap
from ..ardupilot.analysis import Stuttered, first_lasting, is_doubt
from ..ardupilot.install import cache_root  # noqa: F401  (kept beside the other installers' cache)
from ..rng import Stream
from . import mix

AFTER = 60.0  # s watched after the fault stops
FULL = (0, 0, "even")

# Shared by both autopilots. (default, lowest accepted, highest accepted)
SHARED = {
    "lie": {"jump": (0.0, 0.0, 1000.0), "accel": (0.02, 0.0, 1.0), "speed": (0.0, 0.0, 20.0), "cap": (0.0, 0.0, 5000.0),
            "heading": (90.0, 0.0, 360.0), "climb": (0.0, -90.0, 90.0)},
    "replay": {"delay": (30.0, 1.0, 85.0)},
    "loss": {},
    "baro_offset": {"size": (40.0, -500.0, 500.0)},
    "compass_offset": {"size": (0.15, 0.0, 2.0)},
    "wind": {"speed": (5.0, 0.0, 15.0), "from": (0.0, 0.0, 360.0)},
    "when": {"start": (90.0, 30.0, 300.0), "length": (120.0, 2.0, 600.0)},
}
SHARED_FAULTS = {
    "lie": (5, {"jump": ((0, 0, 5, 15, 40, 100, 300), None, "choice"), "speed": (0.2, 12, "log"), "accel": (0.01, 0.5, "log"),
                "cap": ((0, 0, 20, 60, 200), None, "choice"), "heading": (0, 360, "even"), "climb": ((0, 0, 0, 30, 90, -90), None, "choice")}),
    "replay": (2, {"delay": (1, 80, "log")}),
    "loss": (2, {}),
    "baro_offset": (1, {"size": (5, 200, "log")}),
    "compass_offset": (1, {"size": (0.02, 0.6, "log")}),
    "wind": (1, {"speed": (2, 12, "log"), "from": (0, 360, "even")}),
}
# Settings a team might plausibly fly with: name -> (default, lowest, highest, values to try).
CONFIG = {
    "ardupilot": {"EK3_GLITCH_RAD": (25, 0, 100, (0, 10, 50, 100)), "EK3_POS_I_GATE": (500, 100, 1000, (300, 1000)),
                  "EK3_VEL_I_GATE": (500, 100, 1000, (300, 1000)), "EK3_GPS_CHECK": (31, 0, 255, (0,)),
                  "EK3_SRC1_POSZ": (1, 0, 6, (3,)), "EK3_SRC1_YAW": (1, 0, 8, (8,))},
    "px4": {"EKF2_GPS_P_GATE": (5, 1, 100, (3, 10)), "EKF2_GPS_V_GATE": (5, 1, 100, (3, 10)),
            "EKF2_NOAID_TOUT": (5e6, 5e5, 1e7, (1e6, 1e7)), "EKF2_HGT_REF": (1, 0, 3, (0,)),
            "EKF2_GPS_CHECK": (245, 0, 511, (0,)), "EKF2_BARO_GATE": (5, 1, 100, (3,))},
}
IMU = {"gyro_bias": ({"size": (0.03, 0.0, 1.0)}, (1, {"size": (0.002, 0.1, "log")})),
       "accel_bias": ({"size": (1.0, 0.0, 10.0)}, (1, {"size": (0.05, 3, "log")}))}


def mission(vehicle, seed):
    """Route 0 is the published default mission. The rest turn, stretch and climb it, by seed."""
    text, number = ap.default_mission(vehicle), seed.rpartition("/")[2]
    if number == "0":
        return text
    u = Stream(seed, "autopilot-route").uniform((8, 3))
    turn, stretch, mirror = 2 * math.pi * u[0, 0], 0.8 + 0.6 * u[0, 1], 1 if u[0, 2] < 0.5 else -1
    rows = text.splitlines()
    lat, lon = (float(x) for x in rows[1].split()[8:10])
    k = 111319.5 * math.cos(math.radians(lat))
    for i in range(2, len(rows)):
        f = rows[i].split()
        if f[3] not in ("16", "22"):
            continue
        n, e = (float(f[8]) - lat) * 111319.5, mirror * (float(f[9]) - lon) * k
        n, e = stretch * (n * math.cos(turn) - e * math.sin(turn)), stretch * (n * math.sin(turn) + e * math.cos(turn))
        if f[3] == "16":
            n, e, f[10] = n + 200 * (u[i % 8, 0] - 0.5), e + 200 * (u[i % 8, 1] - 0.5), f"{float(f[10]) + 40 * u[i % 8, 2]:.0f}"
        f[8], f[9] = f"{lat + n / 111319.5:.7f}", f"{lon + e / k:.7f}"
        rows[i] = " ".join(f)
    return "\n".join(rows) + "\n"


class Autopilot:
    kind, repeats, frame = "full autopilot flights", 2, "when"
    grid, flights = 9, 4
    tolerance = 15.0  # m: run-to-run differences of a live simulator

    def __init__(self, name, limit=50.0, workers=None, binary=None, source=None, limit_vertical=30.0, speedup=None):
        self.stack, _, self.vehicle = name.partition("-")
        if self.stack not in flying.STACKS or self.vehicle not in ("plane", "copter"):
            raise ValueError("the autopilot must be ardupilot-plane, ardupilot-copter, px4-plane or px4-copter")
        self.name, self.limit, self.limit_vertical = name, limit, limit_vertical
        self.sitl, self.install = flying.STACKS[self.stack]
        self.speedup = speedup or float(os.environ.get("DEADRECKON_SPEEDUP", "20"))
        self.workers = workers or max(1, (os.cpu_count() or 4) // 2)
        self.own = binary or source
        self.binary = Path(binary) if binary else self.install.binary(self.vehicle, source=source)
        if not self.binary.exists():
            raise ValueError(f"no simulator at {self.binary}")
        config = CONFIG[self.stack]
        self.families = {**SHARED, **{f: a for f, (a, _) in IMU.items() if f in self.sitl.FAULTS},
                         "config": {k: v[:3] for k, v in config.items()}}
        self.faults = {**SHARED_FAULTS, **{f: b for f, (_, b) in IMU.items() if f in self.sitl.FAULTS},
                       # mostly defaults, so that a drawn configuration changes one or two things
                       "config": (1, {k: ((v[0],) * 6 + v[3], None, "choice") for k, v in config.items()})}

    def __enter__(self):
        self.pool = ThreadPoolExecutor(self.workers)
        return self

    def __exit__(self, *_):
        self.pool.shutdown(cancel_futures=True)

    def describe(self):
        return {"estimator": self.name, "version": "(own build)" if self.own else self.install.VERSION,
                "commit": None if self.own else getattr(self.install, "COMMIT", None),
                "limit_m": self.limit, "limit_vertical_m": self.limit_vertical, "speedup": self.speedup}

    def seeds(self, name, n):
        return [f"route/{i}" for i in range(n)]  # the same few routes for every hunt

    def draw(self, s):
        u, names, out = s.uniform((3,)), list(self.faults), {}
        for _ in range(1 + (u[0] > 0.5) + (u[0] > 0.85)):
            x = s.uniform() * sum(self.faults[f][0] for f in names)
            for f in names:
                x -= self.faults[f][0]
                if x <= 0:
                    break
            names.remove(f)
            out[f] = {k: mix._draw(float(s.uniform()), *how) for k, how in self.faults[f][1].items()}
        if not set(out) - {"wind", "config"}:  # those two are circumstances, not faults
            return self.draw(s)
        out["when"] = {"start": round(60 + 60 * u[1]), "length": round(10 * (15 ** u[2]))}
        return out

    # --- flying

    def test(self, parts, seed):
        """(scenario, test) as the `deadreckon ardupilot` and `px4` commands use them."""
        if not isinstance(parts, dict):
            from ..threats import spec
            parts = spec.parse(parts, self.families)
        full = lambda f: {**{k: v[0] for k, v in self.families[f].items()}, **parts.get(f, {})}
        when, lie, params = full("when"), full("lie") if "lie" in parts else None, dict(parts.get("config", {}))
        params = {k: v for k, v in params.items() if v != CONFIG[self.stack][k][0]}
        if "wind" in parts:
            w = full("wind")
            a = math.radians(w["from"])
            params.update({"SIM_WIND_SPD": w["speed"], "SIM_WIND_DIR": w["from"]} if self.stack == "ardupilot" else
                          {"SIH_WIND_N": round(-w["speed"] * math.cos(a), 3), "SIH_WIND_E": round(-w["speed"] * math.sin(a), 3)})
        more = {}
        if lie:
            h, c = math.radians(lie["heading"]), math.radians(lie["climb"])
            moving = {"accel": lie["accel"], "speed": lie["speed"]} if lie["speed"] else {}
            more = {"dir": tuple(round(x, 6) for x in (math.cos(c) * math.cos(h), math.cos(c) * math.sin(h), math.sin(c))),
                    "jump": lie["jump"], "cap": lie["cap"], **moving}
        scenario = ap.Scenario(start=when["start"], duration=when["length"], after=AFTER, loss="loss" in parts,
                               delay=full("replay")["delay"] if "replay" in parts else 0.0,
                               faults=tuple((f, full(f)["size"]) for f in ("baro_offset", "compass_offset", "gyro_bias", "accel_bias") if f in parts), **more)
        text = mission(self.vehicle, seed)
        return scenario, {"vehicle": self.vehicle, "autopilot": self.stack, "mission": text, "home": ap.HOME if text.split()[0] else None,
                          "params": params, "speedup": self.speedup, "limit": self.limit, "limit_vertical": self.limit_vertical}

    def one(self, text, seed, keep=None):
        """One flight, judged. `keep` is a folder for its log."""
        scenario, test = self.test(text, seed)
        work = Path(tempfile.mkdtemp(prefix="deadreckon-hunt-"))
        try:
            fingerprint, log, f = flying._fly(self.binary, work / "flight", test, scenario)
            if keep:
                keep.mkdir(parents=True, exist_ok=True)
                shutil.copy2(log, keep / f"flight{log.suffix}")  # names the computer: do not publish it
                (keep / "test.json").write_text(json.dumps({**test, "scenario": vars(scenario), "inputs_sha256": fingerprint}, indent=1), encoding="utf-8")
        except (ap.SimulationFailed, Stuttered) as e:
            return {"broken": re.sub(r"/\S+", "...", str(e))[:300], "unsafe": False, "misled": False, "stuck": False, "worst_m": 0.0, "end_m": 0.0,
                    "unsafe_at_s": None}, None
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return self.judge(f, scenario), f

    def judge(self, f, scenario):
        t, on = f.t, scenario.start
        bad = (t >= on) & ((f.miss > self.limit) | (f.miss_up > self.limit_vertical))
        claims_ok = (f.miss <= self.limit) | (f.claim < self.limit)
        end = t >= t[-1] - 5
        doubts = [a for a, m in f.messages if a >= on and is_doubt(m)]
        rejected = first_lasting(t, (t >= on) & (f.ratio >= 1))
        noticed = min([*doubts, *([rejected] if rejected is not None else [])], default=None)
        planned = scenario.start + scenario.duration + scenario.after
        unsafe = first_lasting(t, bad)
        return {"unsafe": unsafe is not None, "unsafe_at_s": unsafe, "misled": first_lasting(t, bad & claims_ok) is not None,
                "stuck": bool(bad[end].all()) and t[-1] > on + scenario.duration + 30, "worst_m": float(f.miss[t >= on].max(initial=0)),
                "worst_vertical_m": float(f.miss_up[t >= on].max(initial=0)), "end_m": float(f.miss[-1]), "end_vertical_m": float(f.miss_up[-1]),
                "noticed_at_s": noticed, "came_down_at_s": float(t[-1]) if t[-1] < planned - 5 else None,
                "lowest_height_m": float(-f.truth[t > 45, 2].max(initial=-1e3))}

    def fly(self, jobs):
        """Results in order. A simulator that broke is tried once more, then reported, never counted as a failure."""
        def go(job):
            r, _ = self.one(*job)
            return self.one(*job)[0] if "broken" in r else r
        return list(self.pool.map(go, jobs))

    def record(self, folder, text, seed):
        r, f = self.one(text, seed, keep=folder)
        if f is None:
            raise ap.SimulationFailed(r["broken"])
        s = slice(None, None, 5)
        shown = {"t": f.t[s].round(1).tolist(), "p": f.truth[s].round(1).tolist(), "q": f.belief[s].round(1).tolist(),
                 "scale": f.claim[s].round(1).tolist(), "on": f.spoof[0] if f.spoof else 0.0, "off": f.spoof[1] if f.spoof else 0.0}
        np.savez_compressed(folder / "flight.npz", t=f.t, truth=f.truth, p=f.belief, claim=f.claim, ratio=f.ratio)
        (folder / "messages.txt").write_text("".join(f"{a:8.1f} s  {m}\n" for a, m in f.messages), encoding="utf-8")
        return r, shown
