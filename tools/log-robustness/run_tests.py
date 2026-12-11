#!/usr/bin/env python3
"""Run every test in its own process, a few at a time, and fail unless all of them ran and passed.

    python3 run_tests.py            (python3 -m unittest runs the same tests one after another)
"""
import os
import re
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent


def names(suite):
    return [n for t in suite for n in (names(t) if isinstance(t, unittest.TestSuite) else [t.id()])]


def run(name):
    start = time.time()
    done = subprocess.run([sys.executable, "-B", "-m", "unittest", name], cwd=str(HERE), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    passed = done.returncode == 0 and re.search(r"^Ran 1 test\b", done.stdout, re.M) and done.stdout.rstrip().endswith("OK")
    return name, bool(passed), time.time() - start, done.stdout


def main():
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(HERE))
    found = names(unittest.defaultTestLoader.loadTestsFromNames(["test_robustness", "test_dashboard"]))
    with ThreadPoolExecutor(max(1, min(6, (os.cpu_count() or 2) // 2))) as pool:
        results = list(pool.map(run, found))
    for name, passed, seconds, output in results:
        print(f"{'ok  ' if passed else 'FAIL'} {name} ({seconds:.1f} s)")
        if not passed:
            print(output)
    good = sum(passed for _, passed, _, _ in results)
    print(f"{good} of {len(found)} tests passed.")
    return int(good != len(found) or not found)


if __name__ == "__main__":
    raise SystemExit(main())
