"""What the adversary does to the sky, expressed as arithmetic on simulated measurements.

A threat has named phases and a `spoof` method. Add one by registering it here.
"""
from .gps_loss import GpsLoss
from .slow_drift import OpenSky, SlowDrift

THREATS = {"open_sky": OpenSky, "slow_drift": SlowDrift, "gps_loss": GpsLoss}


def get(name):
    try:
        return THREATS[name]()
    except KeyError:
        raise ValueError(f"unknown threat {name!r}; choose from {sorted(THREATS)}") from None
