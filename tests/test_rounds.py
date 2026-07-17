"""Rounds. Two layers:

- Everywhere: the real CLI, scorer, worker and wire format, with a stand-in `docker` program that runs
  the worker as a plain process. It tests our side of the contract, not isolation.
- DEADRECKON_DOCKER=1: real containers and entries that misbehave on purpose. Needs the image from
  Dockerfile.rounds (DEADRECKON_ROUNDS_IMAGE, default deadreckon-rounds). Then a missing Docker is a
  failure, not a skip.
"""
import copy
import hashlib
import io
import json
import os
import shlex
import stat
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from deadreckon.bench.seal import EstimatorFailed, drive
from deadreckon.env import simulate
from deadreckon.rounds import audit, sandbox, worker
from deadreckon.rounds.__main__ import main

ROOT = Path(__file__).parents[1]
EXAMPLE = ROOT / "examples" / "my_estimator.py"
IMAGE = "sha256:" + "a" * 64
REAL_IMAGE = os.environ.get("DEADRECKON_ROUNDS_IMAGE", "deadreckon-rounds")
posix = pytest.mark.skipif(os.name != "posix", reason="rounds are run from Linux or macOS")
container = pytest.mark.skipif(os.environ.get("DEADRECKON_DOCKER") != "1", reason="set DEADRECKON_DOCKER=1")

STAND_IN = '''
import json, os, subprocess, sys
here, args = os.path.dirname(os.path.abspath(__file__)), sys.argv[1:]
with open(os.path.join(here, "calls"), "a") as f:
    f.write(json.dumps(args) + "\\n")
if args[0] == "info":
    print(open(os.path.join(here, "info")).read())
elif args[0] == "image":
    print("IMAGE")
elif args[0] == "run":
    if os.path.exists(os.path.join(here, "broken")):
        sys.exit("cannot start")
    src = args[args.index("--mount") + 1].split("src=")[1].split(",")[0]
    os.execv(sys.executable, [sys.executable, "-c",
             "import sys; from deadreckon.rounds.worker import main; main(sys.argv[1])", src])
'''.replace("IMAGE", IMAGE)
CAPABLE = {"OSType": "linux", "MemoryLimit": True, "SwapLimit": True, "CpuCfsQuota": True, "PidsLimit": True,
           "SecurityOptions": ["name=seccomp,profile=builtin"]}


def install_stand_in(d):
    d.mkdir()
    (d / "stand_in.py").write_text(STAND_IN)
    (d / "info").write_text(json.dumps(CAPABLE))
    (d / "docker").write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(d / "stand_in.py"))} "$@"\n')
    (d / "docker").chmod(0o755)
    return d


@pytest.fixture
def fake(tmp_path, monkeypatch):
    d = install_stand_in(tmp_path / "bin")
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("PYTHONPATH", str(ROOT))
    return d


def entry(tmp_path, body, name="entry.py"):
    """An estimator file whose class Bad misbehaves in its constructor, after the example's code."""
    path = tmp_path / name
    path.write_text(EXAMPLE.read_text() + "\n\nclass Bad(ConstantVelocity):\n    def __init__(self):\n"
                    + "".join(f"        {line}\n" for line in body.strip().splitlines()))
    return path


def dirs(tmp_path):
    return ["--admin", str(tmp_path / "admin"), "--public", str(tmp_path / "public")]


def log(threat="slow_drift"):
    return simulate(threat, ("rounds-test",))[0][0]


# --- a whole round, and what happens when someone edits it -------------------------------------------

@pytest.fixture(scope="module")
def finished(tmp_path_factory):
    """Created, run, revealed through the CLI. One honest entry, one that crashes."""
    if os.name != "posix":
        pytest.skip("rounds are run from Linux or macOS")
    tmp = tmp_path_factory.mktemp("round")
    bad = entry(tmp, "raise RuntimeError('boom \\x1b[31m')")
    with pytest.MonkeyPatch.context() as mp:
        fake = install_stand_in(tmp / "bin")
        mp.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
        mp.setenv("PYTHONPATH", str(ROOT))
        assert main(["create", *dirs(tmp), "--flights", "2"]) == 0
        assert main(["run", *dirs(tmp), "--entry", f"example={EXAMPLE}:ConstantVelocity",
                     "--entry", f"crasher={bad}:Bad"]) == 0
        before = {p.name: p.read_text() for p in (tmp / "public").rglob("*") if p.is_file()}
        assert main(["reveal", *dirs(tmp), "--include-sources"]) == 0
    return tmp, before, json.loads((tmp / "public" / "bundle.json").read_text())


