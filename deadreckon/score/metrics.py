from __future__ import annotations

import numpy as np

CHI2_95_3DOF = 7.8147


def cep(miss, percent):
    """Radius containing `percent` of the horizontal misses."""
    return float(np.percentile(miss, percent))


def nees(err, P):
    """Normalised estimation error squared over 3D position. Averages 3 for an honest filter."""
    x = np.linalg.solve(P, err[..., None])[..., 0]
    return np.einsum("...i,...i->...", err, x)
