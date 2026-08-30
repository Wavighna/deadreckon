"""Check a format-2 campaign's ledger and summary using only the Python standard library."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path


def encode(row):
    return json.dumps(row, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def replay_index(path, summary, width):
    report = json.loads(path.read_bytes())
    blocks = summary["blocks"]
    if any(report[k] != summary[k] for k in ("blocks_sha256", "code_sha256")):
        raise ValueError("replay fingerprint mismatch")
    runs = report["runs"]
    if (not runs or report["disagreed"] != [] or report["agreed"] != len(runs)
            or report["hashes_checked"] != len(runs)
            or report["tolerance_m"] != 0.5 or report["tolerance_relative"] != 0.001):
        raise ValueError("incomplete replay or unexpected tolerance")
    index = {}
    failures = 0
    for item in runs:
        b, r = item["block"], item["run"]
        if (type(b) is not int or type(r) is not int or not 0 <= b < blocks or not 0 <= r < width
                or r in index.setdefault(b, {})):
            raise ValueError("duplicate or invalid replay ID")
        index[b][r] = item
        failures += int(item["unsafe"][0])
    if report["failures_replayed"] != failures or report["safe_runs_replayed"] != len(runs) - failures:
        raise ValueError("replay outcome counts differ")
    return index


def check_replay(item, row, r, name, n):
    slot, seed = divmod(r, n)
    expected = dict(filter=row["filter"], scenario=row["scenarios"][slot],
                    seed=f"{name}/{row['block']}/{seed}", replay_sha256=row["replay_sha256"][r],
                    hash_matches=True, agrees=True, mismatches=[])
    for key in ("unsafe", "misled"):
        expected[key] = [row[key][r] == "1"] * 2
    peak = max(row[f"worst_{phase}_m"][r] for phase in ("before", "during", "after"))
    old, new = item["worst_m"]
    # The scalar peak is rounded to three decimals in the saved report.
    if (any(encode(item[k]) != encode(v) for k, v in expected.items())
            or old != round(peak, 3) or not 0 <= new
            or abs(peak - new) > max(0.5, 0.001 * abs(peak)) + 0.000501):
        raise ValueError(f"replay differs at block {row['block']} run {r}")


def verify(base, summary, replays=None):
    m = json.loads((base / "campaign.json").read_bytes())
    s = json.loads(summary.read_bytes())
    if (m["format"] != 2 or m["state"] != "complete" or not s["complete"] or s["missing_blocks"]
            or m["code_sha256"] != s["code_sha256"] or m["name"] != s["name"]
            or m["kind"] != s["kind"] or s["kind"] != "navigation-only"
            or m["committed_blocks"] != m["target_blocks"] or s["blocks"] != m["committed_blocks"]):
        raise ValueError("campaign not complete or summary mismatch")
    n = m["seeds_per_block"]
    width = n * (1 + m["faults_per_seed"])
    samples = replay_index(replays, s, width) if replays else {}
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
            for r, item in samples.get(block, {}).items():
                check_replay(item, row, r, m["name"], n)
                stats["replays_checked"] += 1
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
    parser.add_argument("--replays", type=Path, help="cross-check successful scalar receipts against the ledger")
    args = parser.parse_args()
    print(json.dumps(verify(args.folder, args.summary or args.folder / "summary.json", args.replays), indent=2))
