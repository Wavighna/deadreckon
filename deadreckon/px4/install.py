"""Builds PX4's simulator from its pinned release, together with deadreckon's receiver module.

PX4 publishes no simulator binaries, so this compiles one, once. PX4's source is used as released: the
module sits outside it and is added through PX4's own option for external modules.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

from ..ardupilot.install import InstallFailed, cache_root
from .sitl import DATA

COMMITS = {"1.17.0": "d6f12ad1c4f70ad3230afd7d86e971421e02fef4",
           "1.16.2": "54f0455ffcd755534539a7cf33a09a20bf71d29d"}
VERSION = "1.17.0"  # what is tested unless another is asked for
REPO = "https://github.com/PX4/PX4-Autopilot.git"
SUBMODULES = ["src/modules/mavlink/mavlink", "src/lib/events/libevents", "src/lib/heatshrink/heatshrink",
              "src/modules/uxrce_dds_client/Micro-XRCE-DDS-Client", "src/drivers/gps/devices"]
BUILD_DEPS = ["cmake>=3.22,<4", "ninja", "empy==3.3.4", "kconfiglib", "pyros-genmsg", "jinja2", "pyyaml", "jsonschema",
              "numpy", "packaging", "toml", "future", "lxml", "setuptools<81"]


def module_hash() -> str:
    """Fingerprint of our PX4 module, so a changed module is never tested with an old build."""
    h = hashlib.sha256()
    root = Path(str(DATA / "module"))
    for f in sorted(root.rglob("*")):
        if f.is_file() and f.suffix in (".cpp", ".txt"):
            h.update(json.dumps([f.relative_to(root).as_posix(), f.read_text(encoding="utf-8")]).encode())
    return h.hexdigest()


def cache(version=VERSION) -> Path:
    return cache_root() / f"px4-{version}"


def binary(vehicle: str = "copter", say=print, source=None, version=VERSION) -> Path:
    """The simulator, built the first time. One binary flies every vehicle. `source` is your own PX4 tree."""
    if platform.system() not in ("Linux", "Darwin"):
        raise InstallFailed("PX4's simulator needs Linux or macOS. On Windows, run deadreckon inside WSL.")
    if source:
        tag = hashlib.sha256(str(Path(source).resolve()).encode()).hexdigest()[:8]
        out = cache_root() / f"px4-own-{tag}"
        return _build(Path(source).resolve(), out, say)
    if version not in COMMITS:
        raise InstallFailed(f"PX4 {version} is not pinned here; choose from {', '.join(COMMITS)}, or use your own source")
    path = cache(version) / module_hash()[:12] / "bin" / "px4"
    return path if path.exists() else _build(cache(version) / "src", cache(version), say, version)


def _build(src: Path, home: Path, say, version=None) -> Path:
    pinned = version is not None
    for tool in ("git", "c++"):
        if not shutil.which(tool):
            hint = "xcode-select --install" if platform.system() == "Darwin" else "sudo apt install git g++"
            raise InstallFailed(f"building PX4 needs {tool}; try: {hint}")
    home.mkdir(parents=True, exist_ok=True)
    log, venv = home / "build.log", home / "buildenv"
    python, module, build = venv / "bin" / "python", home / "module", home / "build"
    say(f"Building PX4 {version if pinned else 'from ' + str(src)}. This takes a few minutes and about 2 GB in\n"
        f"  {home}\n  Log: {log}")
    env = {**os.environ, "CI": "1"}
    if platform.system() == "Darwin":
        # Newer Apple compilers warn about a construct in PX4, which PX4 then treats as an error.
        env["CXXFLAGS"] = (env.get("CXXFLAGS", "") + " -Wno-error=vla-cxx-extension -Wno-error=unknown-warning-option").strip()
    with open(log, "a") as out:
        def run(what, *cmd, cwd=None):
            say(f"  {what}")
            if subprocess.run([str(c) for c in cmd], cwd=cwd, env=env, stdout=out, stderr=out, stdin=subprocess.DEVNULL).returncode:
                raise InstallFailed(f"{what} failed; see {log}")

        if pinned:
            if not (src / "CMakeLists.txt").exists():
                shutil.rmtree(src, ignore_errors=True)
                run("fetching source", "git", "clone", "--depth", "1", "--branch", f"v{version}", REPO, src)
            head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=src, capture_output=True, text=True).stdout.strip()
            if head != COMMITS[version]:
                raise InstallFailed(f"expected PX4 commit {COMMITS[version]}, got {head or 'nothing'}")
            run("fetching submodules", "git", "submodule", "update", "--init", "--recursive", "--depth", "1",
                "--jobs", "4", *SUBMODULES, cwd=src)
        elif not (src / "ROMFS" / "px4fmu_common" / "init.d-posix" / "rcS").exists():
            raise InstallFailed(f"{src} is not a PX4-Autopilot source tree")
        if not python.exists():
            run("creating build environment", sys.executable, "-m", "venv", venv)
        run("installing build tools", python, "-m", "pip", "install", "-q", *BUILD_DEPS)
        shutil.rmtree(module, ignore_errors=True)
        shutil.copytree(str(DATA / "module"), module, ignore=shutil.ignore_patterns("__pycache__"))
        env["PATH"] = f"{venv / 'bin'}{os.pathsep}{env['PATH']}"
        run("configuring", "cmake", "-S", src, "-B", build, "-G", "Ninja", "-DCONFIG=px4_sitl_default",
            f"-DEXTERNAL_MODULES_LOCATION={module}", f"-DPYTHON_EXECUTABLE={python}", f"-DPython3_EXECUTABLE={python}")
        run("compiling", "ninja", "-C", build, "px4")
    if not (build / "bin" / "px4").exists() or not (build / "etc" / "init.d-posix" / "rcS").exists():
        raise InstallFailed(f"the build finished without producing PX4; see {log}")
    if not pinned:
        return build / "bin" / "px4"
    done, part = home / module_hash()[:12], home / "part"
    shutil.rmtree(part, ignore_errors=True)
    shutil.copytree(build / "bin", part / "bin", symlinks=True)
    shutil.copytree(build / "etc", part / "etc")
    shutil.rmtree(done, ignore_errors=True)
    part.rename(done)
    return done / "bin" / "px4"
