"""A failing flight must keep its own slot in the gate, even with parallel workers."""
from dataclasses import replace
from pathlib import Path

import pytest

from deadreckon.bench import gate
from deadreckon.bench.seal import EstimatorFailed
from deadreckon.env import simulate
from deadreckon.nav import LooseEKF


class OneBadSetup(LooseEKF):
    def reset(self, home, t0):
        if home.alt == 1234.5678:
            raise RuntimeError("deliberate reset failure")
        return super().reset(home, t0)


def test_an_estimator_crash_in_the_middle_keeps_the_next_seed(monkeypatch):
    seeds = ("200000", "200001", "200002")
    logs, truth = simulate("open_sky", seeds)
    logs = list(logs)
    logs[1] = replace(logs[1], home=replace(logs[1].home, alt=1234.5678))
    monkeypatch.setattr(gate, "simulate", lambda *a: (logs, truth))
    spec = str(Path(__file__).resolve()) + ":OneBadSetup"
    results = list(gate.fly("open_sky", seeds, gate._sealed(spec, 2), 50))
    assert [r["status"] for r, _ in results] == ["flown", "crashed", "flown"]
    assert [r["unsafe"] for r, _ in results] == [False, True, False]
    assert "deliberate reset failure" in results[1][0]["reason"]
    assert [r["replay_sha256"] for r, _ in results] == [log.sha256() for log in logs]


@pytest.mark.parametrize("n", [0, 2])
def test_fly_rejects_missing_and_extra_results(n):
    with pytest.raises(ValueError, match="one result"):
        list(gate.fly("open_sky", ("42",), lambda _: [EstimatorFailed("offline")] * n, 50))
