"""The independent audit of published practice reports."""
import argparse
import copy
import json
from pathlib import Path

import pytest

from deadreckon.bench import cli, verify
from deadreckon.score import get_backend

RESULTS = Path(__file__).parent.parent / "results"


def run(*argv):
    ap = argparse.ArgumentParser()
    verify.arguments(ap)
    return verify.main(ap.parse_args([str(x) for x in argv]))


@pytest.fixture(scope="module")
def fresh():
    return cli.bench("slow_drift", ("7",), ["dead_reckoning"], get_backend("local"), 1)[0]


@pytest.fixture
def no_flights(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("flew an unchecked report")
    monkeypatch.setattr(cli, "bench", refuse)


def save(tmp_path, reports, name="r.json"):
    path = tmp_path / name
    path.write_text(reports if isinstance(reports, str) else json.dumps(reports), encoding="utf-8")
    return path


def test_a_real_report_matches_with_or_without_diagnostics(fresh, tmp_path, capsys):
    old = copy.deepcopy(fresh)
    del old[0]["diagnostics"]
    assert run(save(tmp_path, fresh), save(tmp_path, old, "old.json"), "--workers", 1, "--max-flights", 1) == 0
    out = capsys.readouterr().out
    assert "2 of 2 report(s) match" in out
    assert out.count("Re-flying") == 1  # the same flights are not flown twice
    assert out.count("not checked: 'diagnostics'") == 1


def test_a_changed_report_exits_2_and_names_each_item(fresh, tmp_path, capsys):
    bad = copy.deepcopy(fresh)
    bad[0]["score"] += 1
    bad[0]["phases"]["drift"]["cep90"] *= 0.5
    bad[0]["replay_sha256"][0] = "0" * 64
    assert run(save(tmp_path, bad), "--workers", 1) == 2
    out = capsys.readouterr().out
    assert "DIFFERS" in out and "score: reported" in out and "drift.cep90: reported" in out
    assert "replay_sha256: 1 of 1 differ, seeds '7'" in out


@pytest.mark.parametrize("metric", verify.METRICS)
def test_tolerance_applies_to_each_metric(fresh, metric):
    rel, absolute = verify.TOLERANCE[metric]
    r = copy.deepcopy(fresh[0])
    value = r["phases"]["clean"][metric]
    limit = max(absolute, rel * value)
    r["phases"]["clean"][metric] = value + 0.5 * limit
    assert verify.compare(r, fresh[0]) == []
    r["phases"]["clean"][metric] = value + 2 * limit
    (line,) = verify.compare(r, fresh[0])
    assert line.startswith(f"clean.{metric}: ")


@pytest.mark.parametrize("key", ["sim_version", "weights_version"])
def test_another_version_differs_and_is_not_flown(fresh, tmp_path, capsys, no_flights, key):
    assert run(save(tmp_path, [{**fresh[0], key: "0.0.1\x1b[2J"}])) == 2
    out = capsys.readouterr().out
    assert f"{key}: reported '0.0.1\\x1b[2J', installed" in out and "\x1b" not in out


@pytest.mark.parametrize("change, message", [
    ({"estimator": "examples/my_estimator.py:ConstantVelocity"}, "never runs submitted code"),
    ({"estimator": "os:system"}, "never runs submitted code"),
    ({"estimator": ["loose_ekf"]}, "never runs submitted code"),
    ({"threat": "http://example.invalid"}, "unknown threat"),
    ({"seeds": []}, "seeds must be"),
    ({"seeds": [7]}, "seeds must be"),
    ({"seeds": ["x" * 129]}, "seeds must be"),
    ({"seeds": ["\ud800"]}, "seeds must be"),
    ({"seeds": ["7", "7"]}, "repeated"),
    ({"runs": 2}, "runs must equal"),
    ({"replay_sha256": ["zz"]}, "replay_sha256 must"),
    ({"score": True}, "score must be"),
    ({"phases": {}}, "phases must be"),
    ({"phases": {"clean": {}, "drift": {}, "release": {}}}, "phase clean needs"),
    ({"seeds": [str(i) for i in range(301)], "runs": 301, "replay_sha256": ["0" * 64] * 301}, "301 flights"),
])
def test_bad_reports_are_refused_before_any_flight(fresh, tmp_path, capsys, no_flights, change, message):
    assert run(save(tmp_path, [{**fresh[0], **change}])) == 1
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("text, message", [
    ("{", "not readable JSON"), ("[" * 200000, "not readable JSON"), ("{}", "expected the list"),
    ("[]", "expected the list"), ("[1]", "report 1: must be an object"), ("[{}]", "missing estimator"),
    ("[NaN]", "NaN"), ("[" + "9" * 5000 + "]", "integer is too long"), ('[{"a": 1, "a": 2}]', "repeats a key"),
])
def test_bad_json_is_refused(tmp_path, capsys, no_flights, text, message):
    assert run(save(tmp_path, text)) == 1
    assert message in capsys.readouterr().err


def test_size_is_bounded_and_a_missing_file_is_an_error(tmp_path, capsys, monkeypatch, no_flights):
    assert run(tmp_path / "absent.json") == 1
    monkeypatch.setattr(verify, "MAX_BYTES", 10)
    assert run(save(tmp_path, " " * 11)) == 1
    assert "larger than" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["slow_drift_0-99.json", "open_sky_0-99.json"])
def test_published_reports_can_be_audited(name):
    assert [r["runs"] for r in verify.load(RESULTS / name)] == [100] * 3
