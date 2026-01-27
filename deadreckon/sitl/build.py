"""Reproduce the PX4 SIH build without changing the system Python."""
from __future__ import annotations

import argparse
import os
import platform
from pathlib import Path
import subprocess
import sys

from .px4 import COMMIT, VERSION

MODULES = ("src/modules/mavlink/mavlink", "src/drivers/gps/devices", "src/lib/events/libevents",
           "src/modules/uxrce_dds_client/Micro-XRCE-DDS-Client", "src/lib/heatshrink/heatshrink",
           "src/lib/crypto/monocypher")
TOOLS = ("cmake>=3.27,<4", "ninja", "empy==3.3.4", "setuptools<81", "wheel", "future", "jinja2",
         "jsonschema", "kconfiglib", "lark", "lxml", "numpy", "packaging", "pyros-genmsg",
         "pyserial", "pyyaml", "sympy", "toml", "cerberus", "psutil", "requests", "pkgconfig",
         "pycryptodome", "pygments", "argcomplete", "nunavut", "pymavlink")


def build(root, jobs):
    if platform.system() not in ("Darwin", "Linux") or jobs < 1:
        raise ValueError("build on Linux or macOS with --jobs >= 1")
    root = Path(root).resolve()
    if any(c.isspace() for c in str(root)):
        raise ValueError("PX4 make requires a build path without whitespace")
    root.mkdir(parents=True, exist_ok=True)
    src, env = root / "PX4-Autopilot", root / "tools"
    if not src.exists():
        subprocess.run(["git", "clone", "--depth", "1", "--branch", f"v{VERSION}",
                        "https://github.com/PX4/PX4-Autopilot.git", str(src)], check=True)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=src, text=True).strip()
    dirty = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], cwd=src)
    if revision != COMMIT or dirty:
        raise ValueError("Expected an unmodified pinned PX4 source tree. Choose a new directory.")
    subprocess.run(["git", "submodule", "update", "--init", "--recursive", "--depth", "1",
                    "--jobs", str(jobs), *MODULES], cwd=src, check=True)
    python = env / "bin/python"
    if not python.exists():
        subprocess.run([sys.executable, "-m", "venv", str(env)], check=True)
    subprocess.run([python, "-m", "pip", "install", "-U", "pip"], check=True)
    subprocess.run([python, "-m", "pip", "install", *TOOLS], check=True)
    with (root / "build-deps.txt").open("w") as deps:
        subprocess.run([python, "-m", "pip", "freeze"], stdout=deps, check=True)
    tool_env = {**os.environ, "PATH": str(python.parent) + os.pathsep + os.environ["PATH"],
                "VIRTUAL_ENV": str(env), "PYTHON_EXECUTABLE": str(python)}
    subprocess.run(["make", f"-j{jobs}", "px4_sitl_default"], cwd=src, env=tool_env, check=True)
    return src / "build/px4_sitl_default"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    print(build(args.directory, args.jobs))
