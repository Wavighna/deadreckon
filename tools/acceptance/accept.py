#!/usr/bin/env python3
"""Runs the atlas's 400 published replay commands again, one receipt each, and can be stopped and resumed.

    python3 accept.py run     --out DIR --campaign DIR --atlas DIR --python PYTHON [--workers 1|2] [--limit N]
    python3 accept.py status  --out DIR --campaign DIR --atlas DIR --python PYTHON
    python3 accept.py report  --out DIR --campaign DIR --atlas DIR --python PYTHON --to ANOTHER_DIR

Only deadreckon 7fca21f is run, from a copy whose git tree is checked before every case. Each command is checked
against the campaign's ledger first and is started as a list of arguments, never through a shell. Everything is
written under --out (or --to). The campaign, the atlas and the clone are only read. A run with nothing left to do
writes nothing, and `report` never replaces a report that says something else.

Exit code 0: all 400 agree. 1: some disagree or did not finish. 2: refused to start. 3: not all were run.
"""
import argparse
import collections
import fcntl
import hashlib
import io
import json
import math
import os
import queue
import re
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import evidence
from evidence import FIELDS, FLAGS, NUMBERS, UNSEEN, Unusable

HERE = Path(__file__).resolve().parent
FORMAT, CASES = 1, 400
REVISION = "7fca21ffd0649860c4fe416b35e978240eb29d68"
TREE = "49b04ebf230f8c84845a4fa4aa99ca0589028380"  # git's own hash of the deadreckon folder at that revision
CODE = "e1eda8562d976ebad29a548546d6424a0aa01be9437fe5a8dea3db39d3eb426c"  # what the campaign says it was flown with
INPUTS = ("campaign.json", "blocks.jsonl", "summary.json", "replayed.json")
COMMAND = re.compile(r'python -m deadreckon\.bench\.cli campaign replay --out "\$CAMPAIGN" --block (\d+) --slot (\d+) --index (\d+) --save replay-(\d+)-(\d+)-(\d+)')
SANDBOX = "/usr/bin/sandbox-exec"
TIMEOUT_S, CASE_MB, TOTAL_MB, FREE_GB = 300, 40, 200, 2
NEAR = 0.1  # a value that uses this much of its tolerance is named in the report
DONE = ("agrees", "disagrees")                               # kept when resuming
AGAIN = ("not run", "did not finish", "stale", "changed")  # run when resuming


class Refused(Exception):
    pass


class Halted(Exception):
    """Something other than a case went wrong, so nothing more may run."""


# --- small things

