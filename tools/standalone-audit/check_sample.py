"""Verify the pinned explorer regression and historical unknowns without installing deadreckon."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
DOCS = HERE.parents[1] / "docs"


def check(root, tests):
    pairs = root / "release-explorer-pairs"
    with ZipFile(DOCS / "data/explorer-pairs.zip") as z:
        z.extractall(pairs)
    page = root / "release-explorer-sample.html"
    shutil.copyfile(DOCS / page.name, page)
    work = root / "standalone-audit"
    work.mkdir()
    for name in ("audit.py", "test_audit.py", "altered.py"):
        shutil.copyfile(HERE / name, work / name)
    for kind, status in (("traced", 3), ("legacy", 4)):
        cmd = [sys.executable, "-I", "-S", "audit.py", str(pairs / kind / "Ungated"),
               str(pairs / kind / "FilterpyEKF"), "--json", kind + ".json", "--markdown", kind + ".md"]
        if kind == "traced":
            cmd += ["--sample", str(page)]
        result = subprocess.run(cmd, cwd=work)
        if result.returncode != status:
            raise SystemExit(f"{kind}: expected audit exit {status}, got {result.returncode}")
        data = json.loads((work / (kind + ".json")).read_text(encoding="utf-8"))
        if kind == "traced":
            expected = json.loads((DOCS / "data/explorer-audit.json").read_text(encoding="utf-8"))
            if data != expected or ((work / "traced.md").read_text(encoding="utf-8")
                                    != (DOCS / "explorer-audit.md").read_text(encoding="utf-8")):
                raise SystemExit("Recomputed sample differs from the published audit")
            altitude = [p for p in data["pairs"] if p["case"] == "altitude:speed=0.5"]
            if len(altitude) != 6:
                raise SystemExit("Expected six altitude pairs")
            for pair in altitude:
                old, new = (pair[side]["up"] for side in ("baseline", "candidate"))
                if not (old["timing_known"] and new["timing_known"] and old["unsafe"] and new["unsafe"]
                        and old["intervals"][0]["recovery"] is not None
                        and new["intervals"][0]["recovery"] is None):
                    raise SystemExit(f"Unexpected recovery outcome for {pair['flight']}")
        elif any(len(data["unknown_changes"][axis]) != 18 for axis in ("across", "up")):
            raise SystemExit("Historical evidence must leave all 18 pairs unknown on both axes")
    if tests:
        subprocess.run([sys.executable, "-X", "utf8", "-S", "-m", "unittest", "test_audit"], cwd=work, check=True)
    print("Published evidence reproduced. The candidate still has three vertical regressions.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tests", action="store_true", help="also test the checker with altered copies")
    with tempfile.TemporaryDirectory() as folder:
        check(Path(folder), parser.parse_args().tests)