def published(finished):
    _, before, _ = finished
    return (json.loads(before["round.json"])["commitment"], audit.digest(json.loads(before["entries.json"])),
            {n[:-7]: text.split()[0] for n, text in before.items() if n.endswith(".sha256")})


def test_round_scores_and_verifies(finished, capsys):
    tmp, _, bundle = finished
    commitment, entries, receipts = published(finished)
    argv = ["verify", str(tmp / "public" / "bundle.json"), "--commitment", commitment, "--entries-sha256", entries]
    assert main(argv + [x for n, d in receipts.items() for x in ("--receipt", f"{n}={d}")]) == 0
    out = capsys.readouterr().out
    assert "verified" in out and "not checked" not in out and "void: crasher" in out
    scored, void = bundle["receipts"]["example"], bundle["receipts"]["crasher"]
    assert scored["report"]["runs"] == 2 and 0 < scored["report"]["score"] < 100
    assert void["status"] == "void" and "boom" in void["reason"] and "\x1b" not in void["reason"]


def test_nothing_secret_is_public_or_reaches_docker_before_the_reveal(finished):
    tmp, before, bundle = finished
    calls = (tmp / "bin" / "calls").read_text()
    for seed in bundle["seeds"]:
        assert len(seed) == 64 and seed not in calls and not any(seed in text for text in before.values())
    assert bundle["receipts"]["example"]["request"]["runs"][0]["replay_sha256"] not in "".join(before.values())
    assert "slow_drift" not in calls and "example" not in calls and str(tmp) not in calls
    assert stat.S_IMODE((tmp / "admin").stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp / "admin" / "secret.json").stat().st_mode) == 0o600


def _score_edit(b):
    b["receipts"]["example"]["report"]["score"] += 1


def _trail_edit(b):
    b["receipts"]["example"]["request"]["runs"][0]["p"][10][0] += 500


def _relabel(b):
    b["receipts"]["example"]["request"]["seeds"] = ["7", "8"]


@pytest.mark.parametrize("edit, message", [
    (lambda b: b["seeds"].__setitem__(0, "0" * 64), "do not match the commitment"),
    (lambda b: b["seeds"].reverse(), "do not match the commitment"),
    (lambda b: b["config"].update(threat="open_sky"), "do not match the commitment"),
    (lambda b: b["config"]["limits"].update(memory_mb=9999), "do not match the commitment"),
    (_score_edit, "not what the scorer gives"),
    (_trail_edit, "not what the scorer gives"),
    (_relabel, "not for this round"),
    (lambda b: b["receipts"]["example"]["request"]["runs"][0].update(replay_sha256="0" * 64), "hash mismatch"),
    (lambda b: b["receipts"].pop("crasher"), "do not match up"),
    (lambda b: b["receipts"]["crasher"].update(report={"score": 100}), "void entry"),
    (lambda b: b["receipts"]["example"].update(source_sha256="0" * 64), "another round or entry"),
    (lambda b: b["sources"].update(example="pass"), "source does not match"),
    (lambda b: b.pop("receipts"), "malformed"),
])
def test_altered_bundles_are_refused_without_any_published_digest(finished, edit, message):
    bundle = copy.deepcopy(finished[2])
    edit(bundle)
    with pytest.raises(audit.VerifyError, match=message):
        audit.verify(bundle, published(finished)[0])


def test_consistent_forgeries_need_the_published_digests(finished):
    """Rewriting results so that everything agrees is possible; it is caught by what was announced."""
    commitment, entries, receipts = published(finished)
    reason = copy.deepcopy(finished[2])
    reason["receipts"]["crasher"]["reason"] = "flight 1: ran past 600 s"
    audit.verify(reason, commitment)
    with pytest.raises(audit.VerifyError, match="crasher: the receipt was altered"):
        audit.verify(reason, commitment, entries, receipts)

    dropped = copy.deepcopy(finished[2])
    dropped["entries"] = [e for e in dropped["entries"] if e["name"] != "crasher"]
    for part in ("receipts", "sources"):
        del dropped[part]["crasher"]
    audit.verify(dropped, commitment)
    with pytest.raises(audit.VerifyError, match="locked before the first flight"):
        audit.verify(dropped, commitment, entries)

    other = copy.deepcopy(finished[2])  # a whole different round, consistent with itself
    other["seeds"] = ["1" * 64, "2" * 64]
    other["commitment"] = audit.commitment_of(other["config"], other["seeds"])
    with pytest.raises(audit.VerifyError, match="not the round that was announced"):
        audit.verify(other, commitment)


