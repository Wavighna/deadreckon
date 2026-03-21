import ast
import sys
from pathlib import Path

import pytest

import deadreckon
from deadreckon.bench.seal import EstimatorFailed, drive
from deadreckon.env import Env, TruthSealed, simulate
from deadreckon.nav import REFERENCE
from deadreckon.types import Estimator

PKG = Path(deadreckon.__file__).parent
SPIES = Path(__file__).parent / "spies.py"


def imported(folder):
    """Top-level deadreckon subpackages imported anywhere under a folder."""
    found = set()
    for f in (PKG / folder).rglob("*.py"):
        depth = len(f.relative_to(PKG).parts)  # 2 for folder/file.py
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if node.level == depth:
                    found |= {mod.split(".")[0]} if mod else {a.name for a in node.names}
                elif mod.startswith("deadreckon."):
                    found.add(mod.split(".")[1])
            elif isinstance(node, ast.Import):
                found |= {a.name.split(".")[1] for a in node.names if a.name.startswith("deadreckon.")}
    return found


def test_simulator_and_estimators_do_not_import_each_other():
    for folder in ("truth", "sensors", "threats"):
        assert "nav" not in imported(folder)
    assert imported("nav") <= {"geo", "types"}
    assert "nav" in imported("bench")  # the check itself can see imports


def test_env_seals_truth_until_the_end():
    env = Env("slow_drift", 7)
    with pytest.raises(TruthSealed):
        env.truth_log
    it = iter(env)
    next(it)
    with pytest.raises(TruthSealed):
        env.truth_log
    for _ in it:
        pass
    assert env.truth_log["p"].shape == (22501, 3)


def test_references_satisfy_the_protocol():
    assert all(isinstance(c(), Estimator) for c in REFERENCE.values())


@pytest.fixture(scope="module")
def log():
    return simulate("slow_drift", ("secret-seed",))[0][0]


def test_estimator_process_holds_no_secrets(log, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["deadreckon", "--threat", "slow_drift", "--seed", "secret-seed"])
    assert len(drive(f"{SPIES}:Snoop", log).t) == 2250


@pytest.mark.parametrize("spy, message", [("NoCovariance", "not positive definite"),
                                          ("Diverges", "non-finite"), ("Raises", "boom")])
def test_bad_estimators_void_the_run(log, spy, message):
    with pytest.raises(EstimatorFailed, match=message):
        drive(f"{SPIES}:{spy}", log)
