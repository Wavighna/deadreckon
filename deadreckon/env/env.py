"""Turns (threat, seeds) into measurement logs, with truth kept apart from them."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from functools import lru_cache

import numpy as np

from .. import threats
from ..rng import SIM_VERSION
from ..sensors import Sky, align, counts, erred
from ..sensors.align import LSB as LSB_ALIGN, SIGMA as ALIGN_SIGMA
from ..sensors.gnss import LSB_RANGE, LSB_RATE, LSB_SAT_POS, LSB_SAT_VEL
from ..sensors.imu import LSB_THETA, LSB_V, TACTICAL
from ..truth import DT, fly
from ..types import Align, GeoPoint, Gnss, Imu

GNSS_EVERY = 50  # IMU samples per GNSS epoch, so 1 Hz


class TruthSealed(RuntimeError):
    pass


@dataclass(frozen=True)
class MeasurementLog:
    """Everything one estimator will see in one run, as integers. Contains no truth."""
    home: GeoPoint
    align: np.ndarray
    imu: np.ndarray
    gnss: tuple  # per epoch: (prn, pr, prr, sat_pos, sat_vel)

    def sha256(self) -> str:
        h = hashlib.sha256()
        head = {"sim": SIM_VERSION, "dt": DT, "gnss_every": GNSS_EVERY,
                "home": [int(round(x * 1e6)) for x in (self.home.lat, self.home.lon, self.home.alt)]}
        h.update(json.dumps(head, sort_keys=True).encode())
        for a in (self.align, self.imu, *(x for epoch in self.gnss for x in epoch)):
            h.update(np.ascontiguousarray(a).astype("<i8").tobytes())
        return h.hexdigest()

    def __iter__(self):
        a = self.align * LSB_ALIGN
        q = a[6:] / np.sqrt((a[6:] ** 2).sum())
        yield Align(0.0, a[:3], a[3:6], q, np.diag(ALIGN_SIGMA ** 2))
        dtheta, dv = self.imu[:, :3] * LSB_THETA, self.imu[:, 3:] * LSB_V
        for k in range(len(dv)):
            t = (k + 1) * DT
            yield Imu(t, DT, dtheta[k], dv[k])
            if (k + 1) % GNSS_EVERY == 0:
                prn, pr, prr, sp, sv = self.gnss[(k + 1) // GNSS_EVERY - 1]
                yield Gnss(t, prn, pr * LSB_RANGE, prr * LSB_RATE, sp * LSB_SAT_POS, sv * LSB_SAT_VEL)


class Flights:
    """Some seeds flown once. Any number of attacks can then be tried on them, which is what makes large
    campaigns affordable: the flights are the slow part to simulate.

    `conditions` is one {"gust", "speed", "imu"} for all the seeds, or a list with one for each."""

    def __init__(self, seeds, duration=450.0, conditions=None):
        how = conditions or threats.OpenSky.conditions
        if not isinstance(how, dict):
            how = {k: np.array([c[k] for c in how], float) for k in ("gust", "speed", "imu")}
        self.seeds, self.how = tuple(seeds), how
        self.truth = truth = fly(seeds, duration, how["gust"], how["speed"])
        self.epochs = np.arange(GNSS_EVERY, len(truth.t), GNSS_EVERY)
        self.t = truth.t[self.epochs]
        self.sky = Sky(seeds, self.t, truth.p[self.epochs], truth.v[self.epochs], truth.home)
        self.align = align(seeds, truth)
        self._imu = None

    def imu(self, th, i=None):
        """IMU counts as upset by a threat, (T, N, 6), for flight number `i` or for all of them."""
        t, dt = self.truth.t[1:], self.truth.t[1] - self.truth.t[0]
        pick, seeds = (slice(None), self.seeds) if i is None else ([i], (self.seeds[i],))
        noise = th.extra_noise(seeds, t)
        if noise is None:
            if self._imu is None:
                self._imu = erred(self.seeds, self.truth, TACTICAL.worse(self.how["imu"]))
            dtheta, dv = (x[:, pick] for x in self._imu)
        else:
            one = replace(self.truth, dtheta=self.truth.dtheta[:, pick], dv=self.truth.dv[:, pick])
            worse = np.broadcast_to(self.how["imu"], (len(self.seeds),))[pick]
            dtheta, dv = erred(seeds, one, TACTICAL.worse(worse), noise)
        dtheta, dv = dtheta.copy(), dv.copy()
        th.imu_fault(seeds, t, dt, dtheta, dv)
        return counts(dtheta, dv)

    def gnss(self, th, i=None):
        """Everything the receiver hears under a threat, as counts: {visible, pr, prr, sat_pos, sat_vel}."""
        pick, seeds = (slice(None), self.seeds) if i is None else ([i], (self.seeds[i],))
        heard = self.sky.heard(th.spoof(seeds, self.t), pick)
        black = th.blackout(seeds, self.t)
        if black is not None:  # a GPS outage: every satellite drops at those epochs
            heard["visible"][black] = False
        back = th.rewind(seeds, self.t)
        if back is not None:  # a replay: the receiver hears a genuine recording from earlier
            e = np.arange(len(self.t))[:, None] - np.rint(back / (self.t[1] - self.t[0])).astype(int)
            heard = {k: v[e.clip(0), np.arange(len(seeds))] for k, v in heard.items()}
        return heard

    def log(self, i, imu, heard, column=None) -> MeasurementLog:
        """Flight `i` as one estimator's input, from the given column of `imu` and `heard` (default `i`)."""
        c = i if column is None else column
        epochs = []
        for e in range(len(self.t)):
            s = np.flatnonzero(heard["visible"][e, c])
            epochs.append((s, *(heard[key][e, c, s] for key in ("pr", "prr", "sat_pos", "sat_vel"))))
        return MeasurementLog(self.truth.home[i], self.align[i], imu[:, c], tuple(epochs))


@lru_cache(maxsize=4)
def simulate(threat: str, seeds: tuple):
    """Returns (logs, truth) for a tuple of seeds, simulated as one batch."""
    th = threats.get(threat)
    f = Flights(seeds, th.duration, th.conditions)
    imu, heard = f.imu(th), f.gnss(th)
    return tuple(f.log(i, imu, heard) for i in range(len(seeds))), f.truth


class Env:
    """One run, for writing and debugging an estimator:

        env = Env("slow_drift", seed=7)
        est.reset(env.home, 0.0)
        for m in env:
            solution = est.update(m)
        env.truth_log  # only now

    The seal here is a guard against accidents. `bench` uses a separate process.
    """

    def __init__(self, threat="slow_drift", seed=7):
        (self._log,), self._truth = simulate(threat, (str(seed),))
        th = threats.get(threat)
        self.phases = dict(zip(th.phase_names, th.phases((str(seed),))[0, 1:]))  # name: end time
        self.home = self._log.home
        self.replay_sha256 = self._log.sha256()
        self._done = False

    def __iter__(self):
        self._done = False
        yield from self._log
        self._done = True

    @property
    def truth_log(self):
        if not self._done:
            raise TruthSealed("truth_log opens after every measurement has been consumed")
        return {"t": self._truth.t, "p": self._truth.p[:, 0], "v": self._truth.v[:, 0],
                "q": self._truth.q[:, 0]}
