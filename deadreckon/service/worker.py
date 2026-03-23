"""Takes jobs from the queue and flies them, each flight in its own locked-down container (rounds/sandbox.py).

The recording, verdicts, comparison and report come from bench/gate.py: the same code as the local command.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time
from contextlib import contextmanager

from ..bench import gate
from ..bench.seal import EstimatorFailed
from ..rounds import sandbox
from .store import Store


class Stop(Exception):
    """The job was cancelled, or handed to another worker."""


def sandboxed(image, limits):
    """fly(source, class name, log) -> Trail. Checks the host first, and never runs anything outside a container."""
    sandbox.check_host()
    image = sandbox.resolve_image(image)
    return lambda source, cls, log: sandbox.fly(image, source, cls, log, limits)


@contextmanager
def only_worker(store: Store):
    """Holds this data folder's worker lock, then clears up after a worker that was killed.

    The sandbox allows one flight at a time per host, so there is one worker. The lock vanishes with its process.
    """
    import fcntl
    with open(store.root / "worker.lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise sandbox.SandboxError("another worker is already using this data folder") from None
        left = sandbox.docker("ps", "--all", "--quiet", "--filter", f"label={sandbox.LABEL}").split()
        if left:
            sandbox.docker("rm", "--force", "--volumes", *left)
        store.orphans()
        yield


def run_job(store: Store, job, worker, fly):
    """One job, from start to stored result."""
    r, folder, done = job["request"], store.folder(job["id"]), 0
    source = (folder / "estimator.py").read_bytes()

    def fly_all(logs):
        nonlocal done
        for log in logs:
            if not store.beat(job["id"], worker, done):
                raise Stop
            try:
                trail = fly(source, r["class"], log)
            except EstimatorFailed as e:
                trail = e
            done += 1
            yield trail

    try:
        rec, replays = gate.recording(r["label"], r["class"], hashlib.sha256(source).hexdigest(), tuple(r["cases"]),
                                      tuple(str(r["seed"] + i) for i in range(r["runs"])), r["limit"], fly_all)
        # Without a baseline it is compared with itself, which lists how it does and changes nothing.
        old, old_replays = gate.load(store.folder(r["baseline"])) if r["baseline"] else (rec, replays)
        c = gate.compare(old, rec)
        gate.save(folder, rec, replays)
        if r["baseline"]:
            gate._write(folder / "comparison.json", c)
            gate._write(folder / "new-failures.json", {k: replays.get(k) for k in c["overall"]["introduced_any"]})
            (folder / "report.html").write_text(gate.render(c, old, rec, old_replays, replays), encoding="utf-8")
        else:
            (folder / "report.html").write_text(gate.render_one(rec, replays), encoding="utf-8")
        o = c["overall"]
        store.finish(job["id"], worker, {"flights": o["flights"], "unsafe": o["candidate"]["unsafe_either"]["count"], "crashed": o["candidate"]["crashed"],
                                         "introduced": len(o["introduced_any"]) if r["baseline"] else None,
                                         "fixed": len(o["fixed_either"]) if r["baseline"] else None})
    except Stop:
        pass
    except sandbox.SandboxError:
        store.release(job["id"], worker)
        raise
    except (ValueError, OSError) as e:  # for example, a baseline deleted while this job waited
        store.finish(job["id"], worker, error=f"{type(e).__name__}: {str(e)[:300]}")


def work(store: Store, fly, once=False, say=print, idle=2.0):
    """Runs jobs until stopped. A sandbox failure stops the worker: something is wrong with the host."""
    worker, swept = secrets.token_hex(4), 0.0
    while True:
        if time.time() - swept > 3600:
            swept = time.time()
            n = store.purge()
            if n:
                say(f"purged {n} jobs past their retention", flush=True)
        job = store.claim(worker)
        if job:
            began = time.time()
            run_job(store, job, worker, fly)
            say(json.dumps({"job": job["id"], "flights": job["total"], "seconds": round(time.time() - began, 1)}), flush=True)
        elif once:
            return
        else:
            time.sleep(idle)
