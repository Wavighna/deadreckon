"""Recompute four release comparisons from the archived SITL records, without starting simulators."""
import argparse
import json
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

from deadreckon.bench import gate, gate_autopilot

DOCS = Path(__file__).resolve().parents[1] / "docs"
STACKS = {"arducopter": ("4.6.3", "4.7.3"), "arduplane": ("4.6.3", "4.7.3"),
          "px4-copter": ("1.16.2", "1.17.0"), "px4-plane": ("1.16.2", "1.17.0")}


def check_record(rec, replays, vehicle):
    expected = {(case, str(i)) for case in gate_autopilot.SUITE for i in range(1, 6)}
    if (rec["kind"] != "autopilot" or rec["format"] != 1 or rec["repeats"] != 3 or rec["params"]
            or rec["autopilot_flights"] != 120 or rec["could_not_fly"] != 0
            or rec["limit_m"] != 50 or rec["limit_vertical_m"] != 20
            or not re.fullmatch("[0-9a-f]{64}", rec["source_sha256"])):
        raise ValueError("unexpected recording settings")
    target = SimpleNamespace(vehicle=vehicle)
    for row in rec["flights"]:
        key = row["case"], row["seed"]
        if key not in expected or gate_autopilot.test_hash(target, *key) != row["replay_sha256"]:
            raise ValueError(f"duplicate or mismatched mission {key}")
        expected.remove(key)
        bad = row["repeats_unsafe"]
        if (row["status"] != "flown" or row["repeats"] != 3 or len(row["worst_m_of_each"]) != 3
                or type(bad) is not int or not 0 <= bad <= 3 or row["unsafe"] is not (bad >= 2)):
            raise ValueError(f"inconsistent repeat verdict {key}")
    if expected or set(replays) != {gate.key(r) for r in rec["flights"] if r["unsafe"]}:
        raise ValueError("missing routes or mismatched replay set")


def render(root):
    table = ["| Build | Flights | Breaches | Majority failures | Split votes | Control breaches |",
             "|---|---:|---:|---:|---:|---:|"]
    changes = ["| Release comparison | Matched routes × scenarios | New | Resolved | Inconclusive changes |",
               "|---|---:|---:|---:|---:|"]
    for stack, versions in STACKS.items():
        names = [stack + "-" + v for v in versions]
        records = []
        for name in names:
            rec, replays = gate.load(root / name)
            check_record(rec, replays, "plane" if "plane" in stack else "copter")
            records.append(rec)
            rows = rec["flights"]
            bad = sum(x["repeats_unsafe"] for x in rows)
            controls = sum(x["repeats_unsafe"] for x in rows if x["case"] == "open_sky")
            split = sum(0 < x["repeats_unsafe"] < 3 for x in rows)
            table.append(f"| {rec['label']} | 120 | {bad}/120 | {sum(x['unsafe'] for x in rows)}/40 "
                         f"| {split}/40 | {controls}/15 |")
        if records[0]["source_sha256"] == records[1]["source_sha256"]:
            raise ValueError("expected two distinct builds")
        saved = json.loads((root / "-to-".join(names) / "comparison.json").read_text(encoding="utf-8"))
        fresh = gate.compare(*records)
        for result in (saved, fresh):
            if (result["overall"]["flights"] != 40 or result["not_flown"]
                    or any(result[k]["source_sha256"] != rec["source_sha256"]
                           for k, rec in zip(("baseline", "candidate"), records))):
                raise ValueError("comparison does not cover the recorded builds")
        for key in ("introduced", "fixed", "still_unsafe"):
            if fresh["overall"][key] != saved["overall"][key]:
                raise ValueError(f"{stack}: {key} disagrees with CI")
        if fresh["uncertain"] != saved["uncertain"]:
            raise ValueError(f"{stack}: uncertain verdicts disagree with CI")
        o = fresh["overall"]
        changes.append(f"| {records[0]['label']} → {versions[1]} | 40 | {len(o['introduced'])} "
                       f"| {len(o['fixed'])} | {len(fresh['uncertain'])} |")
    return "\n".join([
        "# Autopilot release comparisons", "",
        "The [benchmark job](https://github.com/Wavighna/deadreckon/actions/runs/52399628036) recorded "
        "960 software-in-the-loop flights on eight builds. These public practice runs are separate from "
        "the estimator campaign and the [hover trials](paired-sitl.md).", "",
        "**Read the counts as recorded outcomes.** Matching a route and scenario identifies the planned mission. "
        "The [comparability audit](../tools/paired-evidence/README.md) blocks all 40 PX4 plane comparisons "
        "because the aircraft started the test window about 417–811 m apart horizontally and 117–118 m apart "
        "vertically. Both builds had a recorded starting position for 22 combinations. The other 18 use at least "
        "one estimate from other tracks on the same route. The three inconclusive changes below describe split "
        "votes, a separate issue from the starting positions.", "",
        *changes, "",
        "A changed majority counts as a regression or resolution only when all repeats agree on both builds. "
        "A split vote can also leave the majority unchanged. Zero confirmed changes does not establish equivalence. "
        "None of the four pairs isolates the effect of the flight code. Simulator versions and default settings "
        "were not archived.",
        "", *table, "",
        "Each build flew five routes across eight scenarios, three repeats per combination. Breaches count individual "
        "flights. Majority failures count combinations with at least two breaches. Control flights are included in the totals.",
        "", "A breach requires horizontal error over 50 m or vertical error over 20 m for one continuous second "
        "during the 150 s test window. Position unavailable is a separate outcome. A lack of recorded error "
        "does not establish that the vehicle stayed on course. Five routes are too few to rank builds. "
        "Vehicle dynamics and sensors differ between simulators.", "",
        "## Reproduce the comparison", "",
        "From an installed checkout, run `python examples/check_sitl_releases.py --check`. "
        "The [archive](data/sitl-releases.zip) includes the eight recordings, representative failure "
        "replays and four original comparisons from commit a02463e. Each mission hash covers the vehicle, "
        "route, home and scenario. It does not cover every sensor sample. This check verifies repeat counts, "
        "majority decisions, pair identities and changed verdicts. It cannot reconstruct missing raw logs "
        "or authenticate the original operator.", "",
        "To fly the tests again, use the [benchmark workflow](../.github/workflows/benchmark.yml) and "
        "compare binary hashes against the recordings. See [simulator limits](autopilots.md).", ""])


def rebuild():
    with tempfile.TemporaryDirectory() as tmp:
        with ZipFile(DOCS / "data/sitl-releases.zip") as z:
            z.extractall(tmp)
        return render(Path(tmp))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    path = DOCS / "sitl-releases.md"
    if parser.parse_args().check:
        if path.read_text(encoding="utf-8") != rebuild():
            raise SystemExit("published results differ")
        print("All four archived comparisons reproduced.")
    else:
        path.write_text(rebuild(), encoding="utf-8")
