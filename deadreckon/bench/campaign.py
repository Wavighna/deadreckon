"""Up to millions of seeded navigation-only flights, safe to interrupt and resume.

    deadreckon campaign run --out big --runs 1000000
    deadreckon campaign verify --out big --failures 300      replay a random sample the slow, sealed way
    deadreckon campaign report --out big

A block is the unit of work. It flies 25 new seeds under one set of conditions, then puts each of those flights
through five scenarios: a clean control and four faults. One reference filter navigates the whole block. A run
is one filter on one seed in one scenario. Runs in a block share routes and settings, so blocks, not runs,
are the independent unit in every interval. Nothing here is an autopilot flight.

One line of blocks.jsonl per finished block. A torn last line, from a crash, is dropped and flown again.
"""
from __future__ import annotations

import hashlib
import json
import math
import multiprocessing as mp
import os
import platform
import subprocess
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from .. import __version__, threats
from ..rng import SIM_VERSION, Stream
from . import mix, verdict

FORMAT = 2
SEEDS, FAULTS = 25, 4  # a worker needs about 1 GB
RUNS = SEEDS * (1 + FAULTS)  # per block
FILTERS = ("monitored_ekf",) * 5 + ("loose_ekf",) * 4 + ("dead_reckoning",)  # taken in turn, by block
NUMBERS = ("unsafe_at_s", "worst_before_m", "worst_during_m", "worst_after_m", "end_m", "nees", "latency_s",
           "at_start_m", "at_release_m", "mean_nis", "nis_epochs", "bound_out_s", "error_out_s",
           "radius_start_m", "radius_release_m", "radius_end_m", "max_vertical_m", "vertical_at_s")
FLAGS = ("unsafe", "misled", "false_alarm")


def plan(name, block):
    """Everything about a block, from its number alone."""
    s = Stream(f"{name}/{block}", "campaign")
    c = mix.conditions(s)
    parts = [{"flight": c}] + [{**mix.faults(s), "flight": c} for _ in range(FAULTS)]
    return {"block": block, "filter": FILTERS[block % len(FILTERS)], "scenarios": [mix.write(p) for p in parts],
            "seeds": [f"{name}/{block}/{i}" for i in range(SEEDS)]}


def lies(th):
    """Whether the receiver hears false signals, as opposed to none, or good ones and a bad IMU."""
    return bool({"jump", "drift", "altitude", "replay"} & set(getattr(th, "parts", {})))