def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def compact(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(x):
    return hashlib.sha256(compact(x).encode()).hexdigest()


def file_sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for part in iter(lambda: f.read(1 << 20), b""):
            h.update(part)
    return h.hexdigest()


def stamp(path):
    s = os.stat(path)
    return s.st_ino, s.st_size, s.st_mtime_ns


def save(path, data):
    """The whole file or the old one, even if the power goes."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".new-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def size_of(folder):
    total = 0
    for root, _, files in os.walk(folder):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except FileNotFoundError:
                pass
    return total


def strict(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("the same key appears twice")
    return out


def parse(raw):
    def bad(x):
        raise ValueError(f"{x} is not a number JSON allows")
    return json.loads(raw, object_pairs_hook=strict, parse_constant=bad)


# --- the pinned code

def git_tree(folder):
    """The hash git gives a folder, worked out from the files on disk. Anything extra or changed gives another."""
    entries = []
    for p in Path(folder).iterdir():
        if p.is_symlink():
            raise Refused(f"{p.name} in the pinned code is a link")
        if p.is_dir():
            entries.append((p.name + "/", b"40000 " + p.name.encode(), bytes.fromhex(git_tree(p))))
        else:
            data = p.read_bytes()
            mode = b"100755 " if p.stat().st_mode & 0o100 else b"100644 "
            entries.append((p.name, mode + p.name.encode(), hashlib.sha1(b"blob %d\0" % len(data) + data).digest()))
    body = b"".join(head + b"\0" + sha for _, head, sha in sorted(entries, key=lambda e: e[0].encode()))
    return hashlib.sha1(b"tree %d\0" % len(body) + body).hexdigest()


def pinned(out, repo=None):
    """The folder that holds the checked copy of deadreckon at 7fca21f, copied out of a clone the first time."""
    source = out / "source"
    if not source.exists():
        if repo is None:  # the copy that came with this program, checked below like any other
            if not (HERE / "source" / "deadreckon").is_dir():
                raise Refused("there is no pinned copy of deadreckon yet; give --repo a clone that has 7fca21f")
            check_source(HERE / "source")
            stage = Path(tempfile.mkdtemp(dir=out, prefix=".source-"))
            shutil.copytree(HERE / "source" / "deadreckon", stage / "deadreckon")
            os.chmod(stage, 0o755)
            os.rename(stage, source)
            check_source(source)
            return source
        git = subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", REVISION, "deadreckon"], capture_output=True, env={"PATH": "/usr/bin:/bin", "GIT_OPTIONAL_LOCKS": "0"})
        if git.returncode:
            raise Refused(f"the clone does not have {REVISION[:7]}")
        stage = Path(tempfile.mkdtemp(dir=out, prefix=".source-"))
        try:
            with tarfile.open(fileobj=io.BytesIO(git.stdout)) as tar:
                for x in tar:
                    if not x.isfile():
                        continue
                    name = Path(x.name)
                    if name.is_absolute() or ".." in name.parts:
                        raise Refused(f"unexpected path in the revision: {x.name}")
                    (stage / name).parent.mkdir(parents=True, exist_ok=True)
                    (stage / name).write_bytes(tar.extractfile(x).read())
                    (stage / name).chmod(0o755 if x.mode & 0o100 else 0o644)
            os.chmod(stage, 0o755)
            os.rename(stage, source)
        finally:
            shutil.rmtree(stage, ignore_errors=True)
    check_source(source)
    return source


def check_source(source):
    if sorted(p.name for p in source.iterdir()) != ["deadreckon"] or git_tree(source / "deadreckon") != TREE:
        raise Refused(f"the copy of deadreckon in {source.name}/ is not {REVISION[:7]}; delete that folder and give --repo")


# --- the published cases, checked against the ledger before anything runs

class Published:
    def __init__(self, campaign, atlas, cases=CASES):
        self.campaign, self.files = Path(campaign).resolve(), {}
        for name in INPUTS:
            self.files[name] = self.campaign / name
        self.files["atlas.json"] = Path(atlas).resolve() / "atlas.json"
        try:
            self.stamps = {n: stamp(p) for n, p in self.files.items()}
            self.hashes = {n: file_sha(p) for n, p in self.files.items()}
            atlas, replayed, m = (parse(self.files[n].read_bytes()) for n in ("atlas.json", "replayed.json", "campaign.json"))
        except (OSError, ValueError) as e:
            raise Refused(f"cannot read the published files: {e.__class__.__name__}: {getattr(e, 'strerror', None) or e}") from None
        problems = []
        try:
            for n in INPUTS:
                x = atlas["inputs"][n]
                if (x if isinstance(x, str) else x["sha256"]) != self.hashes[n]:
                    problems.append(f"{n} is not the file the atlas was made from")
            if atlas["ok"] is not True or m["kind"] != "navigation-only":
                problems.append("this is not a finished atlas of a navigation-only campaign")
            if {atlas["code_sha256"], replayed["code_sha256"], m["code_sha256"]} != {CODE}:
                problems.append("the campaign was not flown with the pinned code")
            self.manifest, self.limit, self.vertical = m, m["limit_m"], m["vertical_limit_m"]
            self.tolerance = {"metres": replayed["tolerance_m"], "relative": replayed["tolerance_relative"], "times_s": replayed["tolerance_time_s"], "nees_floor": replayed["tolerance_nees_floor"]}
            if not all(type(x) in (int, float) and 0 < x < 10 for x in self.tolerance.values()):
                problems.append("the declared tolerances are not usable")
            seeds, listed = m["seeds_per_block"], atlas["replays"]
            self.earlier = {(r["block"], r["run"]): r for r in replayed["runs"]}
            if len(listed) != cases or len({(c["block"], c["slot"], c["index"]) for c in listed}) != cases:
                problems.append(f"the atlas does not list {cases} different replays")
            if {(c["block"], c["slot"] * seeds + c["index"]) for c in listed} != set(self.earlier) or len(replayed["runs"]) != len(listed):
                problems.append("the atlas and replayed.json list different runs")
            self.rows = self._ledger({c["block"] for c in listed}, problems)
            self.cases = []
            for c in sorted(listed, key=lambda c: (c["block"], c["slot"], c["index"])):
                wrong = self._check(c, seeds)
                problems += [f"block {c['block']}, slot {c['slot']}, index {c['index']}: {w}" for w in wrong]
                if not wrong:
                    row = self.rows[c["block"]]
                    scenarios = {"control": row["scenarios"][0], **({"fault": row["scenarios"][c["slot"]]} if c["slot"] else {})}
                    self.cases.append({**{k: c[k] for k in ("block", "slot", "index", "estimator", "seed", "scenario", "command")},
                                       "seeds": seeds, "run": c["slot"] * seeds + c["index"], "scenarios": scenarios, "id": f"{c['block']}-{c['slot']}-{c['index']}"})
        except (KeyError, TypeError, IndexError, AttributeError) as e:
            problems.append(f"the published files are malformed: {type(e).__name__}: {e}")
        if problems:
            raise Refused("\n".join(problems[:20]))

    def _ledger(self, wanted, problems):
        rows = {}
        with self.files["blocks.jsonl"].open("rb") as f:
            for line in f:
                row = parse(line)
                if row["block"] in wanted:
                    if row["block"] in rows:
                        problems.append(f"block {row['block']} is in the ledger twice")
                    if digest({k: v for k, v in row.items() if k != "row_sha256"}) != row["row_sha256"]:
                        problems.append(f"block {row['block']} does not match its checksum in the ledger")
                    rows[row["block"]] = row
        return rows

    def _check(self, c, seeds):
        """What is wrong with one published command, compared with the ledger and with the campaign's own replay."""
        ids = [c[k] for k in ("block", "slot", "index")]
        if any(type(x) is not int or x < 0 for x in ids) or c["index"] >= seeds:
            return ["its identity is not usable"]
        row = self.rows.get(c["block"])
        if row is None:
            return ["its block is not in the ledger"]
        if c["slot"] >= len(row["scenarios"]):
            return ["its slot is not in the ledger"]
        wrong, run, was = [], c["slot"] * seeds + c["index"], self.earlier.get((c["block"], c["slot"] * seeds + c["index"]))
        text = COMMAND.fullmatch(c["command"])
        if not text or [int(x) for x in text.groups()] != ids * 2:
            wrong.append("its command does not name this run")
        elif shlex.split(c["command"]) != plain(c):
            wrong.append("its command does not split into the expected arguments")
        for name, said, true in (("estimator", c["estimator"], row["filter"]), ("scenario", c["scenario"], row["scenarios"][c["slot"]]),
                                 ("seed", c["seed"], f"{self.manifest['name']}/{c['block']}/{c['index']}")):
            if said != true:
                wrong.append(f"its {name} is not the ledger's")
        if was is None:
            wrong.append("the campaign has no replay of it")
        elif (was["filter"], was["scenario"], was["seed"], was["replay_sha256"]) != (row["filter"], row["scenarios"][c["slot"]], c["seed"], row["replay_sha256"][run]):
            wrong.append("the campaign's own replay entry is not the ledger's")
        return wrong

    def unchanged(self):
        for n, p in self.files.items():
            try:
                same = stamp(p) == self.stamps[n]
            except OSError:
                same = False
            if not same:
                raise Halted(f"{n} changed while the suite was running")


def plain(case):
    """The published command as a list of arguments, built from the checked numbers and not from its text."""
    b, s, i = (str(case[k]) for k in ("block", "slot", "index"))
    return ["python", "-m", "deadreckon.bench.cli", "campaign", "replay", "--out", "$CAMPAIGN", "--block", b, "--slot", s, "--index", i, "--save", f"replay-{b}-{s}-{i}"]


# --- running the pinned code

class Lab:
    """How a program is started: a list of arguments, a short fixed environment and, on macOS, no network and no
    writing outside the work folder."""

    def __init__(self, out, python, campaign, source):
        self.out, self.python, self.campaign, self.source = out, str(python), str(campaign), source
        self.work = out / "work"
        self.confined = os.path.exists(SANDBOX)
        if re.search(r'["\\\n]', str(self.work)):
            raise Refused("the output folder's name cannot be used safely")
        self.names = {self.campaign: "$CAMPAIGN", str(source): "source", str(out): "acceptance", str(Path.home()): "~", os.path.dirname(self.python): "bin"}
        self.stop = threading.Event()
        self.peak_mb = 0.0

    def start(self, args, stage):
        head = [SANDBOX, "-p", f'(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* (subpath "{self.work}") (literal "/dev/null"))'] if self.confined else []
        env = {"PATH": "/usr/bin:/bin", "TMPDIR": str(stage), "PYTHONPATH": str(self.source), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1",
               **{k: "1" for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS")}}
        with open(stage / "out.txt", "ab") as o, open(stage / "err.txt", "ab") as e:
            return subprocess.Popen([*head, *args], stdin=subprocess.DEVNULL, stdout=o, stderr=e, cwd=self.source, env=env, start_new_session=True)

    def run(self, args, stage, timeout=None):
        """{exit, wall_s, cpu_s, peak_mb, ended} once it is over. Its whole process group is gone by then."""
        began, p, ended, looked = time.monotonic(), self.start(args, stage), None, 0.0
        timeout = timeout or TIMEOUT_S
        try:
            while True:
                pid, status, used = os.wait4(p.pid, os.WNOHANG)
                if pid:
                    p.returncode = os.waitstatus_to_exitcode(status)
                    break
                t = time.monotonic()
                if ended is None:
                    if self.stop.is_set():
                        ended = "stopped"
                    elif t - began > timeout:
                        ended = f"took longer than {timeout:g} s"
                    elif t - looked > 1:
                        looked, mb = t, size_of(stage) / 1e6
                        if mb > CASE_MB:
                            ended = f"wrote more than {CASE_MB} MB"
                    if ended:
                        self.kill(p.pid)
                time.sleep(0.05)
        finally:
            self.kill(p.pid)
        scale = 1e6 if sys.platform == "darwin" else 1e3
        return {"exit": p.returncode, "wall_s": round(time.monotonic() - began, 2), "cpu_s": round(used.ru_utime + used.ru_stime, 2), "peak_mb": round(used.ru_maxrss / scale), "ended": ended}

    @staticmethod
    def kill(group):
        try:
            os.killpg(group, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    def text(self, stage, name):
        return evidence.scrub((stage / name).read_bytes().decode("utf-8", "replace"), self.names)

    def stage(self, name):
        s = self.work / name
        s.mkdir(parents=True)
        return s

    def probe(self):
        """Exact versions, and proof that the pinned copy is what gets imported."""
        stage = self.stage(f"probe-{os.getpid()}-{time.monotonic_ns()}")
        try:
            r = self.run([self.python, str(HERE / "inside.py"), "probe", str(self.out / ".write-test")], stage, 120)
            if self.stop.is_set():
                raise Refused("stopped before anything was run")
            if r["exit"]:
                raise Refused("the replaying Python cannot run the pinned code:\n" + self.text(stage, "err.txt"))
            x = parse((stage / "out.txt").read_bytes())
        except ValueError as e:
            raise Refused(f"the replaying Python gave an unreadable answer: {e}") from None
        finally:
            shutil.rmtree(stage, ignore_errors=True)
        if set(x.pop("origins")) != {str(self.source)}:
            raise Refused("the replaying Python imports another copy of deadreckon")
        if x["code_sha256"] != CODE:
            raise Refused("the replaying Python does not see the campaign's code")
        if self.confined and not (x["network_refused"] and x["outside_writes_refused"]):
            raise Refused("the confinement does not hold")
        x["confined"] = self.confined
        return x


def binding(pub, about):
    """Everything a receipt depends on. If any of it differs, the receipt is stale."""
    return {**{f"{n} SHA-256": h for n, h in sorted(pub.hashes.items())}, "deadreckon tree": TREE, **{f"{n} SHA-256": file_sha(HERE / n) for n in ("evidence.py", "inside.py")},
            **{k: about[k] for k in ("python", "numpy", "blas", "system", "machine")}}


# --- judging

def close(field, a, b, tol):
    """Whether two values of a field agree within the tolerances the campaign declared."""
    if a is None or b is None or isinstance(a, (bool, str)) or isinstance(b, (bool, str)) or field == "latency_s":
        return type(a) is type(b) and a == b if isinstance(a, (bool, str)) or isinstance(b, (bool, str)) else a == b
    return abs(a - b) <= allowed(field, a, tol)


def allowed(field, a, tol):
    if field.endswith("_s"):
        return tol["times_s"] + 1e-9
    return max(tol["nees_floor"] if field == "nees" else tol["metres"], tol["relative"] * abs(a))


def weigh(case, pub, receipt):
    """(outcome, problems, table) worked out only from the values kept in a receipt and the ledger as it is now.

    table: {flight: {field: state}}; a state is agrees, differs, absent (no value on either side), unseen (nothing
    can show it) or missing (it should be there and is not).
    """
    if receipt["error"]:
        return "did not finish", [receipt["error"]], {}
    row, tol, problems, table = pub.rows[case["block"]], pub.tolerance, [], {}
    said = receipt["said"]
    if said["code_sha256"] != CODE:
        problems.append("the evidence names other code")
    if any(said["tolerance"].get(k) != v for k, v in tol.items()):
        problems.append("the command used other tolerances than the campaign declared")
    if set(receipt["flights"]) != set(case["scenarios"]):
        problems.append("a flight is missing")
    for label, f in receipt["flights"].items():
        ledger, states = evidence.recorded(row, f["run"]), {}
        if f["run"] != (case["run"] if label == "fault" or not case["slot"] else case["index"]):
            problems.append(f"{label}: it is another run")
        if not f["window_agrees"]:
            problems.append(f"{label}: the fault window is not the scenario's")
        for k in FIELDS:
            was, command, again = ledger[k], f["command"].get(k, "missing"), f["recomputed"].get(k, "missing")
            if f["recorded"][k] != was:
                problems.append(f"{label}: the command read {k} as {f['recorded'][k]!r} and the ledger says {was!r}")
            if k in UNSEEN:
                states[k] = "unseen" if was not in (None, 0) else "absent"
            elif command == "missing" or again == "missing":
                states[k] = "missing"
            elif not (close(k, was, command, tol) and close(k, was, again, tol)):
                states[k] = "differs"
            else:
                states[k] = "absent" if was is None else "agrees"
                if type(command) is float and abs(command - again) > 1e-6 * max(1.0, abs(command)):
                    problems.append(f"{label}: {k} is {command!r} from the command and {again!r} from its own evidence")
            if states[k] in ("missing", "differs"):
                problems.append(f"{label}: {k} {'is missing from the replay' if states[k] == 'missing' else f'was {was!r}, the command gives {command!r} and its evidence gives {again!r}'}")
        table[label] = states
    if receipt["process"]["exit"] != 0 and not problems:
        problems.append("the command refused this run although every value agrees")
    return "disagrees" if problems else "agrees", problems, table


def against_earlier(case, pub, receipt):
    """How this replay compares with the one the campaign published: identical, close or different."""
    was, f = pub.earlier[case["block"], case["run"]], receipt["flights"]["fault" if case["slot"] else "control"]["command"]
    worst = max(f[k] for k in ("worst_before_m", "worst_during_m", "worst_after_m"))
    if (f["replay_sha256"], f["unsafe"], f["misled"]) != (was["replay_sha256"], was["unsafe"][1], was["misled"][1]):
        return "different"
    return "identical" if round(worst, 3) == was["worst_m"][1] else "close" if close("worst_m", was["worst_m"][1], worst, pub.tolerance) else "different"


# --- receipts and the journal

def path_of(out, case):
    return out / "receipts" / f"{case['block']:04d}-{case['slot']}-{case['index']:02d}.json"


def seal(receipt):
    return {**receipt, "sha256": digest({k: v for k, v in receipt.items() if k != "sha256"})}


class Journal:
    """One line for each thing that happened, written as it happens. A torn last line is a crash, and is reported."""

    def __init__(self, path):
        self.path, self.lock, self.lines, self.damaged = path, threading.Lock(), [], 0
        raw = path.read_bytes() if path.exists() else b""
        for line in raw.splitlines(True):
            try:
                x = parse(line)
                if not line.endswith(b"\n") or not isinstance(x, dict) or not isinstance(x.get("event"), str):
                    raise ValueError
                self.lines.append(x)
            except ValueError:
                self.damaged += 1
        self.torn = bool(raw) and not raw.endswith(b"\n")

    def add(self, event, **more):
        x = {"event": event, "at": now(), **more}
        with self.lock:
            with self.path.open("ab") as f:
                f.write((b"\n" if self.torn else b"") + compact(x).encode() + b"\n")
                f.flush()
                os.fsync(f.fileno())
            self.torn = False
            self.lines.append(x)

    def finished(self, case):
        return [x for x in self.lines if x["event"] == "finished" and x.get("case") == case["id"]]


def look(out, case, pub, bound, journal):
    """(state, why, receipt or None, table) for one case, from what is on disk now."""
    path = path_of(out, case)
    if not path.exists():
        return "not run", ["there is no receipt"], None, {}
    try:
        receipt = parse(path.read_bytes())
        if receipt.get("sha256") != digest({k: v for k, v in receipt.items() if k != "sha256"}):
            return "changed", ["the receipt does not match its own checksum"], None, {}
        noted = journal.finished(case)
        if not noted or noted[-1].get("receipt_sha256") != receipt["sha256"]:
            return "changed", ["the journal does not list this receipt as this case's latest"], None, {}
        if receipt["format"] != FORMAT or any(receipt["case"][k] != case[k] for k in ("block", "slot", "index", "estimator", "seed", "scenario")) or receipt["arguments"] != plain(case):
            return "changed", ["the receipt is about something else"], None, {}
        old = [k for k in {**bound, **receipt["bound_to"]} if receipt["bound_to"].get(k) != bound.get(k)]
        if old:
            return "stale", [f"{k} was {str(receipt['bound_to'].get(k))[:20]}, now {str(bound.get(k))[:20]}" for k in sorted(old)], None, {}
        outcome, problems, table = weigh(case, pub, receipt)
        if (outcome, problems) != (receipt["outcome"], receipt["problems"]):
            return "changed", ["the receipt's result does not follow from its own values"], None, {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, RecursionError) as e:
        return "changed", [f"the receipt cannot be read: {type(e).__name__}"], None, {}
    return outcome, problems, receipt, table


# --- one case

def fly(case, pub, lab, bound, about):
    """The receipt for one case, or None if the suite was told to stop."""
    stage = lab.stage(f"{os.getpid()}-{case['id']}-{time.monotonic_ns()}")
    try:
        args = plain(case)
        folder = stage / args[-1]
        args = [lab.python, *args[1:6], lab.campaign, *args[7:-1], str(folder)]
        began, did = now(), lab.run([*args], stage)
        if lab.stop.is_set():
            return None
        out, err = lab.text(stage, "out.txt"), lab.text(stage, "err.txt")
        got, error, explained = {"flights": {}, "evidence": None, "said": None}, None, None
        if did["ended"]:
            error = did["ended"]
        elif did["exit"] and "does not repeat what the campaign recorded" in err:
            # It refused because a value disagrees, and saved nothing. The same code is asked for both sets of values.
            folder = stage / "explained"
            explained = lab.run([lab.python, str(HERE / "inside.py"), "explain", lab.campaign, *(str(case[k]) for k in ("block", "slot", "index")), str(folder)], stage)
            if lab.stop.is_set():
                return None
            if explained["exit"]:
                error = "the command says this run disagrees, and asking for the values failed: " + lab.text(stage, "err.txt")[-600:]
        elif did["exit"]:
            error = f"exit code {did['exit']}: {err[-600:].strip() or 'no message'}"
        if not error:
            try:
                got = evidence.read(folder, case, pub.limit, pub.vertical)
            except Unusable as e:
                error = evidence.scrub(str(e), lab.names)
        receipt = {"format": FORMAT, "case": {k: case[k] for k in ("id", "block", "slot", "index", "run", "estimator", "seed", "scenario")}, "arguments": plain(case),
                   "bound_to": bound, "started": began, "process": {k: did[k] for k in ("exit", "wall_s", "cpu_s", "peak_mb")}, "confined": about["confined"],
                   "output": [x for x in (out + "\n" + err).splitlines() if x.strip()][-6:], "explained": explained is not None, "error": error, **got}
        receipt["outcome"], receipt["problems"], _ = weigh(case, pub, receipt)
        return seal(receipt)
    finally:
        lab.peak_mb = max(lab.peak_mb, size_of(lab.out) / 1e6)
        shutil.rmtree(stage, ignore_errors=True)


def sweep(out):
    """Removes what a killed run left in the work folder, which only ever holds unfinished work."""
    left = sorted(p.name for p in (out / "work").iterdir()) if (out / "work").exists() else []
    shutil.rmtree(out / "work", ignore_errors=True)
    for p in [*out.glob(".new-*"), *(out / "receipts").glob(".new-*")]:
        p.unlink()
    for p in out.glob(".source-*"):
        shutil.rmtree(p, ignore_errors=True)
    return left


def run(out, pub, lab, about, workers=2, limit=None, again=(), say=print):
    """Runs every case that has no usable receipt. True if it got to the end of them."""
    journal, bound = Journal(out / "journal.jsonl"), binding(pub, about)
    (out / "receipts").mkdir(exist_ok=True)
    todo = []
    for case in pub.cases:
        state, why, _, _ = look(out, case, pub, bound, journal)
        if state in AGAIN or case["id"] in again:
            todo.append((case, state, why))
    kept, todo = len(pub.cases) - len(todo), todo[:limit]
    if not todo:  # nothing is written, not even to the journal
        say(f"{kept} receipts kept, 0 cases to run.", flush=True)
        return True
    session = f"{now()}-{os.getpid()}"
    journal.add("session", session=session, workers=workers, kept=kept, to_run=len(todo), bound_to=digest(bound), versions=about)
    say(f"{kept} receipts kept, {len(todo)} cases to run.", flush=True)
    line, trouble, count, began = queue.SimpleQueue(), [], collections.Counter(), time.monotonic()
    for x in todo:
        line.put(x)

    def work():
        while not lab.stop.is_set():
            try:
                case, state, why = line.get_nowait()
            except queue.Empty:
                return
            try:
                pub.unchanged()
                check_source(lab.source)
                if size_of(out) / 1e6 + workers * CASE_MB > TOTAL_MB:
                    raise Halted(f"another case could take the folder past {TOTAL_MB} MB")
                if shutil.disk_usage(out).free / 1e9 < FREE_GB:
                    raise Halted(f"less than {FREE_GB} GB of disk is free")
                journal.add("started", session=session, case=case["id"], because=state)
                receipt = fly(case, pub, lab, bound, about)
                if receipt is None:
                    journal.add("stopped", session=session, case=case["id"])
                    return
                path = path_of(out, case)
                if path.exists():  # never thrown away: a changed or stale receipt is evidence too
                    (out / "superseded").mkdir(exist_ok=True)
                    n = 1 + sum(1 for _ in (out / "superseded").glob(path.stem + ".*.json"))
                    os.replace(path, out / "superseded" / f"{path.stem}.{n}.json")
                    journal.add("superseded", session=session, case=case["id"], as_file=f"{path.stem}.{n}.json", because=[state, *why])
                save(path, compact(receipt).encode() + b"\n")
                journal.add("finished", session=session, case=case["id"], outcome=receipt["outcome"], receipt_sha256=receipt["sha256"], wall_s=receipt["process"]["wall_s"])
                count[receipt["outcome"]] += 1
                n = sum(count.values())
                if n % 20 == 0 or receipt["outcome"] != "agrees" or n == len(todo):
                    say(f"{n} of {len(todo)} run in {time.monotonic() - began:.0f} s: {dict(count)}{'' if receipt['outcome'] == 'agrees' else ' <- ' + case['id'] + ': ' + receipt['problems'][0][:200]}", flush=True)
            except Exception as e:  # anything here is the suite's own trouble, never a case's result
                trouble.append(str(e) if isinstance(e, (Halted, Refused)) else f"{type(e).__name__}: {e}")
                lab.stop.set()

    threads = [threading.Thread(target=work) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        while t.is_alive():
            t.join(0.2)  # so that a signal is handled at once
    if not trouble:
        try:
            pub.unchanged()
            if {n: file_sha(p) for n, p in pub.files.items()} != pub.hashes:
                raise Halted("a published file changed while the suite was running")
            check_source(lab.source)
        except (Halted, Refused) as e:
            trouble.append(str(e))
    left = "halted" if trouble else "interrupted" if lab.stop.is_set() else "ended"
    journal.add(left, session=session, ran=sum(count.values()), outcomes=dict(count), wall_s=round(time.monotonic() - began, 1), most_disk_mb=round(lab.peak_mb, 1), **({"why": evidence.scrub(trouble[0], lab.names)} if trouble else {}))
    if trouble:
        say(f"Halted: {trouble[0]}", flush=True)
    elif left == "interrupted":
        say("Interrupted. Run the same command to go on.", flush=True)
    return left == "ended"


# --- adding up

def largest(field, pairs, tol):
    """The largest difference in a field as (difference, share of what is allowed)."""
    best = (0.0, 0.0)
    for was, new in pairs:
        gap = abs(was - new)
        share = gap / allowed(field, was, tol) if field != "latency_s" else (0.0 if gap == 0 else math.inf)
        best = max(best, (gap, share), key=lambda x: x[1])
    return best


def collect(out, pub, about):
    """Everything the report shows, from the receipts and the journal as they are on disk now."""
    journal, bound = Journal(out / "journal.jsonl"), binding(pub, about)
    cases, close_calls, fields = [], [], {k: collections.Counter() for k in FIELDS}
    pairs, flown = collections.defaultdict(list), collections.Counter()
    for case in pub.cases:
        state, why, receipt, table = look(out, case, pub, bound, journal)
        past = [x["outcome"] for x in journal.finished(case)]
        x = {**{k: case[k] for k in ("id", "block", "slot", "index", "estimator", "seed", "scenario", "command")}, "state": state, "why": why if state != "agrees" else [], "attempts": past}
        if receipt:
            x.update(process=receipt["process"], started=receipt["started"], receipt_sha256=receipt["sha256"], evidence=receipt["evidence"], explained=receipt["explained"], output=receipt["output"],
                     flights={k: {n: f[n] for n in ("run", "recorded", "command", "recomputed", "window_s")} for k, f in receipt["flights"].items()}, table=table)
            if receipt["flights"]:
                x["earlier"] = against_earlier(case, pub, receipt)
            for label, states in table.items():
                flown[label] += 1
                for k, s in states.items():
                    fields[k][s] += 1
                    if s in ("agrees", "differs") and k in NUMBERS:
                        f = receipt["flights"][label]
                        a, b = f["recorded"][k], f["command"][k]
                        if a is not None and b is not None:
                            pairs[k].append((a, b))
                            share = largest(k, [(a, b)], pub.tolerance)[1]
                            if share >= NEAR:
                                close_calls.append({"case": case["id"], "flight": label, "field": k, "ledger": a, "command": b, "share_of_allowed": share if math.isfinite(share) else None, "result": s})
        cases.append(x)
    counts = collections.Counter(x["state"] for x in cases)
    walls, cpus = ([x["process"][k] for x in cases if x["state"] in DONE] for k in ("wall_s", "cpu_s"))
    gap = {k: largest(k, v, pub.tolerance) for k, v in pairs.items()}
    return {"format": FORMAT, "kind": "replay-acceptance", "revision": REVISION, "cases": len(cases),
            "sample": {"campaign_runs": pub.manifest.get("target_runs"), "crossed_50_m": sum(r["unsafe"][0] for r in pub.earlier.values()), "stayed_inside": sum(not r["unsafe"][0] for r in pub.earlier.values())}, "counts": {s: counts[s] for s in (*DONE, "did not finish", "stale", "changed", "not run")},
            "complete": all(counts[s] == 0 for s in ("stale", "changed", "not run")), "ok": counts["agrees"] == len(cases),
            "flights": {"checked": sum(flown.values()), "faults": flown["fault"], "controls": flown["control"]}, "tolerance": pub.tolerance,
            "fields": {k: {**{s: fields[k][s] for s in ("agrees", "differs", "absent", "missing", "unseen")}, **({"largest_difference": gap[k][0], "share_of_allowed": gap[k][1] if math.isfinite(gap[k][1]) else None} if k in gap else {})} for k in FIELDS},
            "close_calls": close_calls, "against_published_replay": dict(collections.Counter(x["earlier"] for x in cases if "earlier" in x)),
            "timing": {"cases": len(walls), "wall_s": round(sum(walls), 1), "median_wall_s": statistics.median(walls), "slowest_wall_s": max(walls), "cpu_s": round(sum(cpus), 1), "most_memory_mb": max(x["process"]["peak_mb"] for x in cases if x["state"] in DONE)} if walls else None,
            "versions": about, "bound_to": bound, "journal": {"sessions": [x for x in journal.lines if x["event"] in ("session", "ended", "interrupted", "halted")], "superseded": [x for x in journal.lines if x["event"] == "superseded"], "damaged_lines": journal.damaged}, "results": cases}


def brief(x):
    """What results.json holds: everything but the values of each flight, which are in the receipts."""
    return {**x, "results": [{k: v for k, v in r.items() if k not in ("flights", "table", "output")} for r in x["results"]]}


def told(x):
    """What a report rests on: which receipts, in which state, and the journal."""
    return [[r["id"], r["state"], r.get("receipt_sha256"), r["attempts"]] for r in x["results"]], x["journal"]


def measured(folder, x):
    """near-threshold.json next to the report, if there is one and it is about the very evidence the receipt is about."""
    if not (folder / "near-threshold.json").exists():
        return None
    try:
        n = parse((folder / "near-threshold.json").read_bytes())
        r = next(r for r in x["results"] if r["id"] == n["case"])
        f = r["flights"][n["flight"]]
        same = (n["evidence_receipt_sha256"], n["ledger"], n["command"]) == (r["evidence"]["receipt_sha256"], f["recorded"][n["field"]], f["command"][n["field"]])
    except (ValueError, KeyError, TypeError, StopIteration) as e:
        raise Refused(f"near-threshold.json cannot be used: {type(e).__name__}") from None
    if not same:
        raise Refused("near-threshold.json is about other evidence than the receipt")
    return n


def report(out, pub, about, to=None, fresh=False, say=print):
    """Writes the report. `fresh` means that a run just asked for it: only then may an older one be replaced."""
    import page
    x, to = collect(out, pub, about), to or out
    old = None
    if (out / "results.json").exists() and (out / "report.html").exists():
        try:
            old = parse((out / "results.json").read_bytes())
        except ValueError:
            pass
    if to != out:
        x["near_threshold"] = measured(to, x)
        if old:
            now_ = json.loads(json.dumps(brief(x)))
            x["amends"] = {"report_sha256": file_sha(out / "report.html"), "results_sha256": file_sha(out / "results.json"),
                           "changed": sorted(k for k in old if old[k] != now_.get(k)), "added": sorted(k for k in now_ if k not in old)}
    if not (fresh and to == out and old and told(old) == told(json.loads(json.dumps(brief(x))))):
        new = {"results.json": (json.dumps(brief(x), indent=1, sort_keys=True, allow_nan=False) + "\n").encode(), "report.html": page.render(x).encode()}
        for name, data in new.items():
            if not fresh and (to / name).exists() and (to / name).read_bytes() != data:
                raise Refused(f"{to.name}/{name} is there already and would change; give --to another folder")
        to.mkdir(parents=True, exist_ok=True)
        for name, data in new.items():
            save(to / name, data)
    say(", ".join(f"{n} {s}" for s, n in x["counts"].items() if n or s == "agrees") + f" of {x['cases']}.", flush=True)
    return 0 if x["ok"] else 3 if not x["complete"] else 1


# --- command line

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("step", choices=("run", "status", "report"))
    p.add_argument("--campaign", required=True, type=Path)
    p.add_argument("--atlas", required=True, type=Path)
    p.add_argument("--python", required=True, type=Path, help="a Python that has NumPy")
    p.add_argument("--repo", type=Path, help="a clone that has 7fca21f, if source/ did not come with this program")
    p.add_argument("--out", required=True, type=Path, help="the folder that holds, or will hold, the receipts")
    p.add_argument("--to", type=Path, help="with report: the folder to write to, instead of --out")
    p.add_argument("--workers", type=int, choices=(1, 2), default=2)
    p.add_argument("--limit", type=int, help="run at most this many cases")
    p.add_argument("--again", action="append", default=[], metavar="BLOCK-SLOT-INDEX", help="run a case again even if it has a result")
    a = p.parse_args(argv)
    out = a.out.resolve()
    if a.limit is not None and a.limit < 1:
        p.error("--limit must be at least 1")
    to = a.to.resolve() if a.to else out
    if a.to and a.step != "report":
        p.error("--to goes with report")
    for x in (a.campaign, a.atlas, *([a.repo] if a.repo else [])):
        for name, y in (("--out", out), ("--to", to)):
            if y == x.resolve() or x.resolve() in y.parents or y in x.resolve().parents:
                p.error(f"{name} must not be inside {x.name}, which is only read")
    if to in (out / "receipts", out / "source", out / "superseded", out / "work"):
        p.error("--to must be a folder of its own")
    out.mkdir(parents=True, exist_ok=True)
    # Only resume folders created by this runner. Cleanup removes temporary
    # files after interruptions, so an arbitrary existing directory is unsafe.
    marker = out / ".deadreckon-acceptance"
    if not any(out.iterdir()):
        with marker.open("x") as f:
            f.write("v1")
    if marker.is_symlink() or not marker.is_file() or marker.read_bytes() != b"v1":
        p.error("--out must be empty or an existing deadreckon acceptance workspace")
    if any(child.is_symlink() for child in out.iterdir()):
        p.error("--out cannot contain symlinks")
    with open(out / ".lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("Refused: another run is using this folder.", file=sys.stderr)
            return 2
        try:
            left = sweep(out)
            if left:
                print(f"Removed unfinished work left by a run that was killed: {', '.join(left)}")
            source = pinned(out, a.repo)
            pub = Published(a.campaign, a.atlas, CASES)
            if any(x not in {c["id"] for c in pub.cases} for x in a.again):
                raise Refused("--again names a run that is not published")
            print(f"{len(pub.cases)} published commands match the ledger.", flush=True)
            lab = Lab(out, Path(os.path.abspath(a.python)), pub.campaign, source)
            for s in (signal.SIGINT, signal.SIGTERM):
                signal.signal(s, lambda *_: lab.stop.set())
            about = lab.probe()
            whole = True
            if a.step == "run":
                whole = run(out, pub, lab, about, a.workers, a.limit, a.again)
            elif a.step == "status":
                x = collect(out, pub, about)
                lines = [f"{r['id']}: {r['state']}: {'; '.join(r['why'])}" for r in x["results"] if r["state"] != "agrees"]
                print("\n".join([f"{s}: {n}" for s, n in x["counts"].items()] + lines[:20] + ([f"and {len(lines) - 20} more"] if len(lines) > 20 else [])))
                return 0 if x["ok"] else 3 if not x["complete"] else 1
            return report(out, pub, about, to, a.step == "run") or (0 if whole else 3)  # a halted run never counts as a clean one
        except (Refused, Halted) as e:
            print(f"Refused: {e}", file=sys.stderr)
            return 2
        finally:
            shutil.rmtree(out / "work", ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
