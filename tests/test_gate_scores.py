"""Practice scores in gate recordings: the same numbers as `bench`, or a reason why there are none."""
import copy
import json
import sys

import numpy as np
import pytest

from deadreckon.bench import gate
from deadreckon.bench.cli import bench, main
from deadreckon.bench.seal import EstimatorFailed, Trail, drive
from deadreckon.score import get_backend
from deadreckon.service import store as st, web, worker

# slow_drift, because its report also depends on the flags.
CASE, SEEDS, NAME = "slow_drift", ("200000", "200001"), "monitored_ekf"


@pytest.fixture(scope="module")
def standalone():
    """What `deadreckon bench` reports for the same flights, as it reads back from JSON."""
    return json.loads(json.dumps(bench(CASE, SEEDS, [NAME], get_backend("local"), 1)[0][0]))


def pretend(crash=(), flag=0, seen=None):
    """An estimator that never moves. Appends to `seen` as each flight ends."""
    def fly_all(logs):
        for i in range(len(logs)):
            if seen is not None:
                seen.append(i)
            n = 2250
            yield EstimatorFailed("<b>boom") if i in crash else Trail(
                (np.arange(n) + 1) * 0.2, np.zeros((n, 3)), np.tile([1.0, 0, 0, 0], (n, 1)), np.tile(np.eye(3) * 1e8, (n, 1, 1)), np.full(n, flag))
    return fly_all


def record(cases=(CASE,), label="x", **kw):
    return gate.recording(label, label, None, cases, SEEDS, 50.0, pretend(**kw))


def test_command_line_recording_has_the_bench_score(tmp_path, standalone):
    assert main(["gate", "record", "--estimator", NAME, "--suite", CASE, "--seed", SEEDS[0], "--runs", "2",
                 "--workers", "1", "--out", str(tmp_path)]) == 0
    rec = gate.load(tmp_path)[0]
    assert rec["practice_scores"] == {CASE: {"status": "scored", "report": standalone}}
    assert standalone["replay_sha256"] == [r["replay_sha256"] for r in rec["flights"]]
    assert standalone["diagnostics"]["spoof_detection"]["flags_unknown"] == 0
    page = (tmp_path / "report.html").read_text(encoding="utf-8")
    assert "Practice scores" in page and f"<td>{standalone['score']:.1f}</td>" in page and "not ranked" in page


def test_service_recording_has_the_bench_score(tmp_path, monkeypatch, standalone):
    monkeypatch.setattr(sys, "argv", sys.argv)  # drive() replaces it
    store = st.Store(tmp_path / "data")
    team = store.add_team("a")
    source = b"class Mine:\n    pass\n"
    request = web.check_request({"class": "Mine", "cases": [CASE], "runs": 2, "seed": int(SEEDS[0]), "source": source.decode()})
    job = store.submit(team, "me", request, source)
    # Only the container is replaced: the real filter flies in its own process.
    worker.work(store, lambda source, cls, log: drive(NAME, log), once=True, say=lambda *a, **k: None)
    assert store.job(team, job)["state"] == "done"
    rec = gate.load(store.folder(job))[0]
    assert rec["practice_scores"][CASE] == {"status": "scored", "report": {**standalone, "estimator": "Mine"}}
    page = (store.folder(job) / "report.html").read_text(encoding="utf-8")
    assert "Practice scores" in page and f"<td>{standalone['score']:.1f}</td>" in page


def test_a_crash_leaves_no_score_and_the_same_verdict():
    good, (bad, replays) = record()[0], record(crash={1})
    assert good["practice_scores"][CASE]["status"] == "scored"
    assert bad["practice_scores"] == {CASE: {"status": "unavailable", "reason": "1 of 2 flights crashed"}}
    assert [r["status"] for r in bad["flights"]] == ["flown", "crashed"] and bad["flights"][0] == good["flights"][0]
    c = gate.compare(good, bad)
    assert c["overall"]["candidate"]["crashed"] == 1
    for page in (gate.render(c, good, bad, {}, replays), gate.render_one(bad, replays)):
        assert "1 of 2 flights crashed" in page and "<b>boom" not in page


def test_scoring_waits_for_every_flight_of_each_scenario(monkeypatch):
    seen, when = [], []
    real = gate.make_request
    monkeypatch.setattr(gate, "make_request", lambda *a: when.append((a[0], len(seen))) or real(*a))
    rec = record(cases=("open_sky", CASE), seen=seen)[0]
    assert when == [("open_sky", 2), (CASE, 4)] and list(rec["practice_scores"]) == ["open_sky", CASE]


@pytest.mark.parametrize("case,flag,reason", [
    (CASE, -1, "non-negative integers"),
    ("flight:length=0.4", 0, "not JSON compliant"),  # the attack phase rounds to no samples at all
])
@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_what_cannot_be_scored_says_why_and_is_still_recorded(tmp_path, case, flag, reason):
    rec, replays = record(cases=(case,), flag=flag)
    got = rec["practice_scores"][case]
    assert got["status"] == "unavailable" and reason in got["reason"] and "report" not in got
    gate.save(tmp_path, rec, replays)
    assert gate.load(tmp_path)[0] == rec and len(rec["flights"]) == 2


def test_recordings_from_earlier_releases_still_work(tmp_path):
    new, replays = record()
    old = copy.deepcopy(new)
    del old["practice_scores"]
    gate.save(tmp_path, old, replays)
    old, replays = gate.load(tmp_path)
    assert "Practice scores" not in gate.render_one(old, replays)
    assert "Practice scores" not in gate.render(gate.compare(old, old), old, old, replays, replays)
    c = gate.compare(old, new)
    assert c == gate.compare(new, new)
    assert "not recorded" in gate.render(c, old, new, replays, replays)
