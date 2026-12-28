"""Gets ArduPilot's simulator: the official prebuilt binary on Linux x86-64, a source build elsewhere.

Both come from the same pinned commit, so every user flies the same autopilot.
"""
from __future__ import annotations

import hashlib
import os
import platform
import shutil
import stat
import subprocess
import sys
import urllib.request
from pathlib import Path

VERSION = "4.7.3"
COMMIT = "d9c5097c3d8333435712ffed86bca8ce00c4bb46"
REPO = "https://github.com/ArduPilot/ardupilot.git"
LINUX = {  # official builds, checked against these hashes
    "plane": ("https://firmware.ardupilot.org/Plane/stable-4.7.3/SITL_x86_64_linux_gnu/arduplane", "aac82da9b48daab10e72f46cd5d963f03ae8f488dd77a9fdc2efa41a18623785"),
    "copter": ("https://firmware.ardupilot.org/Copter/stable-4.7.3/SITL_x86_64_linux_gnu/arducopter", "37e8502e9dd7ed19f4e825c37e2992f4128d41f1cc92837c1dc07a172b62cb1e"),
}
SUBMODULES = ["modules/waf", "modules/mavlink", "modules/DroneCAN/DSDL", "modules/DroneCAN/dronecan_dsdlc",
              "modules/DroneCAN/libcanard", "modules/DroneCAN/pydronecan", "modules/littlefs", "modules/lwip",
              "modules/gtest", "modules/gbenchmark", "modules/Micro-XRCE-DDS-Client", "modules/Micro-CDR"]
BUILD_DEPS = ["empy==3.3.4", "pexpect", "future", "setuptools<81", "dronecan", "lxml", "packaging"]


class InstallFailed(RuntimeError):
    pass


def cache_root() -> Path:
    return Path(os.environ.get("DEADRECKON_CACHE") or os.path.join(
        os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "deadreckon"))


def cache() -> Path:
    return cache_root() / f"ardupilot-{VERSION}"


def sha256(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def binary(vehicle: str, say=print, source=None) -> Path:
    """The simulator for a vehicle, fetched or built the first time."""
    if source:
        raise InstallFailed("for your own ArduPilot, build its SITL binary and pass it with --binary")
    name = {"plane": "arduplane", "copter": "arducopter"}[vehicle]
    path = cache() / name
    if path.exists():
        return path
    system, machine = platform.system(), platform.machine().lower()
    path.parent.mkdir(parents=True, exist_ok=True)
    if system == "Linux" and machine in ("x86_64", "amd64"):
        _download(*LINUX[vehicle], path, say)
    elif system in ("Linux", "Darwin"):
        _build(vehicle, name, path, say)
    else:
        raise InstallFailed("ArduPilot's simulator needs Linux or macOS. On Windows, run deadreckon inside WSL.")
    return path


def _download(url, digest, path, say):
    say(f"Downloading ArduPilot {VERSION} from {url}")
    part = path.with_suffix(".part")
    try:
        with urllib.request.urlopen(url, timeout=60) as r, open(part, "wb") as f:
            shutil.copyfileobj(r, f)
    except OSError as e:
        raise InstallFailed(f"download failed: {e}") from None
    if sha256(part) != digest:
        part.unlink()
        raise InstallFailed("the downloaded simulator does not match its expected SHA-256; not using it")
    part.chmod(part.stat().st_mode | stat.S_IXUSR)
    part.replace(path)


def _build(vehicle, name, path, say):
    for tool in ("git", "c++"):
        if not shutil.which(tool):
            hint = "xcode-select --install" if platform.system() == "Darwin" else "sudo apt install git g++"
            raise InstallFailed(f"building ArduPilot needs {tool}; try: {hint}")
    src, log = cache() / "src", cache() / "build.log"
    say(f"Building ArduPilot {VERSION} from source, once. This takes a few minutes and about 2 GB in\n"
        f"  {cache()}\n  Log: {log}")
    env = dict(os.environ)
    if platform.system() == "Darwin":
        # Apple's newer linkers reject a packed struct in ArduPilot unless fixup chains are off.
        env["LDFLAGS"] = (env.get("LDFLAGS", "") + " -Wl,-no_fixup_chains").strip()
    with open(log, "a") as out:
        def run(what, *cmd, cwd=None):
            say(f"  {what}")
            if subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, stdout=out, stderr=out).returncode:
                raise InstallFailed(f"{what} failed; see {log}")

        venv = cache() / "buildenv"
        python = venv / "bin" / "python"
        if not (src / "waf").exists():
            shutil.rmtree(src, ignore_errors=True)
            tag = {"plane": "Plane", "copter": "Copter"}[vehicle]
            run("fetching source", "git", "clone", "--depth", "1", "--branch", f"{tag}-{VERSION}", REPO, src)
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=src, capture_output=True, text=True).stdout.strip()
        if head != COMMIT:
            raise InstallFailed(f"expected ArduPilot commit {COMMIT}, got {head or 'nothing'}")
        run("fetching submodules", "git", "submodule", "update", "--init", "--recursive", "--depth", "1",
            "--jobs", "4", *SUBMODULES, cwd=src)
        if not python.exists():
            run("creating build environment", sys.executable, "-m", "venv", venv)
        run("installing build tools", python, "-m", "pip", "install", "-q", *BUILD_DEPS)
        env["PATH"] = f"{venv / 'bin'}{os.pathsep}{env['PATH']}"
        run("configuring", python, "waf", "configure", "--board", "sitl", cwd=src)
        run("compiling", python, "waf", vehicle, cwd=src)
    built = src / "build" / "sitl" / "bin" / name
    if not built.exists():
        raise InstallFailed(f"the build finished without producing {name}; see {log}")
    shutil.copy2(built, path)
