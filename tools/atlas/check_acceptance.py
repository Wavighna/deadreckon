"""Verify a replay acceptance snapshot against the published practice atlas without executing submissions."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import shlex
import sys

PUBLIC = "d894725ed7252f6141e533a68404d5c81600042909ae05dd815c155162d8d47b"
TREE = "49b04ebf230f8c84845a4fa4aa99ca0589028380"  # 7fca21f:deadreckon
EXACT = {"replay_sha256", "unsafe", "misled", "false_alarm", "detection", "latency_s"}
MEASURES = {"nees", "unsafe_at_s", "vertical_at_s", "bound_out_s", "error_out_s",
            "worst_before_m", "worst_during_m", "worst_after_m", "end_m", "at_start_m",
            "at_release_m", "radius_start_m", "radius_release_m", "radius_end_m", "max_vertical_m"}
OUTCOMES = ("none", "detected", "missed", "alarmed_before_onset")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def compare_atlases(public, source):
    # The original handoff and release differ only in human-readable caveats.
    def evidence(a):
        return {k: v for k, v in a.items() if k not in ("notes", "not_checked")}
    require(encode(evidence(public)) == encode(evidence(source)), "atlas evidence changed")


def check_flight(flight, row, run):
    require(flight["run"] == run and flight["samples"] == 2250 and flight["window_agrees"] is True,
            "wrong flight or incomplete samples")
    for key in EXACT | MEASURES:
        expected = row[key][run]
        if key in ("unsafe", "misled", "false_alarm"):
            expected = expected == "1"
        elif key == "detection":
            expected = OUTCOMES[int(expected)]
        require(encode(flight["recorded"][key]) == encode(expected), f"ledger mismatch for {key}")
        for origin in ("command", "recomputed"):
            value = flight[origin][key]
            if key in EXACT or expected is None:
                ok = encode(value) == encode(expected)
            else:
                floor = 1e-6 if key == "nees" else 0.5
                tolerance = 0.2 + 1e-9 if key.endswith("_s") else max(floor, abs(expected) * 0.001)
                ok = (type(value) in (float, int) and math.isfinite(value)
                      and abs(value - expected) <= tolerance)
            require(ok, f"{origin} mismatch for {key}")


def check_receipt(r, entry, row, finish, bindings):
    checksum = sha(encode({k: v for k, v in r.items() if k != "sha256"}))
    require(checksum == r["sha256"] == finish["receipt_sha256"], "receipt or journal hash mismatch")
    require(r["format"] == 1 and r["outcome"] == finish["outcome"] == "agrees"
            and r["process"]["exit"] == 0 and r["error"] is None and r["problems"] == [],
            "unsuccessful replay")
    require(all(r["bound_to"][k] == v for k, v in bindings.items()), "different inputs or revision")
    b, slot, i = (entry[k] for k in ("block", "slot", "index"))
    name = f"{b}-{slot}-{i}"
    case = {k: entry[k] for k in ("block", "slot", "index", "estimator", "seed", "scenario")}
    case.update(id=name, run=slot * 25 + i)
    require(encode(r["case"]) == encode(case) and finish["case"] == name
            and r["arguments"] == shlex.split(entry["command"]), "case or command mismatch")
    flights = {"control": i}
    if slot:
        flights["fault"] = case["run"]
    require(set(r["flights"]) == set(flights), "missing or extra control or fault")
    for role, run in flights.items():
        check_flight(r["flights"][role], row, run)


def completed(journal, entries):
    # A replacement attempt immediately invalidates the earlier result.
    finished = {}
    for line in journal.splitlines(keepends=True):
        require(line.endswith(b"\n"), "incomplete journal line")
        event = json.loads(line)
        kind = event["event"]
        if kind in ("started", "superseded", "stopped", "finished"):
            name = event["case"]
            require(name in entries, "unknown case ID")
            if kind == "finished":
                require(name not in finished, "duplicate finish")
                finished[name] = event
            else:
                finished.pop(name, None)
        else:
            require(kind in ("session", "interrupted", "halted", "ended"),
                    "unexpected journal event")
    return finished


def audit(public_path, source_path, ledger, folder):
    data = public_path.read_bytes()
    require(sha(data) == PUBLIC, "expected the published practice atlas.json")
    public = json.loads(data)
    source = source_path.read_bytes()
    compare_atlases(public, json.loads(source))
    bindings = {k + " SHA-256": v for k, v in public["inputs"].items()}
    bindings.update({"atlas.json SHA-256": sha(source), "deadreckon tree": TREE})
    # Snapshot completed events first. In-flight commands never contribute a pass.
    entries = {f"{x['block']}-{x['slot']}-{x['index']}": x for x in public["replays"]}
    require(len(entries) == 400, "unexpected case count")
    finished = completed((folder / "journal.jsonl").read_bytes(), entries)
    wanted = {entries[name]["block"] for name in finished}
    rows, h = {}, hashlib.sha256()
    with ledger.open("rb") as stream:
        for line in stream:
            h.update(line)
            row = json.loads(line)
            if row["block"] in wanted:
                rows[row["block"]] = row
    require(h.hexdigest() == public["inputs"]["blocks.jsonl"], "ledger digest mismatch")
    for name, event in finished.items():
        entry = entries[name]
        file = "{block:04d}-{slot}-{index:02d}.json".format(**entry)
        receipt = json.loads((folder / "receipts" / file).read_bytes())
        require(receipt["said"]["code_sha256"] == public["code_sha256"], "code mismatch")
        try:
            check_receipt(receipt, entry, rows[entry["block"]], event, bindings)
        except ValueError as exc:
            raise ValueError(f"{name}: {exc}") from exc
    faults = sum(bool(entries[name]["slot"]) for name in finished)
    return {"verified": len(finished), "expected": len(entries),
            "sampled_controls": len(finished) - faults, "sampled_faults": faults,
            "additional_control_checks": faults, "unobservable": ["mean_nis", "nis_epochs"],
            "pending": sorted(entries.keys() - finished.keys()), "source_atlas_sha256": sha(source),
            "published_atlas_sha256": PUBLIC}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("published_atlas", "source_atlas", "ledger", "acceptance"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    try:
        result = audit(args.published_atlas, args.source_atlas, args.ledger, args.acceptance)
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        sys.exit(f"Invalid acceptance evidence: {exc}")
    print(json.dumps(result, indent=2))
    sys.exit(4 if result["pending"] else 0)
