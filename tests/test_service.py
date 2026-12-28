"""The hosted service: its rules, its web page over real HTTP, and (DEADRECKON_DOCKER=1) its real sandbox."""
import http.client
import json
import os
import re
import sqlite3
import threading
import time
from urllib.parse import urlencode

import numpy as np
import pytest

from deadreckon.bench import gate
from deadreckon.bench.seal import EstimatorFailed, Trail
from deadreckon.rounds.sandbox import SandboxError
from deadreckon.service import store as st, web, worker

GOOD = b"class Mine:\n    pass\n"
JOB = {"class": "Mine", "cases": ["open_sky", "jump:size=300"], "runs": 2, "source": GOOD.decode()}


def fake(offset=0.0):
    """Stands in for the sandbox: an estimator that stays put, `offset` metres off."""
    def fly(source, cls, log):
        if b"crash" in source:
            raise EstimatorFailed("estimator raised: <script>alert(1)</script>")
        n = 2250
        return Trail((np.arange(n) + 1) * 0.2, np.full((n, 3), offset), np.tile([1.0, 0, 0, 0], (n, 1)), np.tile(np.eye(3) * 1e8, (n, 1, 1)), np.zeros(n, int))
    return fly


@pytest.fixture
def store(tmp_path):
    return st.Store(tmp_path / "data")


@pytest.fixture
def site(store):
    s = web.server(store, port=0)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield Client(s.server_port, store)
    s.shutdown()
    s.server_close()


class Client:
    def __init__(self, port, store):
        self.port, self.store, self.cookie = port, store, None

    def ask(self, method, path, body=None, headers=()):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = dict(headers)
        if self.cookie:
            h["Cookie"] = self.cookie
        c.request(method, path, body, h)
        r = c.getresponse()
        text = r.read()
        c.close()
        return r.status, r.headers, text

    def api(self, token, method, path, x=None):
        code, _, body = self.ask(method, path, json.dumps(x) if x is not None else None, {"Authorization": f"Bearer {token}"})
        return code, json.loads(body)

    def login(self, token):
        code, h, _ = self.ask("POST", "/login", urlencode({"token": token}), {"Content-Type": "application/x-www-form-urlencoded"})
        self.cookie = h["Set-Cookie"].split(";")[0] if code == 303 else None
        return code, h

    def csrf(self, page="/new"):
        return re.search(rb"name=[\"']csrf[\"'] value=[\"'](\w+)", self.ask("GET", page)[2])[1].decode()

    def form(self, path, **fields):
        return self.ask("POST", path, urlencode(fields), {"Content-Type": "application/x-www-form-urlencoded"})


def team(store, name="alpha", role="admin"):
    t = store.add_team(name)
    return t, store.add_token(t, f"{name}-person", role)


def test_a_job_from_submission_to_comparison(site, store):
    _, token = team(store)
    code, x = site.api(token, "POST", "/api/jobs", JOB)
    assert code == 201 and site.api(token, "GET", f"/api/jobs/{x['id']}")[1]["state"] == "queued"
    worker.work(store, fake(), once=True, say=lambda *a, **k: None)
    first = site.api(token, "GET", f"/api/jobs/{x['id']}")[1]
    assert first["state"] == "done" and first["done"] == 4 and first["summary"]["unsafe"] == 4 and first["summary"]["introduced"] is None

    code, y = site.api(token, "POST", "/api/jobs", {**JOB, "baseline": x["id"], "source": "# crash\nclass Mine: pass"})
    worker.work(store, fake(), once=True, say=lambda *a, **k: None)
    second = site.api(token, "GET", f"/api/jobs/{y['id']}")[1]
    assert second["summary"]["crashed"] == 4 and second["summary"]["introduced"] == 0

    # What it stored is an ordinary recording, which the local command can read and compare.
    a, b = (gate.load(store.folder(i))[0] for i in (x["id"], y["id"]))
    assert gate.compare(a, b)["overall"]["still_unsafe"] == 4
    code, h, page = site.ask("GET", f"/api/jobs/{y['id']}/report.html", headers={"Authorization": f"Bearer {token}"})
    assert code == 200 and h["Content-Security-Policy"].startswith("sandbox") and b"<script>alert" not in page
    assert site.api(token, "POST", "/api/jobs", {**JOB, "baseline": x["id"], "runs": 3})[0] == 422


def test_one_team_cannot_reach_another(site, store):
    (_, a), (_, b) = team(store, "alpha"), team(store, "beta")
    job = site.api(a, "POST", "/api/jobs", JOB)[1]["id"]
    worker.work(store, fake(), once=True, say=lambda *a, **k: None)
    assert site.api(b, "GET", "/api/jobs")[1]["jobs"] == []
    for method, path in (("GET", ""), ("GET", "/estimator.py"), ("GET", "/report.html"), ("POST", "/cancel"), ("POST", "/delete")):
        assert site.api(b, method, f"/api/jobs/{job}{path}", {} if method == "POST" else None)[0] in (404, 422)
    assert site.api(b, "POST", "/api/jobs", {**JOB, "baseline": job})[0] == 422
    assert site.api(a, "GET", f"/api/jobs/{job}")[0] == 200


