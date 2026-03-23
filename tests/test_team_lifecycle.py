"""One team's whole journey on the hosted service, as a client sees it, with a real filter flying.

The other service tests stand in for the sandbox with a filter that never moves, and call the worker
straight through. This one does what docs/hosting.md tells a team to do:

    submit -> poll until it is done -> open the report -> download the evidence -> compare it locally

A reference filter really flies, through the same sealed subprocess runner as `deadreckon gate record`
(deadreckon.bench.seal), so the verdicts and the report hold real navigation. What it does not use is
Docker, so nothing here says anything about isolation: tests/test_service.py and deploy/check.py cover
that, and both need Docker. Only trusted code from this repository is ever run.
"""
import os
import sys
import http.client
import json
import sqlite3
import threading
import time

import pytest

from deadreckon.bench import gate
from deadreckon.bench.seal import drive
from deadreckon.service import store as st, web, worker

pytestmark = pytest.mark.skipif(os.getenv("DEADRECKON_TEAM_HTTP") != "1",
                                reason="opt in to real HTTP and trusted estimator subprocesses")


@pytest.fixture(autouse=True)
def _preserve_arguments(monkeypatch):
    # A sealed runner restricts the argv copied to its child.
    monkeypatch.setattr(sys, "argv", sys.argv[:])


# Two scenarios and two seeds: four flights, enough to watch progress without a long test.
CASES = ("open_sky", "altitude:speed=0.5")
SEED, RUNS = 200001, 2
FLIGHTS = len(CASES) * RUNS
# A team's own file, which subclasses a filter this repository ships. The local run below asks for that
# filter by name instead, so the two reach the same arithmetic by different routes.
SOURCE = b"from deadreckon.nav import LooseEKF\n\n\nclass TeamFilter(LooseEKF):\n    pass\n"
LOCAL = "loose_ekf"


def trusted_fly(tmp_path, started=None, hold=None):
    """A stand-in for the sandbox that runs the submitted file for real, in its own process, without Docker.

    `started` is set as the first flight begins and `hold` is waited for, so a test can be sure it has
    seen the job running. Neither changes what is flown.
    """
    path = tmp_path / "submitted.py"
    path.write_bytes(SOURCE)
    first = [True]

    def fly(source, cls, log):
        assert source == SOURCE, "the worker must fly the file the team submitted"
        if first[0]:
            first[0] = False
            if started is not None:
                started.set()
            if hold is not None:
                assert hold.wait(60), "the test never released the first flight"
        return drive(f"{path}:{cls}", log)

    return fly


