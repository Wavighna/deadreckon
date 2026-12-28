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
import multiprocessing as mp
import os
import platform
import subprocess
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path

import numpy as np

from .. import __version__, threats
from ..rng import SIM_VERSION, Stream
from . import mix, verdict

FORMAT = 1
SEEDS, FAULTS = 25, 4  # a worker needs about 1 GB
RUNS = SEEDS * (1 + FAULTS)  # per block
FILTERS = ("monitored_ekf",) * 5 + ("loose_ekf",) * 4 + ("dead_reckoning",)  # taken in turn, by block
NUMBERS = ("unsafe_at_s", "worst_before_m", "worst_during_m", "worst_after_m", "end_m", "nees", "latency_s")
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
        assert np.abs(x).max() < 2 ** 31
        imu[:, i * SEEDS:(i + 1) * SEEDS] = x
        del x
    truth = verdict.truth_at(f.truth.p).copy()
    trails = batch.fly(b["filter"], f.truth.home * n, np.concatenate([f.align] * n), imu,
                       {k: np.concatenate([h[k] for h in sky], 1) for k in sky[0]})
    if not (np.isfinite(trails.p).all() and np.isfinite(trails.P).all()):
        trails.p, trails.P = np.nan_to_num(trails.p, nan=1e9), np.nan_to_num(trails.P, nan=1.0)
    v = verdict.judge(trails.p, trails.P, trails.flags, np.concatenate([truth] * n, 1),
                      np.concatenate([th.phases(seeds) for th in ths]), limit, np.repeat([lies(th) for th in ths], SEEDS))
    # One failure per block, picked at random before anyone sees them, gets its replay hash recorded.
    bad, pick = np.flatnonzero(v["unsafe"]), None
    if len(bad):
        r = int(bad[int(Stream(f"{name}/{block}", "audit").uniform() * len(bad))])
        s, i = divmod(r, SEEDS)
        pick = {"run": r, "replay_sha256": f.log(i, imu[:, s * SEEDS:(s + 1) * SEEDS], sky[s]).sha256()}
    return {"block": block, "filter": b["filter"], "scenarios": b["scenarios"], "audit": pick,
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
    for d in ("bench/batch.py", "bench/campaign.py", "bench/mix.py", "bench/verdict.py", "geo.py", "rng.py", "types.py",
              "env", "nav", "sensors", "threats", "truth"):
        for p in sorted((root / d).rglob("*.py")) if (root / d).is_dir() else [root / d]:
            h.update(p.relative_to(root).as_posix().encode() + b"\0" + p.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


def finished(out):
    """Every whole line, cutting off a torn last one."""
    path, rows, good = Path(out) / "blocks.jsonl", [], 0
    if not path.exists():
        return rows
    with open(path, "r+b") as f:
        for line in f:
            if not line.endswith(b"\n"):
                break
            try:
                rows.append(json.loads(line))
            except ValueError:
                break
            good += len(line)
        f.truncate(good)
    if len({r["block"] for r in rows}) != len(rows):
        raise ValueError(f"{path} holds the same block twice")
    return rows


def _one_thread():
    for k in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
        os.environ[k] = "1"


def run(out, runs, name="deadreckon-1", limit=50.0, workers=None, minutes=None, say=print):
    """Flies whatever is missing. Returns the manifest."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    head = {"format": FORMAT, "kind": "navigation-only", "name": name, "limit_m": limit, "seeds_per_block": SEEDS,
            "faults_per_seed": FAULTS, "filters": list(FILTERS), "mix": mix.FAULTS, "how_many_faults": mix.HOW_MANY,
            "deadreckon": __version__, "sim_version": SIM_VERSION, "code_sha256": code_hash()}
    head = json.loads(json.dumps(head))
    path = out / "campaign.json"
    m = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {**head, "sessions": []}
    changed = [k for k in head if m.get(k) != head[k]]
    if changed:
        raise ValueError(f"{out} was started with a different {', '.join(changed)}; use a new folder")
    save = lambda: path.write_text(json.dumps(m, indent=1) + "\n", encoding="utf-8")
    have = {r["block"] for r in finished(out)}
    blocks = -(-runs // RUNS)
    todo = [b for b in range(blocks) if b not in have]
    workers = workers or max(1, (os.cpu_count() or 2) - 1)
    say(f"{len(have) * RUNS:,} runs already done; {len(todo) * RUNS:,} to fly on {workers} workers.")
    began, done = time.time(), 0
    session = {"started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "workers": workers, **machine()}
    m["sessions"].append(session)
    if todo:
        _one_thread()  # before the workers start; each uses one core
        with open(out / "blocks.jsonl", "a", encoding="utf-8") as f, \
                ProcessPoolExecutor(workers, mp_context=mp.get_context("spawn")) as pool:
            queue, waiting, last = iter(todo), set(), 0.0
            while True:
                late = minutes and time.time() - began > 60 * minutes
                while not late and len(waiting) < 2 * workers and (b := next(queue, None)) is not None:
                    waiting.add(pool.submit(fly_block, (name, b, limit)))
                if not waiting:
                    break
                ready, waiting = wait(waiting, return_when=FIRST_COMPLETED)
                for r in ready:
                    f.write(json.dumps(r.result(), separators=(",", ":"), allow_nan=False) + "\n")
                    done += 1
                f.flush()
                if time.time() - last > 30:
                    last, took = time.time(), time.time() - began
                    session.update(blocks=done, wall_s=round(took, 1))
                    save()
                    say(f"  {(len(have) + done) * RUNS:,} runs done, {done * RUNS / took:,.0f} a second", flush=True)
    session.update(blocks=done, wall_s=round(time.time() - began, 1))
    save()
    return m