def test_roles_and_tokens(site, store):
    t, admin = team(store)
    viewer, member = (store.add_token(t, r, r) for r in ("viewer", "member"))
    assert site.api(viewer, "GET", "/api/jobs")[0] == 200 and site.api(viewer, "POST", "/api/jobs", JOB)[0] == 403
    assert site.api(member, "POST", "/api/jobs", JOB)[0] == 201
    for token, code in ((viewer, 403), (member, 403), (admin, 200)):
        site.login(token)
        assert site.ask("GET", "/team")[0] == code
    # Revoking ends an open browser session too.
    site.login(member)
    assert site.ask("GET", "/new")[0] == 200
    store.revoke(t, next(x["id"] for x in store.tokens(t) if x["name"] == "member"), "test")
    assert b"Access token" in site.ask("GET", "/new")[2] and site.api(member, "GET", "/api/jobs")[0] == 401
    with sqlite3.connect(store.root / "service.db") as db:
        db.execute("update tokens set expires=1")
        assert admin not in str(db.execute("select * from tokens").fetchall())
    assert store.who(admin) is None


def test_browser_forms(site, store):
    _, token = team(store)
    code, h = site.login(token)
    assert code == 303 and all(x in h["Set-Cookie"] for x in ("HttpOnly", "SameSite=Strict"))
    csrf = site.csrf()
    assert site.form("/new", csrf="0" * 64, source=GOOD.decode(), **{"class": "Mine"})[0] == 403
    assert site.form("/logout")[0] == 403
    assert site.ask("POST", "/api/jobs", json.dumps(JOB))[0] == 401  # a cookie is not enough for the API
    b = "xyz"
    body = b"".join(b"--xyz\r\nContent-Disposition: form-data; name=\"%s\"%s\r\n\r\n%s\r\n" % (k, x, v) for k, x, v in (
        (b"csrf", b"", csrf.encode()), (b"class", b"", b"Mine"), (b"label", b"", b"<img src=x>"), (b"runs", b"", b"1"),
        (b"cases", b"", b"open_sky\r\n"), (b"file", b'; filename="a.py"\r\nContent-Type: text/x-python', "# é\n".encode() + GOOD))) + b"--xyz--\r\n"
    code, h, _ = site.ask("POST", "/new", body, {"Content-Type": f"multipart/form-data; boundary={b}"})
    assert code == 303
    job = h["Location"].rsplit("/", 1)[1]
    assert (store.folder(job) / "estimator.py").read_bytes() == "# é\n".encode() + GOOD
    for page in ("/", h["Location"]):
        code, head, text = site.ask("GET", page)
        assert code == 200 and b"<img src=x>" not in text and b"&lt;img" in text and "script-src" not in head["Content-Security-Policy"]
    assert site.form(f"/jobs/{job}/cancel", csrf=csrf)[0] == 303 and store.jobs(1)[0]["state"] == "cancelled"
    assert site.form(f"/jobs/{job}/delete", csrf=csrf)[0] == 303 and not (store.root / "jobs" / job).exists()
    assert "dr_" in site.form("/team/token", csrf=csrf, name="x", role="viewer", days="5")[2].decode()
    assert site.form("/logout", csrf=csrf)[0] == 303 and b"Access token" in site.ask("GET", "/")[2]


@pytest.mark.parametrize("change", [
    {"class": "a.b"}, {"class": ""}, {"cases": ["nonsense"]}, {"cases": "open_sky"}, {"cases": ["open_sky"] * 21}, {"cases": [1]},
    {"runs": 0}, {"runs": 51}, {"runs": "x"}, {"runs": 1e999}, {"limit": float("nan")}, {"seed": -1}, {"source": "def ("}, {"source": ""},
    {"source": "a\0"}, {"source": "#" * (300 << 10)}, {"baseline": "../../etc"}, {"label": "a\x1b[31m"}, {"label": "x" * 81}])
def test_bad_requests_are_refused(site, store, change):
    _, token = team(store)
    code, x = site.api(token, "POST", "/api/jobs", {**JOB, **change})
    assert code == 422 and x["error"] and store.jobs(1) == [] and not list((store.root / "jobs").iterdir())


def test_the_server_refuses_abuse(site, store):
    _, token = team(store)
    auth = {"Authorization": f"Bearer {token}"}
    assert site.ask("POST", "/api/jobs", None, {**auth, "Content-Length": str(web.MAX_BODY + 1)})[0] == 422
    assert site.ask("POST", "/api/jobs", b"[" * 100000, auth)[0] == 422
    for path in ("/jobs/../service.db", "/api/jobs/0123456789abcdef/../../service.db", "/api/jobs/0123456789abcdef/service.db", "/x"):
        assert site.ask("GET", path, headers=auth)[0] == 404
    for _ in range(10):
        assert site.api("dr_wrong", "GET", "/api/jobs")[0] == 401
    assert site.api("dr_wrong", "GET", "/api/jobs")[0] == 403 and site.login(token)[0] == 403
    assert site.ask("GET", "/healthz")[0] == 200


