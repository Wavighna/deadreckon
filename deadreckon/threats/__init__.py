"""What the adversary does to the sky, expressed as arithmetic on simulated measurements.

A threat has named phases and a `spoof` method. Add one by registering it here.
"""
from . import spec
from .gps_loss import GpsLoss
from .slow_drift import OpenSky, SlowDrift

THREATS = {"open_sky": OpenSky, "slow_drift": SlowDrift, "gps_loss": GpsLoss}


def get(name):
    """A threat by its name, or by a description such as "jump:size=80+flight:gust=2" (see spec.py)."""
    if name in THREATS:
        return THREATS[name]()
    try:
        return spec.Attack(name)
    except ValueError as e:
        raise ValueError(f"unknown threat {name!r}; choose from {sorted(THREATS)} or describe one: {e}") from None


def known(name):
    """For argparse: returns the name if it means something, else explains why not."""
    import argparse
    try:
        get(name)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None
    return name
