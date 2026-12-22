"""Join both published replay samples to the v2 navigation ledger. No simulations run.

The v1 file has no slot numbers. Identify each slot by its full scenario within
the seed's block, rejecting ambiguity. This checks measurement hashes and two
flags only. It does not establish v1 ledger completeness or new v2 acceptances.
"""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import sys

# Raw bytes, distinct from the timing-independent blocks_sha256 in each summary.
V1 = "968a4d3453377e6894385e1d399c26e62431ecb318c0b722497a5afb594ad896"
V2 = "4a33dd1bca386ce844d6714816714189c3ac6eb80cf2863f8babb67883a3210d"
LEDGER = "15aa111907faefeec27b68be28d0d3489ae416666f08a5afdb3297025289007e"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def load(path, pin):
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == pin, f"{path}: replay archive checksum mismatch")
    return json.loads(raw)


def index(runs):
    by_block = defaultdict(list)
    for r in runs:
        name, block, i = r["seed"].split("/")
        require(name == "deadreckon-1" and 0 <= int(i) < 25 and 0 <= int(block) < 8000,
                f"invalid seed {r['seed']}")
        by_block[int(block)].append((int(i), r))
    return by_block


def differences(row, i, r, version):
    slots = [s for s, scenario in enumerate(row["scenarios"]) if scenario == r["scenario"]]
    if len(slots) != 1:
        return ["missing or ambiguous scenario"]
    run = slots[0] * 25 + i
    wrong = []
    if r["filter"] != row["filter"]:
        wrong.append("filter")
    if version == "v2" and (r["block"], r["run"]) != (row["block"], run):
        wrong.append("block/run")
    if r["replay_sha256"] != row["replay_sha256"][run]:
        wrong.append("replay_sha256")
    for key in ("unsafe", "misled"):
        flag = row[key][run]
        pair = r[key]
        if (flag not in ("0", "1") or len(pair) != 2
                or any(value is not (flag == "1") for value in pair)):
            wrong.append(key)
    return wrong


def check(v1, v2, lines):
    samples = {"v1": v1, "v2": v2}
    pending = {name: index(sample["runs"]) for name, sample in samples.items()}
    matched = dict.fromkeys(samples, 0)
    errors = []
    digest = hashlib.sha256()
    for raw in lines:
        digest.update(raw)
        row = json.loads(raw)
        block = row["block"]
        for name, remaining in pending.items():
            for i, r in remaining.pop(block, ()):
                wrong = differences(row, i, r, name)
                if wrong:
                    errors.append({"archive": name, "seed": r["seed"], "scenario": r["scenario"], "fields": wrong})
                else:
                    matched[name] += 1
    require(digest.hexdigest() == LEDGER, "v2 blocks.jsonl checksum mismatch")
    require(not any(pending.values()), "sample refers to an absent ledger block")

    def overlap(*keys):
        a, b = ({tuple(r[k] for k in keys) for r in s["runs"]} for s in (v1, v2))
        return len(a & b)

    return {
        "kind": "navigation-only historical replay comparison",
        "scope": "Published replay inputs and horizontal unsafe/misled flags against v2 only. No new runs or acceptances.",
        "samples": {name: {"published": len(s["runs"]), "original_hashes_checked": s["hashes_checked"],
                           "matched_v2_ledger": matched[name]} for name, s in samples.items()},
        "overlap": {"filter_scenario_seed": overlap("filter", "scenario", "seed"),
                    "seeds": overlap("seed"), "measurement_hashes": overlap("replay_sha256")},
        "mismatches": errors,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("v1_replayed", "v2_replayed", "v2_blocks"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args(argv)
    try:
        v1, v2 = load(args.v1_replayed, V1), load(args.v2_replayed, V2)
        with args.v2_blocks.open("rb") as lines:
            report = check(v1, v2, lines)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError) as error:
        print(f"Historical check refused: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True, indent=2))
    return int(bool(report["mismatches"]))


if __name__ == "__main__":
    sys.exit(main())