def submit(store, t, label="a"):
    return store.submit(t, "me", web.check_request({**JOB, "label": label}), GOOD)


def test_queue_is_fair_and_bounded(store):
    a, b = store.add_team("a"), store.add_team("b")
    for i in range(5):
        submit(store, a, f"a{i}")
    with pytest.raises(st.Refused, match="already has 5"):
        submit(store, a)
    submit(store, b, "b0")
    assert [store.claim("w")["label"] for _ in range(3)] == ["a0", "b0", "a1"]


def test_two_workers_never_take_the_same_job(store):
    t = store.add_team("a")
    ids, got = {submit(store, t) for _ in range(5)}, []
    threads = [threading.Thread(target=lambda: [got.append(j["id"]) for j in iter(lambda: store.claim("w"), None)]) for _ in range(6)]
    [x.start() for x in threads], [x.join() for x in threads]
    assert sorted(got) == sorted(ids)


def test_lost_workers_and_cancelled_jobs(store, monkeypatch):
    t = store.add_team("a")
    job = submit(store, t)
    for attempt in range(st.ATTEMPTS):
        assert store.claim(f"w{attempt}")["attempts"] == attempt + 1
        with sqlite3.connect(store.root / "service.db") as db:
            db.execute("update jobs set lease=1")
    assert store.claim("last") is None and store.job(t, job)["state"] == "failed"
    assert not store.finish(job, "w0", {}) and not store.beat(job, "w0", 1)  # too late to change anything

    job, calls = submit(store, t), []

    def fly(source, cls, log):
        calls.append(1)
        store.cancel(t, job, "me")
        return fake()(source, cls, log)
    worker.work(store, fly, once=True, say=lambda *a, **k: None)
    assert len(calls) == 1 and store.job(t, job)["state"] == "cancelled" and not (store.folder(job) / "recording.json").exists()


def test_a_broken_sandbox_blames_nobody(store):
    t = store.add_team("a")
    job = submit(store, t)

    def fly(*_):
        raise SandboxError("docker is gone")
    with pytest.raises(SandboxError):
        worker.work(store, fly, once=True, say=lambda *a, **k: None)
    assert store.job(t, job)["state"] == "queued"
    worker.work(store, fake(), once=True, say=lambda *a, **k: None)
    assert store.job(t, job)["state"] == "done"


def test_retention_removal_and_backup(store, tmp_path):
    a, b = store.add_team("a", retention_days=1), store.add_team("b", retention_days=30)
    jobs = {t: submit(store, t) for t in (a, b)}
    worker.work(store, fake(), once=True, say=lambda *a, **k: None)
    (store.root / "jobs" / ("f" * 16)).mkdir()  # left by a crash
    assert store.purge() == 0 and store.purge(time.time() + 2 * 86400) == 1
    assert [d.name for d in (store.root / "jobs").iterdir()] == [jobs[b]]
    store.backup(tmp_path / "copy.db")
    with sqlite3.connect(tmp_path / "copy.db") as db:
        assert db.execute("select count(*) from jobs").fetchone()[0] == 1
    store.remove_team(b)
    assert not list((store.root / "jobs").iterdir()) and store.jobs(b) == [] and store.tokens(b) == []


@pytest.mark.skipif(os.environ.get("DEADRECKON_DOCKER") != "1", reason="needs Docker and the sandbox image")
def test_real_sandbox(store):
    """An honest filter and a hostile one, in real containers."""
    t = store.add_team("a")
    honest = b"from deadreckon.nav import LooseEKF\nclass Mine(LooseEKF):\n    pass\n"
    hostile = b"import urllib.request\nclass Mine:\n    def reset(self, h, t):\n        open('/etc/x', 'w')\n    def update(self, m): pass\n"
    jobs = [store.submit(t, "me", web.check_request({**JOB, "runs": 1}), s) for s in (honest, hostile)]
    worker.work(store, worker.sandboxed("deadreckon-rounds", {**worker.sandbox.LIMITS, "flight_seconds": 120}), once=True, say=lambda *a, **k: None)
    good, bad = (store.job(t, j) for j in jobs)
    assert good["state"] == bad["state"] == "done" and good["summary"]["crashed"] == 0 and bad["summary"]["crashed"] == 2
    rec = gate.load(store.folder(jobs[0]))[0]
    assert rec["flights"][0]["worst_m"] < 10 and "Read-only" in gate.load(store.folder(jobs[1]))[0]["flights"][0]["reason"]