def test_other_scoring_code_is_refused(finished, monkeypatch):
    monkeypatch.setattr(audit, "scoring_sha256", lambda: "0" * 64)
    with pytest.raises(audit.VerifyError, match="check out the version"):
        audit.verify(finished[2], published(finished)[0])


# --- the operator's rules ----------------------------------------------------------------------------

@posix
def test_directories_are_separate_and_never_reused(tmp_path):
    make = lambda a, p: audit.create(tmp_path / a, tmp_path / p, "open_sky", 1, IMAGE, sandbox.LIMITS)
    for a, p in (("x", "x"), ("x", "x/public"), ("x/admin", "x")):
        with pytest.raises(audit.RoundError, match="separate"):
            make(a, p)
    assert make("a", "p") != make("a2", "p2")  # fresh seeds every time
    with pytest.raises(audit.RoundError, match="already exists"):
        make("a", "p3")


@posix
def test_edited_admin_seeds_and_open_permissions_stop_the_round(tmp_path):
    audit.create(tmp_path / "admin", tmp_path / "public", "open_sky", 1, IMAGE, sandbox.LIMITS)
    (tmp_path / "admin").chmod(0o755)
    with pytest.raises(audit.RoundError, match="open to other users"):
        audit.run(tmp_path / "admin", tmp_path / "public")
    (tmp_path / "admin").chmod(0o700)
    secret = json.loads((tmp_path / "admin" / "secret.json").read_text())
    secret["seeds"][0] = "0" * 64
    (tmp_path / "admin" / "secret.json").write_text(json.dumps(secret))
    with pytest.raises(audit.RoundError, match="does not match"):
        audit.run(tmp_path / "admin", tmp_path / "public")


@posix
def test_infrastructure_failure_leaves_no_receipt_and_entries_stay_locked(tmp_path, fake, capsys):
    assert main(["create", *dirs(tmp_path), "--flights", "1", "--threat", "open_sky"]) == 0
    (fake / "broken").touch()
    first = ["run", *dirs(tmp_path), "--entry", f"example={EXAMPLE}:ConstantVelocity"]
    assert main(first) == 1
    assert "did not start: cannot start" in capsys.readouterr().err
    assert not list((tmp_path / "admin" / "receipts").iterdir())
    assert main(["reveal", *dirs(tmp_path)]) == 1 and not (tmp_path / "public" / "bundle.json").exists()
    (fake / "broken").unlink()
    assert main(first) == 1 and "already locked" in capsys.readouterr().err
    assert main(["run", *dirs(tmp_path)]) == 0
    assert (tmp_path / "public" / "receipts" / "example.sha256").exists()


@pytest.mark.parametrize("installed", [False, True], ids=["missing-client", "offline-daemon"])
def test_no_docker_means_no_round(tmp_path, monkeypatch, capsys, installed):
    def unavailable(command, **kwargs):
        assert command[:2] == ["docker", "info"]
        if not installed:
            raise FileNotFoundError("docker")
        return subprocess.CompletedProcess(command, 1, b"", b"daemon unavailable")

    monkeypatch.setattr(sandbox.subprocess, "run", unavailable)
    assert main(["create", *dirs(tmp_path)]) == 1
    expected = "docker info failed: daemon unavailable" if installed else "Docker is required"
    assert expected in capsys.readouterr().err
    assert not (tmp_path / "admin").exists()


@posix
@pytest.mark.parametrize("change, message", [({"PidsLimit": False}, "PidsLimit"), ({"SwapLimit": None}, "SwapLimit"),
                                             ({"SecurityOptions": []}, "seccomp"),
                                             ({"SecurityOptions": ["name=seccomp,profile=unconfined"]}, "seccomp")])
def test_a_host_that_cannot_enforce_a_limit_is_refused(fake, change, message):
    sandbox.check_host()
    (fake / "info").write_text(json.dumps({**CAPABLE, **change}))
    with pytest.raises(sandbox.SandboxError, match=message):
        sandbox.check_host()


# --- the wire ----------------------------------------------------------------------------------------

