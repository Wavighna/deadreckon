"""Check a format-2 campaign's ledger and summary using only the Python standard library."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path


def encode(row):
    return json.dumps(row, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def verify(base, summary):
    m = json.loads((base / "campaign.json").read_bytes())
    s = json.loads(summary.read_bytes())
    if (m["format"] != 2 or m["state"] != "complete" or not s["complete"] or s["missing_blocks"]
            or m["code_sha256"] != s["code_sha256"] or m["name"] != s["name"]
            or m["kind"] != s["kind"] or s["kind"] != "navigation-only"
            or m["committed_blocks"] != m["target_blocks"] or s["blocks"] != m["committed_blocks"]):
        raise ValueError("campaign not complete or summary mismatch")
    n = m["seeds_per_block"]
    width = n * (1 + m["faults_per_seed"])
    stats = Counter()
    fingerprint = hashlib.sha256()
    with (base / "blocks.jsonl").open("rb") as ledger:
        # Index by block to match the public digest despite arbitrary worker completion order.
        offsets = {}
        while True:
            offset = ledger.tell()
            line = ledger.readline()
            if not line:
                break
            block = json.loads(line)["block"]
            if type(block) is not int or block in offsets or not line.endswith(b"\n"):
                raise ValueError("duplicate, malformed or torn block")
            offsets[block] = offset
        if set(offsets) != set(range(s["blocks"])):
            raise ValueError("ledger coverage mismatch")
        for block in range(s["blocks"]):
            ledger.seek(offsets[block])
            row = json.loads(ledger.readline())
            checksum = row.pop("row_sha256")
            if hashlib.sha256(encode(row)).hexdigest() != checksum:
                raise ValueError(f"block {block} checksum mismatch")
            for k in ("wall_s", "cpu_s"):
                del row[k]
            fingerprint.update(encode(row))
            for k in ("unsafe", "misled", "unsafe_at_s", "vertical_at_s", "replay_sha256"):
                if len(row[k]) != width:
                    raise ValueError(f"block {block} truncated {k}")
            for i, (bad, sure, at, height) in enumerate(zip(row["unsafe"], row["misled"],
                                                           row["unsafe_at_s"], row["vertical_at_s"])):
                if bad != str(int(at is not None)) or sure not in ("0", "1") or sure > bad:
                    raise ValueError(f"block {block} inconsistent outcome")
                stats["runs"] += 1
                stats["unsafe"] += int(bad)
                stats["misled"] += int(sure)
                stats["controls"] += i < n
                stats["unsafe_controls"] += i < n and bad == "1"
                stats["vertical_only"] += height is not None and bad == "0"
                stats["both"] += height is not None and bad == "1"
                if i >= n and row["unsafe"][i % n] == "0" and row["vertical_at_s"][i % n] is None:
                    stats["eligible_faults"] += 1
                    stats["paired_vertical_only"] += height is not None and bad == "0"
    for key in ("runs", "unsafe", "misled", "controls", "unsafe_controls"):
        if stats[key] != s[key]:
            raise ValueError(f"summary mismatch for {key}")
    if fingerprint.hexdigest() != s["blocks_sha256"]:
        raise ValueError("result fingerprint mismatch")
    return dict(stats, blocks_sha256=fingerprint.hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--summary", type=Path, help="trusted published summary for comparison")
    args = parser.parse_args()
    print(json.dumps(verify(args.folder, args.summary or args.folder / "summary.json"), indent=2))
