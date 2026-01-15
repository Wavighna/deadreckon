"""Turns (threat, seeds) into measurement logs, with truth kept apart from them."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from .. import threats
from ..rng import SIM_VERSION
from ..sensors import align, gnss, imu
from ..sensors.align import LSB as LSB_ALIGN, SIGMA as ALIGN_SIGMA
from ..sensors.gnss import LSB_RANGE, LSB_RATE, LSB_SAT_POS, LSB_SAT_VEL
from ..sensors.imu import LSB_THETA, LSB_V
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


@lru_cache(maxsize=4)
def simulate(threat: str, seeds: tuple):
    """Returns (logs, truth) for a tuple of seeds, simulated as one batch."""
    th = threats.get(threat)
    truth = fly(seeds, th.duration)
    k = np.arange(GNSS_EVERY, len(truth.t), GNSS_EVERY)
    t = truth.t[k]
    sky = gnss(seeds, t, truth.p[k], truth.v[k], truth.home, th.spoof(seeds, t))
    black = th.blackout(seeds, t)
    if black is not None:  # a GPS outage: every satellite drops at those epochs
        sky["visible"][black] = False
    al, im = align(seeds, truth), imu(seeds, truth)
    logs = []
    for i in range(len(seeds)):
        epochs = []
        for e in range(len(t)):
            s = np.flatnonzero(sky["visible"][e, i])
            epochs.append((s, *(sky[key][e, i, s] for key in ("pr", "prr", "sat_pos", "sat_vel"))))
        logs.append(MeasurementLog(truth.home[i], al[i], im[:, i], tuple(epochs)))
    return tuple(logs), truth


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