@posix
def test_worker_gives_the_same_trail_as_bench(fake):
    source = b"from deadreckon.nav import MonitoredEKF\n"
    ours = sandbox.fly(IMAGE, source, "MonitoredEKF", log(), sandbox.LIMITS)
    theirs = drive("monitored_ekf", log())
    for a, b in zip((ours.t, ours.p, ours.q, ours.P, ours.flags), (theirs.t, theirs.p, theirs.q, theirs.P, theirs.flags)):
        np.testing.assert_array_equal(a, b)


@pytest.mark.parametrize("threat", ["slow_drift", "gps_loss"])
def test_measurements_survive_the_wire_exactly(threat):
    for i, m in enumerate(log(threat)):
        if i > 9000:
            break
        back = worker.decode(worker.encode(m))
        assert type(back) is type(m)
        for field in m.__dataclass_fields__:
            a, b = np.asarray(getattr(m, field)), np.asarray(getattr(back, field))
            assert a.shape == b.shape and a.dtype.kind == b.dtype.kind and (a == b).all()


def answer(p=0.0, P=1.0, flags=0.0):
    return worker.ANSWER + worker.SOLUTION.pack(p, 0, 0, 1, 0, 0, 0, *(np.eye(3) * P).ravel(), flags)


@pytest.mark.parametrize("body, message", [
    (None, "exited"), (b"\x00" * 100, "not a solution"), (answer()[:-8], "not a solution"),
    (b"\x80\x04cos\nsystem\n(S'false'\ntR.", "not a solution"),  # a pickle is just wrong bytes here
    (answer(p=float("nan")), "non-finite"), (answer(P=-1.0), "not positive definite"),
    (answer(flags=0.5), "flags"), (answer(flags=-1.0), "flags")])
def test_bad_answers_void_the_entry(body, message):
    frm = io.BytesIO()
    worker.send(frm, worker.STARTED)
    for _ in range(0 if body is None else 30):
        worker.send(frm, body)
    frm.seek(0)
    with pytest.raises(EstimatorFailed, match=message):
        sandbox.exchange(io.BytesIO(), frm, "X", log())


def test_flags_are_passed_on_at_1_hz():
    k = np.arange(1, 2251)
    trail = audit.sandbox.Trail(k / 5, np.zeros((2250, 3)), np.zeros((2250, 4)), np.zeros((2250, 3, 3)), k)
    run, = audit._request("slow_drift", ["s"], "x", [log()], [trail])["runs"]
    assert len(run["p"]) == 450
    assert run["flags"] == list(range(5, 2251, 5))


def test_oversized_frames_are_refused_before_they_are_read():
    stream = io.BytesIO(b"\xff\xff\xff\x7f" + b"x" * 100)
    with pytest.raises(ValueError, match="the limit"):
        worker.receive(stream, worker.MAX_ANSWER)
    assert stream.tell() == 4


@posix
def test_a_hung_entry_is_stopped_and_removed(tmp_path, fake):
    source = entry(tmp_path, "while True: pass").read_bytes()
    with pytest.raises(EstimatorFailed, match="ran past 3 s"):
        sandbox.fly(IMAGE, source, "Bad", log(), {**sandbox.LIMITS, "flight_seconds": 3})
    calls = [json.loads(line) for line in (fake / "calls").read_text().splitlines()]
    name = next(c for c in calls if c[0] == "run")[3]
    assert ["rm", "--force", "--volumes", name] in calls


# --- real containers ---------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def image():
    sandbox.check_host()
    return sandbox.resolve_image(REAL_IMAGE)


def fly_bad(tmp_path, image, body, **limits):
    source = entry(tmp_path, body).read_bytes()
    try:
        return sandbox.fly(image, source, "Bad", log(), {**sandbox.LIMITS, "flight_seconds": 60, **limits})
    finally:
        assert not sandbox.docker("ps", "-aq", "--filter", f"label={sandbox.LABEL}"), "container left behind"


