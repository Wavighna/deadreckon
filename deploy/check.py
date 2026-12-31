"""An operational test of the hosted service, with real processes and real containers.

    python deploy/check.py        needs Docker and: docker build -f Dockerfile.rounds -t deadreckon-rounds .

Starts the web server and a worker on a temporary folder, submits through the API, kills the worker in the middle
of a flight, starts another, and checks that the job finishes with the same results as the local command.
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

SOURCE = "from deadreckon.nav import LooseEKF, MonitoredEKF\nclass Old(LooseEKF): pass\nclass New(MonitoredEKF): pass\n"
CASES = ["open_sky", "altitude:speed=0.5"]


def main(data, keep=False):
    me = [sys.executable, "-m", "deadreckon.service", "--data", str(data)]
    ask = lambda *a: subprocess.run([*me, *a], check=True, capture_output=True, text=True).stdout.strip()
    say = lambda s: print("ok   " + s, flush=True)
    ask("add-team", "Check")
    token = ask("add-token", "Check", "operator")
    web = subprocess.Popen([*me, "web", "--port", "0"], stdout=subprocess.PIPE, text=True)
    worker = None
    try:
        base = web.stdout.readline().split()[-1]

        def api(path, x=None, token=token):
            r = urllib.request.Request(base + path, json.dumps(x).encode() if x is not None else None, {"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(r, timeout=30) as f:
                return json.load(f)

        def until(job, test, seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                j = api("/api/jobs/" + job)
                if test(j):
                    return j
                time.sleep(0.3)
            raise SystemExit(f"FAILED: timed out; the job is {j}")

        assert api("/healthz") == {"ok": True}
        try:
            api("/api/jobs", token="dr_wrong")
            raise SystemExit("FAILED: a wrong token was accepted")
        except urllib.error.HTTPError as e:
            assert e.code == 401
        say("serves, and refuses a wrong token")

        submit = lambda **k: api("/api/jobs", {"class": "Old", "source": SOURCE, "runs": 2, "cases": CASES, "seed": 200001, **k})["id"]
        old = submit()
        worker = subprocess.Popen([*me, "worker"])
        until(old, lambda j: j["state"] == "running" and j["done"] >= 1, 180)
        worker.send_signal(signal.SIGKILL)
        worker.wait()
        assert api("/api/jobs/" + old)["state"] == "running"
        worker = subprocess.Popen([*me, "worker"])
        j = until(old, lambda j: j["state"] in ("done", "failed"), 300)
        assert j["state"] == "done" and j["summary"]["crashed"] == 0, j
        say("a killed worker's job was picked up again and finished")
        second = subprocess.run([*me, "worker", "--once"], capture_output=True, text=True)
        assert second.returncode == 1 and "another worker" in second.stderr
        say("a second worker on the same folder is refused")

        new = submit(**{"class": "New", "baseline": old})
        j = until(new, lambda j: j["state"] in ("done", "failed"), 300)
        assert j["state"] == "done" and j["summary"]["introduced"] >= 1, j
        say(f"the comparison found {j['summary']['introduced']} new failures")

        from deadreckon.bench import gate
        for job, name in ((old, "loose_ekf"), (new, "monitored_ekf")):
            local = data / f"local-{name}"
            subprocess.run([sys.executable, "-m", "deadreckon", "gate", "record", "--estimator", name, "--runs", "2", "--seed", "200001",
                            *(x for c in CASES for x in ("--suite", c)), "--out", str(local)], check=True, stdout=subprocess.DEVNULL)
            a, b = gate.load(data / "jobs" / job)[0]["flights"], gate.load(local)[0]["flights"]
            for x, y in zip(a, b):
                assert x["replay_sha256"] == y["replay_sha256"] and x["unsafe"] == y["unsafe"] and abs(x["worst_m"] - y["worst_m"]) <= 0.05, (x, y)
        say("hosted and local runs were given identical measurements and gave the same verdicts (worst error within 5 cm)")

        ask("backup", str(data / "copy.db"))
        health = subprocess.run([*me, "health"], capture_output=True, text=True)
        assert health.returncode == 0 and json.loads(health.stdout)["waiting"] == 0
        say("backup and health")
        if keep:
            print(base, token)
            web.wait()
        ask("remove-team", "Check", "--yes")
        assert not list((data / "jobs").iterdir())
        say("removing the team removed every stored file")
    finally:
        for p in (worker, web):
            if p and p.poll() is None:
                p.terminate()
                p.wait(20)


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent.parent)
    with tempfile.TemporaryDirectory(prefix="deadreckon-check-") as d:
        main(Path(d), "--keep" in sys.argv)
    print("The hosted service works on this machine.")
