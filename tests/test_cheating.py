"""Practice scores can be faked, and docs/threat-model.md says so. This is the proof, and what stops it in a round."""
import numpy as np

from deadreckon.bench.seal import run_all
from deadreckon.env import simulate
from deadreckon.types import Align, NavSolution

FILE = __file__


class Cheat:
    """Knows the public seeds, so it recognises the flight from its first message and then recites the truth."""
    seeds = tuple(str(s) for s in range(4))

    def reset(self, home, t0):
        self.t = None

    def update(self, m):
        if isinstance(m, Align):
            logs, truth = simulate("slow_drift", self.seeds)
            same = [i for i, log in enumerate(logs) if np.allclose(next(iter(log)).p, m.p, atol=1e-6)]
            self.p = truth.p[:, same[0]] if same else None
        k = 0 if isinstance(m, Align) else round(m.t * 50)
        p = np.zeros(3) if self.p is None else self.p[k]
        return NavSolution(p, np.zeros(3), np.array([1.0, 0, 0, 0]), np.eye(3) * 0.01)


def worst(seed):
    logs, truth = simulate("slow_drift", (seed,))
    trail = next(iter(run_all([(f"{FILE}:Cheat", logs[0])], 1)))
    return np.linalg.norm(trail.p - truth.p[10::10, 0], axis=1).max()


def test_a_public_seed_can_be_recognised_and_a_secret_one_cannot():
    assert worst("3") < 1e-6
    assert worst("a seed nobody published") > 100
