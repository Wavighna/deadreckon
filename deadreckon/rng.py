"""Seeded noise that stays the same across NumPy versions.

NumPy guarantees Philox's raw bits but not its normal sampler, so we convert the bits ourselves.
"""
from __future__ import annotations

import hashlib

import numpy as np

SIM_VERSION = "0.1.0"


class Stream:
    """Independent noise for one (seed, channel) pair."""

    def __init__(self, seed, channel: str):
        digest = hashlib.sha256(f"deadreckon|{SIM_VERSION}|{seed}|{channel}".encode()).digest()
        self._bits = np.random.Philox(key=int.from_bytes(digest[:16], "little"))

    def uniform(self, shape=(), lo=0.0, hi=1.0):
        n = int(np.prod(shape, dtype=int))
        u = (self._bits.random_raw(n) >> np.uint64(11)).astype(float) * 2.0 ** -53
        return (lo + (hi - lo) * u).reshape(shape)

    def normal(self, shape=()):
        n = int(np.prod(shape, dtype=int))
        u = self.uniform((2, n))
        z = np.sqrt(-2 * np.log(1 - u[0])) * np.cos(2 * np.pi * u[1])
        return z.reshape(shape)


def normals(seeds, channel, shape):
    """Stack one stream per seed: result is shape[0] x len(seeds) x shape[1:]."""
    return np.stack([Stream(s, channel).normal(shape) for s in seeds], 1)


def uniforms(seeds, channel, shape, lo=0.0, hi=1.0):
    """Stack one stream per seed: result is len(seeds) x shape."""
    return np.stack([Stream(s, channel).uniform(shape, lo, hi) for s in seeds], 0)


def gauss_markov(white, dt, tau, sigma):
    """First-order Gauss-Markov process along axis 0, driven by unit white noise."""
    a = np.exp(-dt / tau)
    b = sigma * np.sqrt(1 - a * a)
    out = np.empty_like(white)
    x = sigma * white[0]
    out[0] = x
    for k in range(1, len(white)):
        x = a * x + b * white[k]
        out[k] = x
    return out