def fly_block(args):
    """Flies and judges one block. Returns its line of blocks.jsonl as a dict."""
    name, block, limit = args
    from ..env import Flights
    from . import batch
    cpu, wall = time.process_time(), time.time()
    b = plan(name, block)
    seeds, ths = tuple(b["seeds"]), [threats.get(x) for x in b["scenarios"]]
    f = Flights(seeds, ths[0].duration, ths[0].conditions)
    n, sky = len(ths), [f.gnss(th) for th in ths]
    imu = np.empty((len(f.truth.t) - 1, n * SEEDS, 6), np.int32)  # built in place: this is most of the memory
    for i, th in enumerate(ths):
        x = f.imu(th)
        if np.abs(x).max() >= 2 ** 31:
            raise ArithmeticError(f"block {block}: IMU outside int32 range")
        imu[:, i * SEEDS:(i + 1) * SEEDS] = x
        del x
    truth = verdict.truth_at(f.truth.p).copy()
    trails = batch.fly(b["filter"], f.truth.home * n, np.concatenate([f.align] * n), imu,
                       {k: np.concatenate([h[k] for h in sky], 1) for k in sky[0]})
    if not (np.isfinite(trails.p).all() and np.isfinite(trails.P).all()):
        raise ArithmeticError(f"block {block}: non-finite solution, cannot score")
    try:
        np.linalg.cholesky(trails.P)
    except np.linalg.LinAlgError as exc:
        raise ArithmeticError(f"block {block}: non-positive position covariance") from exc
    actual = np.concatenate([truth] * n, 1)
    edges = np.concatenate([th.phases(seeds) for th in ths])
    v = verdict.judge(trails.p, trails.P, trails.flags, actual, edges, limit,
                      np.repeat([lies(th) for th in ths], SEEDS))
    # The vertical verdict is verdict.judge's, the one definition the release gate and the autopilots also use.
    # The stored names stay as they were, so blocks written by earlier runs still read.
    v["max_vertical_m"], v["vertical_at_s"] = v["worst_vertical_m"], v["unsafe_vertical_at_s"]
    missed = np.hypot(*(trails.p - actual)[..., :2].transpose(2, 0, 1))
    for key, col in (("at_start_m", 1), ("at_release_m", 2)):
        k = np.rint(edges[:, col] * verdict.HZ).astype(int) - 1
        v[key] = missed[k, np.arange(n * SEEDS)]
    for key, col in (("radius_start_m", 1), ("radius_release_m", 2), ("radius_end_m", 3)):
        k = np.rint(edges[:, col] * verdict.HZ).astype(int) - 1
        cov = trails.P[k, np.arange(n * SEEDS), :2, :2]
        v[key] = np.sqrt(5.991464547 * np.linalg.eigvalsh(cov)[:, 1])
    count = np.isfinite(trails.nis).sum(axis=0)
    v["nis_epochs"] = count
    v["mean_nis"] = np.divide(np.nansum(trails.nis, axis=0), count, where=count > 0,
                              out=np.full(n * SEEDS, np.nan))
    if np.isinf(trails.nis).any() or not np.isfinite(v["nees"]).all():
        raise ArithmeticError(f"block {block}: invalid consistency statistic")
    # Every control and fault receives the standard MeasurementLog hash, generated
    # from the very same integer arrays supplied to the batched estimators.
    fingerprints = [f.log(i, imu[:, s * SEEDS:(s + 1) * SEEDS], sky[s]).sha256()
                    for s in range(n) for i in range(SEEDS)]
    bad, pick = np.flatnonzero(v["unsafe"]), None
    if len(bad):
        r = int(bad[int(Stream(f"{name}/{block}", "audit").uniform() * len(bad))])
        pick = {"run": r, "replay_sha256": fingerprints[r]}
    return {"block": block, "filter": b["filter"], "scenarios": b["scenarios"], "audit": pick,
            "replay_sha256": fingerprints,
            **{k: "".join("01"[int(x)] for x in v[k]) for k in FLAGS},
            "detection": "".join(str(x) for x in v["detection"]),
            **{k: [None if np.isnan(x) else float(f"{x:.6g}") for x in v[k]] for k in NUMBERS},
            "cpu_s": round(time.process_time() - cpu, 3), "wall_s": round(time.time() - wall, 3)}


def machine():
    """The hardware and software, without anything that names the computer or its owner."""
    cpu, memory = platform.processor() or platform.machine(), None
    try:
        if platform.system() == "Darwin":
            ask = lambda k: subprocess.run(["sysctl", "-n", k], capture_output=True, text=True).stdout.strip()
            cpu, memory = ask("machdep.cpu.brand_string"), round(int(ask("hw.memsize")) / 2 ** 30)
        elif platform.system() == "Linux":
            cpu = next((x.split(":")[1].strip() for x in open("/proc/cpuinfo") if x.startswith("model name")), cpu)
            memory = round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2 ** 30)
    except (OSError, ValueError):
        pass
    return {"cpu": cpu, "cores": os.cpu_count(), "memory_gb": memory, "system": f"{platform.system()} {platform.release()}",
            "python": platform.python_version(), "numpy": np.__version__}


