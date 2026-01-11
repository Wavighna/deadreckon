from __future__ import annotations

from ..types import Align, Flags, Imu, Measurement, NavSolution
from .ins import INS


class DeadReckoning:
    """Inertial only. It can't be spoofed and can't be corrected: the floor."""

    def reset(self, home, t0):
        self.ins = INS()
        self.ins.reset(home, t0)
        self.ins.flags = Flags.COASTING

    def update(self, m: Measurement) -> NavSolution:
        if isinstance(m, Align):
            self.ins.align(m)
        elif isinstance(m, Imu):
            self.ins.propagate(m)
        return self.ins.solution()