PROBE = '''
import errno, glob, os, socket, sys
bad = []
def denied(what, call, *errnos):
    try:
        call()
        bad.append(what + " allowed")
    except OSError as e:
        if errnos and e.errno not in errnos:
            bad.append(what + " gave " + str(e))
for path in ("/x", "/tmp/x", "/dev/shm/x", "/dev/x", "/var/tmp/x", "/entry/x", "/entry/estimator.py"):
    denied("write " + path, lambda: open(path, "ab"))
denied("read canary", lambda: open(CANARY).read(), errno.ENOENT)
denied("list canary folder", lambda: os.listdir(os.path.dirname(CANARY)), errno.ENOENT)
denied("read shadow", lambda: open("/etc/shadow").read(), errno.EACCES)
denied("network", lambda: socket.create_connection(("192.0.2.1", 80), 5), errno.ENETUNREACH)
denied("setuid", lambda: os.setuid(0), errno.EPERM)
denied("chroot", lambda: os.chroot("/"), errno.EPERM)
if len(open("/proc/net/route").readlines()) > 1: bad.append("network routes")
if os.path.exists("/var/run/docker.sock"): bad.append("docker socket")
if 0 in os.getresuid() + os.getresgid(): bad.append("root")
status = dict(l.split(":", 1) for l in open("/proc/self/status"))
for key in ("CapEff", "CapPrm", "CapBnd", "CapInh", "CapAmb"):
    if int(status[key], 16): bad.append(key)
if int(status["NoNewPrivs"]) != 1: bad.append("NoNewPrivs")
if int(status["Seccomp"]) != 2: bad.append("Seccomp")
seen = " ".join(sys.argv) + open("/proc/1/cmdline").read() + str(dict(os.environ)) + open("/proc/self/mountinfo").read()
for word in ("rounds-test", "slow_drift", "pytest"):
    if word in seen: bad.append("leaked " + word)
for name in ("env", "truth", "sensors", "threats", "score"):
    if glob.glob("/usr/local/lib/python3*/site-packages/deadreckon/" + name): bad.append(name + " in image")
raise RuntimeError("probe found " + repr(bad))
'''


@container
def test_container_denies_files_network_and_privilege(tmp_path, image):
    canary = tmp_path / "canary"
    canary.write_text("host secret")
    with pytest.raises(EstimatorFailed) as e:
        fly_bad(tmp_path, image, f"CANARY = {str(canary)!r}\n{PROBE.strip()}")
    assert "probe found []" in str(e.value)
    assert canary.read_text() == "host secret"


@container
@pytest.mark.parametrize("body, limits, message", [
    ("while True: pass", {"flight_seconds": 10}, "ran past 10 s"),
    ("import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\ntime.sleep(1e6)", {"flight_seconds": 10}, "ran past"),
    ("hog = []\nwhile True: hog.append(b'x' * (1 << 24))", {"memory_mb": 128}, "exited or was killed"),
    ("import os\nfor fd in range(3, 20):\n    try: os.write(fd, b'\\xff' * 4096)\n    except OSError: pass", {}, "bad answer"),
    ("import os\nos._exit(125)", {}, "exited or was killed"),
])
def test_container_stops_runaways(tmp_path, image, body, limits, message):
    with pytest.raises(EstimatorFailed, match=message):
        fly_bad(tmp_path, image, body, **limits)


@container
def test_container_bounds_processes(tmp_path, image):
    body = """
import os, time
n = 0
try:
    while n < 500:
        if os.fork() == 0: time.sleep(1e6)
        n += 1
except OSError: pass
raise RuntimeError("forked fewer than 32: " + str(n < 32))
"""
    with pytest.raises(EstimatorFailed, match="forked fewer than 32: True"):
        fly_bad(tmp_path, image, body, pids=32)


@container
def test_container_round_end_to_end(tmp_path, image):
    ekf = tmp_path / "ekf.py"
    ekf.write_text("from deadreckon.nav import MonitoredEKF\n")
    assert main(["create", *dirs(tmp_path), "--flights", "2", "--image", REAL_IMAGE]) == 0
    assert main(["run", *dirs(tmp_path), "--entry", f"ekf={ekf}:MonitoredEKF",
                 "--entry", f"example={EXAMPLE}:ConstantVelocity"]) == 0
    assert main(["reveal", *dirs(tmp_path)]) == 0
    commitment = json.loads((tmp_path / "public" / "round.json").read_text())["commitment"]
    bundle = tmp_path / "public" / "bundle.json"
    assert all(r["status"] == "scored" for r in json.loads(bundle.read_text())["receipts"].values())
    assert main(["verify", str(bundle), "--commitment", commitment]) == 0


@container
def test_missing_image_fails_closed(tmp_path, image):
    assert main(["create", *dirs(tmp_path), "--image", "deadreckon-no-such-image"]) == 1
    with pytest.raises(sandbox.SandboxError, match="did not start"):
        sandbox.fly("sha256:" + "0" * 64, EXAMPLE.read_bytes(), "ConstantVelocity", log(), sandbox.LIMITS)