def code_hash():
    """Fingerprint of every Python file that can change a result."""
    root, h = Path(__file__).parent.parent, hashlib.sha256()
    for d in ("bench/batch.py", "bench/campaign.py", "bench/mix.py", "bench/verdict.py",
              "bench/search.py", "bench/seal.py", "geo.py", "rng.py", "types.py",
              "env", "nav", "sensors", "threats", "truth"):
        for p in sorted((root / d).rglob("*.py")) if (root / d).is_dir() else [root / d]:
            h.update(p.relative_to(root).as_posix().encode() + b"\0" + p.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


def _one_thread():
    for k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
        os.environ[k] = "1"


def write_json(path, obj):
    """An interruption must leave a complete prior manifest, never half a new one."""
    import tempfile
    path = Path(path)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False, encoding="utf-8") as f:
        tmp = Path(f.name)
        try:
            json.dump(obj, f, indent=1, allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink()
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


@contextmanager
def _writer(out):
    """One coordinator per campaign. OS locks are released even after a crash."""
    with (out / ".writer.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                if lock.tell() == 0:
                    lock.write(b"\0")
                    lock.flush()
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("campaign already running, or filesystem cannot lock") from exc
        yield


def _digest(r):
    return hashlib.sha256(json.dumps(r, sort_keys=True, allow_nan=False,
                                     separators=(",", ":")).encode()).hexdigest()


def finished(out, *, repair=False):
    """Read a consistent prefix. Only a writer holding the OS lock may repair a torn tail."""
    out = Path(out)
    path, rows = out / "blocks.jsonl", []
    m = json.loads((out / "campaign.json").read_text(encoding="utf-8"))
    recorded = m.get("committed_blocks", 0)
    if not path.exists():
        if recorded:
            raise ValueError("campaign ledger is missing")
        return rows
    seen = set()
    with path.open("r+b" if repair else "rb") as f:
        for lineno, line in enumerate(f, 1):
            if not line.endswith(b"\n"):
                if lineno <= recorded:
                    raise ValueError(f"{path} lost a committed block at line {lineno}")
                if repair:
                    f.truncate(f.tell() - len(line))
                break
            try:
                r = json.loads(line)
                block = r["block"]
                if type(block) is not int or not 0 <= block < m.get("target_blocks", 2**63):
                    raise ValueError("unexpected block ID")
                if block in seen:
                    raise ValueError("same block twice")
                if m["format"] >= 2:
                    sha = r.pop("row_sha256")
                    if sha != _digest(r):
                        raise ValueError("record checksum mismatch")
                    assigned = plan(m["name"], block)
                    if r["filter"] != assigned["filter"] or r["scenarios"] != assigned["scenarios"]:
                        raise ValueError("plan mismatch")
                    for key in (*FLAGS, *NUMBERS, "detection", "replay_sha256"):
                        if len(r[key]) != RUNS:
                            raise ValueError(f"expected {RUNS} values for {key}")
                seen.add(block)
                rows.append(r)
            except (KeyError, ValueError, TypeError, AttributeError) as exc:
                raise ValueError(f"invalid campaign line {lineno} in {path}: {exc}") from exc
    if len(rows) < recorded:
        raise ValueError(f"{path} lost committed blocks")
    return rows


def _manifest(name, limit):
    return json.loads(json.dumps({
        "format": FORMAT, "kind": "navigation-only", "name": name, "limit_m": limit,
        "vertical_limit_m": verdict.UP, "seeds_per_block": SEEDS, "faults_per_seed": FAULTS,
        "filters": list(FILTERS), "mix": mix.FAULTS, "how_many_faults": mix.HOW_MANY,
        "deadreckon": __version__, "sim_version": SIM_VERSION, "code_sha256": code_hash(),
        "numpy": np.__version__, "python": platform.python_version(),
    }))


def run(out, runs, name="deadreckon-1", limit=50.0, workers=None, minutes=None, say=print):
    """Resume a fixed namespace. The target may grow. Failed blocks are recorded for retry."""
    if type(runs) is not int or runs < 1 or not math.isfinite(limit) or limit <= 0:
        raise ValueError("use a positive run count and a finite positive horizontal limit")
    if ((workers is not None and (type(workers) is not int or workers < 1))
            or (minutes is not None and (not math.isfinite(minutes) or minutes <= 0))):
        raise ValueError("workers and minutes must be positive")
    if not isinstance(name, str) or not 1 <= len(name) <= 80 or not name.isprintable():
        raise ValueError("use a printable campaign name of 1 to 80 characters")
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    with _writer(out):
        return _run_locked(out, runs, name, limit, workers, minutes, say)


def _run_locked(out, runs, name, limit, workers, minutes, say):
    path = out / "campaign.json"
    ledger = out / "blocks.jsonl"
    head = _manifest(name, limit)
    if not path.exists() and ledger.exists():
        raise ValueError("refusing to adopt blocks without their original manifest")
    m = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {**head, "sessions": []}
    changed = [k for k in head if m.get(k) != head[k]]
    if changed:
        raise ValueError(f"{out} was started with a different {', '.join(changed)}; use a new folder")
    blocks = -(-runs // RUNS)
    if blocks < m.get("target_blocks", 0):
        raise ValueError("cannot shrink an existing campaign")
    have = {r["block"] for r in finished(out, repair=True)} if path.exists() else set()
    todo = [b for b in range(blocks) if b not in have]
    workers = min(len(todo), workers or min(5, max(1, (os.cpu_count() or 2) - 1)))
    say(f"{len(have) * RUNS:,} runs already done; {len(todo) * RUNS:,} to fly on {workers} workers.")
    if not todo:
        if m["sessions"] and m["sessions"][-1].get("state") == "running":
            m["sessions"][-1]["state"] = "interrupted"
        m.update(state="complete", committed_blocks=len(have))
        write_json(path, m)
        return m
    if m["sessions"] and m["sessions"][-1].get("state") == "running":
        m["sessions"][-1]["state"] = "interrupted"
    m.update(target_runs=runs, target_blocks=blocks, state="running", committed_blocks=len(have))
    began, done = time.monotonic(), 0
    session = {"started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "workers": workers, **machine(), "state": "running", "errors": []}
    m["sessions"].append(session)

    def save():
        m["committed_blocks"] = len(have) + done
        session.update(blocks=done, wall_s=round(time.monotonic() - began, 3))
        write_json(path, m)

    save()  # establish the namespace even if a worker crashes immediately
    _one_thread()
    try:
        with ledger.open("ab") as f, ProcessPoolExecutor(
                workers, mp_context=mp.get_context("spawn")) as pool:
            queue, waiting, last = iter(todo), {}, began
            while True:
                late = minutes is not None and time.monotonic() - began > 60 * minutes
                while not late and len(waiting) < 2 * workers and (b := next(queue, None)) is not None:
                    waiting[pool.submit(fly_block, (name, b, limit))] = b
                if not waiting:
                    break
                ready, _ = wait(waiting, return_when=FIRST_COMPLETED)
                for future in ready:
                    block = waiting.pop(future)
                    try:
                        row = future.result()
                        if row["block"] != block:
                            raise ValueError("returned the wrong block")
                        row["row_sha256"] = _digest(row)
                        body = json.dumps(row, separators=(",", ":"), allow_nan=False).encode() + b"\n"
                    except Exception as exc:
                        session["errors"].append({"block": block, "error": type(exc).__name__,
                                                  "reason": str(exc)[:240]})
                        if len(session["errors"]) >= 10:
                            raise ValueError("ten failed blocks, inspect campaign.json before retrying") from exc
                        continue
                    f.write(body)
                    done += 1
                f.flush()
                if time.monotonic() - last >= 30:
                    os.fsync(f.fileno())
                    last = time.monotonic()
                    save()
                    say(f"  {(len(have) + done) * RUNS:,} runs done, {done * RUNS / (last-began):,.1f} a second", flush=True)
            os.fsync(f.fileno())
        session["state"] = "failed" if session["errors"] else "finished"
        if session["errors"]:
            raise ValueError("failed blocks not counted, inspect campaign.json and resume to retry")
    finally:
        if session["state"] == "running":
            session["state"] = "interrupted"
        m["state"] = "complete" if len(have) + done == blocks else "incomplete"
        save()
    return m
