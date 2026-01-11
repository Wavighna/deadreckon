"""Loose EKF plus a memory: it checks GNSS against where inertial says it should be.

A slow spoofer beats an innovation gate because the filter follows it a little at a time. So keep
"witnesses": copies of the filter that stopped listening to GNSS at various times in the past. When
GNSS drifts away from any of them by more than inertial error can explain, GNSS is lying. Go back to
the oldest witness that can prove it and coast from there.

A condemned signal stays condemned while its track is continuous, however plausible it looks once
inertial error has grown. It is reconsidered only after it jumps, as it does when a spoofer lets go.
"""
from __future__ import annotations

import numpy as np

from ..types import Align, Flags, Gnss, Imu
from .loose_ekf import H, LooseEKF

WITNESS_PERIOD = 40.0  # s between witnesses
WITNESSES = 5          # so the oldest is 160-200 s old
ALARM = 30.0           # chi-square, 6 dof
ALARM_COUNT = 3        # consecutive epochs
READMIT = 16.8         # chi-square, 6 dof, 99%
READMIT_COUNT = 10
JUMP = 10.0            # m between epochs, beyond what the measured velocity explains


class MonitoredEKF(LooseEKF):

    def reset(self, home, t0):
        super().reset(home, t0)
        self.witnesses, self.t_witness = [], t0
        self.coasting, self.count = False, 0

    def update(self, m):
        if isinstance(m, Imu):
            for w in self.witnesses:
                w.propagate(m)
        elif isinstance(m, Align):
            self.t_witness = m.t
        return super().update(m)

    def on_gnss(self, m: Gnss):
        if self.coasting:
            self.try_readmit(m)
            return
        super().on_gnss(m)
        fix, proof = self.last_fix, None
        for w in self.witnesses:
            w.flush()
            self.age_gnss_error(w, fix[2], self.last_dt)
            if proof is None and self.innovation(w, fix)[2] > ALARM:
                proof = w
        self.count = self.count + 1 if proof else 0
        if self.count >= ALARM_COUNT:
            self.ins, self.offset, self.jumped = proof, None, False
            self.ins.flags = Flags.COASTING | Flags.SPOOF_DETECTED
            self.witnesses, self.coasting, self.count = [], True, 0
        elif m.t - self.t_witness >= WITNESS_PERIOD:
            self.witnesses = (self.witnesses + [self.ins.fork()])[-WITNESSES:]
            self.t_witness = m.t

    def fix(self, m):
        self.last_fix, self.last_dt = super().fix(m)
        return self.last_fix, self.last_dt

    def try_readmit(self, m: Gnss):
        fix, dt = self.fix(m)
        self.age_gnss_error(self.ins, fix[2], dt)
        r, S, nis = self.innovation(self.ins, fix)
        offset, slip = fix[0] - self.ins.p, (fix[1] - self.ins.v) * dt
        if self.offset is not None and np.abs(offset - self.offset - slip).max() > JUMP:
            self.jumped = True
        self.offset = offset
        self.count = self.count + 1 if self.jumped and nis < READMIT else 0
        if self.count >= READMIT_COUNT:
            self.ins.correct(r, S, H)
            self.ins.flags = Flags.NOMINAL
            self.coasting, self.count, self.t_witness = False, 0, m.t