class Team:
    """One team talking to the service over real HTTP on localhost, with its own token."""

    def __init__(self, port, token):
        self.port, self.token = port, token

    def ask(self, method, path, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        c.request(method, path, body, {"Authorization": f"Bearer {self.token}"})
        r = c.getresponse()
        code, headers, data = r.status, dict(r.headers), r.read()
        c.close()
        return code, headers, data

    def api(self, method, path, x=None):
        code, _, data = self.ask(method, path, json.dumps(x) if x is not None else None)
        return code, json.loads(data)

    def submit(self, **extra):
        code, x = self.api("POST", "/api/jobs", {"class": "TeamFilter", "source": SOURCE.decode(), "cases": list(CASES),
                                                 "seed": SEED, "runs": RUNS, **extra})
        assert code == 201, x
        return x["id"]

    def poll(self, job, seconds=600, every=0.2):
        """Every answer the service gave while the job was not finished, then the finished one."""
        seen, end = [], time.monotonic() + seconds
        while time.monotonic() < end:
            code, j = self.api("GET", f"/api/jobs/{job}")
            assert code == 200, j
            seen.append(j)
            if j["state"] in ("done", "failed", "cancelled"):
                return seen
            time.sleep(every)
        raise AssertionError(f"the job never finished; last answer {seen[-1]}")


@pytest.fixture
def service(tmp_path):
    """A store and a web server of its own, on a port the operating system picks, on localhost."""
    store = st.Store(tmp_path / "data")
    s = web.server(store, "127.0.0.1", port=0)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        yield store, s.server_port
    finally:
        s.shutdown()
        s.server_close()


def member(store, name):
    team = store.add_team(name)
    return team, store.add_token(team, f"{name}-member", "member")


def in_background(store, fly):
    """One worker, in a thread, taking jobs until the queue is empty."""
    t = threading.Thread(target=worker.work, args=(store, fly), kwargs={"once": True, "say": lambda *a, **k: None})
    t.start()
    return t


def test_a_team_submits_polls_reads_the_report_and_keeps_the_evidence(service, tmp_path):
    store, port = service
    team, token = member(store, "alpha")
    me = Team(port, token)

    job = me.submit(label="v1")
    queued = me.api("GET", f"/api/jobs/{job}")[1]
    assert queued["state"] == "queued" and queued["total"] == FLIGHTS and queued["done"] == 0
    assert queued["summary"] is None and queued["error"] is None
    assert queued["request"]["cases"] == list(CASES) and queued["label"] == "v1" and queued["author"] == "alpha-member"

    # Watch it the way a client does, with the worker flying at the same time.
    started, release = threading.Event(), threading.Event()
    hand = in_background(store, trusted_fly(tmp_path, started, release))
    try:
        assert started.wait(120), "the worker never started the job"
        running = me.api("GET", f"/api/jobs/{job}")[1]
        assert running["state"] == "running" and running["started"] and running["done"] == 0
        page = me.ask("GET", f"/jobs/{job}")[1:]
        assert b"Flying" in page[1], "the page should say the job is flying"
    finally:
        release.set()
    seen = me.poll(job)
    hand.join(300)
    assert not hand.is_alive()

    # Every answer was about this job, progress never went backwards, and it ended done.
    assert {j["id"] for j in seen} == {job}
    progress = [j["done"] for j in seen]
    assert progress == sorted(progress) and max(progress) <= FLIGHTS
    assert [j["state"] for j in seen][-1] == "done" and "running" in {j["state"] for j in seen}
    final = seen[-1]
    assert final["done"] == final["total"] == FLIGHTS and final["error"] is None
    assert final["finished"] >= final["started"] >= final["created"]
    s = final["summary"]
    assert s["flights"] == FLIGHTS and s["crashed"] == 0 and 0 <= s["unsafe"] <= FLIGHTS
    assert s["introduced"] is None and s["fixed"] is None, "a first test has nothing to compare with"

    # The report and the evidence, fetched over HTTP as the team would.
    code, headers, report = me.ask("GET", f"/jobs/{job}/report.html")
    assert code == 200 and headers["Content-Security-Policy"].startswith("sandbox")
    assert report.startswith(b"<!doctype html>") and b"<script" in report
    assert b"http-equiv" in report, "the report must not fetch anything from the network"
    assert f"{s['unsafe']} of {FLIGHTS} flights became unsafe".encode() in report

    code, headers, raw = me.ask("GET", f"/jobs/{job}/recording.json")
    assert code == 200 and headers["Content-Type"] == "application/octet-stream"
    assert f'filename="{job}-recording.json"' in headers["Content-Disposition"]
    hosted = json.loads(raw)
    assert me.ask("GET", f"/jobs/{job}/estimator.py")[2] == SOURCE, "the team must get its own file back"
    assert json.loads(me.ask("GET", f"/jobs/{job}/replays.json")[2]) is not None
    assert me.ask("GET", f"/jobs/{job}/comparison.json")[0] == 404, "there was no baseline to compare with"

    # The same filter, asked for by name and flown by the local command's own path, must agree exactly.
    mine, _ = gate.recording(LOCAL, LOCAL, None, CASES, tuple(str(SEED + i) for i in range(RUNS)),
                             hosted["limit_m"], gate._sealed(LOCAL, 1))
    assert hosted["kind"] == mine["kind"] == "navigation-only"
    assert [f["case"] for f in hosted["flights"]] == [f["case"] for f in mine["flights"]]
    for a, b in zip(hosted["flights"], mine["flights"]):
        where = f"{a['case']}#{a['seed']}"
        assert a["replay_sha256"] == b["replay_sha256"], f"{where}: the service flew different measurements"
        assert a["status"] == b["status"] == "flown", where
        assert a["unsafe"] == b["unsafe"] and a["misled"] == b["misled"], where
        assert a["unsafe_at_s"] == b["unsafe_at_s"], where
        assert a["unsafe_vertical"] == b["unsafe_vertical"], where
        assert a["unsafe_either"] == b["unsafe_either"], where
        assert a["worst_m"] == pytest.approx(b["worst_m"], abs=0.05), where
    # The report's own numbers come from that recording, not from somewhere else.
    assert sum(f["unsafe_either"] for f in hosted["flights"]) == s["unsafe"]
    assert gate.compare(hosted, mine)["overall"]["introduced"] == []


def test_a_second_version_is_compared_with_the_first(service, tmp_path):
    store, port = service
    team, token = member(store, "alpha")
    me = Team(port, token)
    fly = trusted_fly(tmp_path)

    first = me.submit(label="v1")
    in_background(store, fly).join(600)
    assert me.api("GET", f"/api/jobs/{first}")[1]["state"] == "done"

    second = me.submit(label="v2", baseline=first)
    in_background(store, fly).join(600)
    j = me.poll(second)[-1]
    assert j["state"] == "done" and j["request"]["baseline"] == first
    assert j["summary"]["introduced"] == 0 and j["summary"]["fixed"] == 0, "the same filter twice changes nothing"

    c = json.loads(me.ask("GET", f"/jobs/{second}/comparison.json")[2])
    assert c["overall"]["flights"] == FLIGHTS and c["overall"]["introduced"] == [] and c["overall"]["fixed"] == []
    assert json.loads(me.ask("GET", f"/jobs/{second}/new-failures.json")[2]) == {}
    assert b"Release comparison" in me.ask("GET", f"/jobs/{second}/report.html")[2]
    # A baseline it cannot be compared with is refused before anything is queued.
    assert me.api("POST", "/api/jobs", {"class": "TeamFilter", "source": SOURCE.decode(), "cases": list(CASES),
                                        "seed": SEED, "runs": RUNS + 1, "baseline": first})[0] == 422


def test_results_are_deleted_when_their_retention_passes(service, tmp_path):
    """The worker sweeps every hour. A team's own retention decides what goes, and only that team's."""
    store, port = service
    short, short_token = member(store, "alpha")
    store.set_retention(short, 1, "operator")
    long, long_token = member(store, "beta")
    them = Team(port, long_token)
    me = Team(port, short_token)
    fly = trusted_fly(tmp_path)

    mine, theirs = me.submit(), them.submit()
    in_background(store, fly).join(900)
    assert me.poll(mine)[-1]["state"] == "done" and them.poll(theirs)[-1]["state"] == "done"
    folder = store.folder(mine)
    assert (folder / "report.html").is_file()

    # Two days older than it is, so one team's retention has passed and the other's has not.
    with sqlite3.connect(store.root / "service.db") as db:
        db.execute("update jobs set finished = finished - ? where id = ?", (2 * 86400, mine))
    me.submit(label="to sweep")  # the worker purges before it takes a job
    in_background(store, fly).join(900)

    assert me.api("GET", f"/api/jobs/{mine}")[0] == 404, "the expired job should be gone"
    assert me.ask("GET", f"/jobs/{mine}/report.html")[0] == 404
    assert not folder.exists(), "its files should be gone too"
    assert mine not in {j["id"] for j in me.api("GET", "/api/jobs")[1]["jobs"]}
    assert them.api("GET", f"/api/jobs/{theirs}")[0] == 200, "the other team keeps its own results"
    assert (store.folder(theirs) / "report.html").is_file()
    # Deleting is the team's own right as well, and it takes the files with it.
    assert them.api("POST", f"/api/jobs/{theirs}/delete", {})[0] == 200
    assert not (store.root / "jobs" / theirs).exists() and them.api("GET", f"/api/jobs/{theirs}")[0] == 404
    assert [h["action"] for h in store.history(long)][:1] == ["job deleted"]


def test_what_a_team_may_not_do_to_a_running_job(service, tmp_path):
    store, port = service
    team, token = member(store, "alpha")
    me = Team(port, token)
    started, release = threading.Event(), threading.Event()
    job = me.submit()
    hand = in_background(store, trusted_fly(tmp_path, started, release))
    try:
        assert started.wait(120)
        assert me.api("POST", f"/api/jobs/{job}/delete", {})[0] == 422, "a running job cannot be deleted"
        assert me.api("GET", f"/api/jobs/{job}")[1]["state"] == "running"
        assert me.ask("GET", f"/jobs/{job}/recording.json")[0] == 404, "there is no result yet"
        assert me.api("POST", f"/api/jobs/{job}/cancel", {})[0] == 200
    finally:
        release.set()
    hand.join(300)
    j = me.api("GET", f"/api/jobs/{job}")[1]
    assert j["state"] == "cancelled" and j["summary"] is None
    assert not (store.folder(job) / "recording.json").exists(), "a cancelled job leaves no result"
    assert me.api("POST", f"/api/jobs/{job}/delete", {})[0] == 200 and me.api("GET", f"/api/jobs/{job}")[0] == 404
