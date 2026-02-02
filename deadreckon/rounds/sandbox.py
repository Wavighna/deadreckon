"""Flies one submission through one flight in a fresh, locked-down container.

The host never imports the entry: it hands Docker a private copy to mount and exchanges bounded
frames with it. Two kinds of failure are kept apart. EstimatorFailed is the entry's fault and voids
it. SandboxError is ours: nothing is recorded and the round stops. There is no unsandboxed fallback.
"""
from __future__ import annotations

import json
import re
import secrets
import subprocess
import tempfile
import threading
from pathlib import Path

import numpy as np

from ..bench.seal import SAMPLE_EVERY, EstimatorFailed, Trail, _check
from ..types import Imu
from . import worker

LABEL = "deadreckon.rounds"
LIMITS = {"memory_mb": 512, "cpus": 1.0, "pids": 64, "flight_seconds": 600}
_PROXIES = ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "NO_PROXY", "ALL_PROXY")


class SandboxError(RuntimeError):
    """The sandbox could not be provided. Never the entry's fault."""


def printable(text: str) -> str:
    """Entry-controlled text, made safe for a terminal and a report."""
    return "".join(c if " " <= c <= "~" else " " for c in text).strip()


def docker(*args, timeout=60) -> str:
    try:
        r = subprocess.run(["docker", *args], stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise SandboxError(f"Docker is required and did not respond: {e}") from None
    if r.returncode:
        raise SandboxError(f"docker {args[0]} failed: {printable(r.stderr.decode('utf-8', 'replace'))[:500]}")
    return r.stdout.decode("utf-8", "replace").strip()


def check_host():
    """Docker only warns when the kernel can't enforce a limit, and then runs without it. We refuse."""
    try:
        info = json.loads(docker("info", "--format", "{{json .}}"))
        missing = [k for k in ("MemoryLimit", "SwapLimit", "CpuCfsQuota", "PidsLimit") if info.get(k) is not True]
        if info.get("OSType") != "linux":
            missing.append("Linux containers")
        seccomp = [s for s in info.get("SecurityOptions") or [] if s.startswith("name=seccomp")]
    except (ValueError, AttributeError, TypeError):
        raise SandboxError("could not read `docker info`") from None
    if not seccomp or "unconfined" in seccomp[0]:
        missing.append("a seccomp profile")
    if missing:
        raise SandboxError("this Docker host cannot enforce: " + ", ".join(missing))


def resolve_image(image: str) -> str:
    """The content ID of a local image. Never pulls."""
    found = docker("image", "inspect", "--format", "{{.Id}}", image)
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", found):
        raise SandboxError(f"unexpected image ID for {image}")
    return found


def command(name, image, entry, limits):
    memory = f"{limits['memory_mb']}m"
    return ["docker", "run", "--interactive", "--name", name, "--label", LABEL, "--pull", "never",
            "--network", "none", "--ipc", "none", "--hostname", "sandbox",
            "--read-only", "--user", "65534:65534", "--workdir", "/",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--memory", memory, "--memory-swap", memory, "--cpus", str(limits["cpus"]),
            "--pids-limit", str(limits["pids"]), "--ulimit", "nofile=256:256", "--ulimit", "core=0:0",
            "--log-driver", "none", "--no-healthcheck",
            # The Docker client may otherwise copy the operator's proxy settings into the container.
            *(x for v in _PROXIES for x in ("--env", f"{v}=", "--env", f"{v.lower()}=")),
            "--mount", f"type=bind,src={entry},dst={worker.ENTRY},readonly",
            "--entrypoint", "python", image, "-I", "-B", "-m", "deadreckon.rounds.worker"]


def _remove(name):
    try:
        docker("rm", "--force", "--volumes", name)
    except SandboxError:
        pass  # it may never have been created; what counts is that it is gone
    if docker("ps", "--all", "--quiet", "--filter", f"name=^/?{name}$"):
        raise SandboxError(f"container {name} could not be removed; remove it before going on")


def _reply(stream, want):
    try:
        body = worker.receive(stream, worker.MAX_ANSWER)
    except ValueError as e:
        raise EstimatorFailed(f"bad answer: {e}") from None
    if body is None:
        raise EstimatorFailed("the entry exited or was killed (memory limit?)")
    if body[:1] == worker.ERROR:
        raise EstimatorFailed("estimator raised: " + printable(body[1:].decode("ascii", "replace")))
    if body[:1] != want or len(body) != 1 + (worker.SOLUTION.size if want == worker.ANSWER else 0):
        raise EstimatorFailed("bad answer: not a solution")
    return body[1:]


def _keep(answer, t):
    try:
        p, q, P, _ = _check(answer, t)
    except np.linalg.LinAlgError:
        raise EstimatorFailed(f"t={t:.2f}: unusable covariance") from None
    flags = worker.SOLUTION.unpack(answer)[-1]
    if not (0 <= flags < 2 ** 31 and flags == int(flags)):
        raise EstimatorFailed(f"t={t:.2f}: flags must be a small non-negative integer")
    return t, p, q, P, int(flags)


def exchange(to, frm, cls, log) -> Trail:
    """Lockstep: a measurement is sent only once the previous one is answered. Samples like bench.seal."""
    rows, last, k, dt = [], None, 0, 0.0
    home = log.home
    try:
        worker.send(to, json.dumps({"class": cls, "home": [home.lat, home.lon, home.alt], "t0": 0.0}).encode())
        _reply(frm, worker.STARTED)
        for m in log:
            if isinstance(m, Imu):
                if k and k % SAMPLE_EVERY == 0:
                    rows.append(_keep(last, k * dt))
                k, dt = k + 1, m.dt
            worker.send(to, worker.encode(m))
            last = _reply(frm, worker.ANSWER)
    except (BrokenPipeError, ConnectionResetError):
        raise EstimatorFailed("the entry exited or was killed") from None
    rows.append(_keep(last, k * dt))
    return Trail(*(np.array(c) for c in zip(*rows)))


def fly(image, source: bytes, cls, log, limits) -> Trail:
    if docker("ps", "--all", "--quiet", "--filter", f"label={LABEL}"):
        raise SandboxError("another flight is running, or one was left behind. If none should be running: "
                           f"docker rm -f $(docker ps -aq --filter label={LABEL})")
    name = "deadreckon-" + secrets.token_hex(8)
    # The container can read the mount's host path, so the copy lives somewhere that says nothing.
    with tempfile.TemporaryDirectory(prefix="dr-") as tmp:
        entry = Path(tmp).resolve() / "estimator.py"
        if set(str(entry)) & set(',"\n'):
            raise SandboxError("the temporary directory's path cannot be mounted; set TMPDIR")
        entry.write_bytes(source)
        entry.chmod(0o444)
        try:
            proc = subprocess.Popen(command(name, image, entry, limits), stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as e:
            raise SandboxError(f"Docker is required: {e}") from None
        noise, expired, ready = bytearray(), threading.Event(), False

        def drain():
            for chunk in iter(lambda: proc.stderr.read1(4096), b""):
                noise.extend(chunk[:max(0, 4096 - len(noise))])

        def expire():
            expired.set()
            proc.kill()  # unblocks our reads and writes; _remove then kills the container itself

        drainer = threading.Thread(target=drain, daemon=True)
        watchdog = threading.Timer(limits["flight_seconds"], expire)
        watchdog.daemon = True
        try:
            drainer.start()
            watchdog.start()
            try:
                ready = worker.receive(proc.stdout, 1) == worker.READY
            except ValueError:
                pass
            if not ready:
                proc.kill()
                drainer.join(5)
                raise SandboxError("the container did not start: " +
                                   (printable(noise.decode("utf-8", "replace"))[:500] or "no output"))
            trail = exchange(proc.stdin, proc.stdout, cls, log)
        except EstimatorFailed:
            if expired.is_set():
                raise EstimatorFailed(f"ran past {limits['flight_seconds']} s") from None
            raise
        finally:
            watchdog.cancel()
            proc.kill()
            proc.wait()
            try:
                _remove(name)
            finally:
                drainer.join(5)
                for stream in (proc.stdin, proc.stdout, proc.stderr):
                    try:
                        stream.close()
                    except OSError:
                        pass
        return trail
