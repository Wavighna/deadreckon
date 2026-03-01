"""Reproduce the four recorded-sensor comparisons without saving positions in a report."""
from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
import urllib.request
import uuid
from pathlib import Path

from deadreckon.bench import real

DATA = Path(__file__).resolve().parents[1] / "docs" / "data"
ORIGIN = "https://review.px4.io/download?log="


def acquire(row, root, download=False):
    uid = str(uuid.UUID(row["log_id"]))
    dest = root / (uid + ".ulg")
    if not dest.exists():
        if not download:
            raise ValueError(f"Missing {dest}. Use --download to fetch the published PX4 recordings.")
        with urllib.request.urlopen(ORIGIN + uid, timeout=120) as response:
            raw = response.read(min(row["bytes"], 70_000_000) + 1)
        if len(raw) != row["bytes"] or hashlib.sha256(raw).hexdigest() != row["sha256"]:
            raise ValueError(f"Content mismatch for {uid}")
        with dest.open("xb") as stream:
            stream.write(raw)
    if dest.stat().st_size != row["bytes"] or hashlib.sha256(dest.read_bytes()).hexdigest() != row["sha256"]:
        raise ValueError(f"Recording changed for {uid}")
    return dest


def differences(actual, expected):
    """Compare findings at published precision, without requiring identical JSON on every CPU."""
    for group in ("real", "simulated"):
        for name, wanted in expected[group].items():
            got = actual[group][name]
            for key in ("windows_per_log", "fixes", "fixes_refused", "already_coasting"):
                if got[key] != wanted[key]:
                    yield f"{group} {name} {key}"
            for region in ("all", "accepted_at_start"):
                ref = wanted if region == "all" else wanted[region]
                fresh = got if region == "all" else got[region]
                if ref["windows"] != fresh["windows"]:
                    yield f"{group} {name} {region} count"
                for second, values in ref["after"].items():
                    for key, value in values.items():
                        tolerance = max(0.05, abs(value) * 1e-3) if key.endswith("_m") else 0.001
                        if abs(fresh["after"][second][key] - value) > tolerance:
                            yield f"{group} {name} {region} {second}s {key}"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, help="directory of original recordings, kept private")
    p.add_argument("--download", action="store_true", help="download missing ULogs from PX4 Flight Review")
    p.add_argument("--out", type=Path, help="write a new summary here")
    a = p.parse_args()
    if not a.cache and not a.download:
        p.error("supply --cache or --download")
    metadata = json.loads((DATA / "flight-sources.json").read_text(encoding="utf-8"))
    ref = json.loads((DATA / "flight-comparison.json").read_text(encoding="utf-8"))
    included = {x["sha256"]: x for x in metadata["logs"] if x["status"] == "included"}
    with tempfile.TemporaryDirectory() as folder:
        root = a.cache or Path(folder)
        root.mkdir(exist_ok=True, parents=True)
        paths = [acquire(included[r["sha256"]], root, a.download) for r in ref["logs"]]
        got = real.compare(paths, seeds=len(ref["simulated_seeds"]))
    print(real.text(got))
    if a.out:
        with a.out.open("x", encoding="utf-8") as f:
            json.dump(got, f, indent=2, allow_nan=False)
            f.write("\n")
    errors = list(differences(got, ref))
    print("\n".join(errors) if errors else "Published summaries matched within tolerance.")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
