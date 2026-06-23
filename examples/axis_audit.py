"""Count horizontal and vertical breaches separately on a fixed set of complete blocks."""
import argparse
import csv
import json
import math
from collections import Counter
from pathlib import Path
from statistics import mean, stdev


def counts(row, n):
    times = row["vertical_at_s"]
    if any(len(row[k]) != 5*n for k in ("unsafe", "unsafe_at_s", "vertical_at_s")):
        raise ValueError("incomplete block")
    for v in times + row["unsafe_at_s"]:
        if v is not None and (type(v) not in (float, int) or not math.isfinite(v) or v < 0):
            raise ValueError("invalid breach time")
    axes = []
    for bit, h, v in zip(row["unsafe"], row["unsafe_at_s"], times):
        if bit != str(int(h is not None)):
            raise ValueError("inconsistent horizontal verdict")
        axes.append(int(bit) + 2 * int(v is not None))
    result = {"block": row["block"], "filter": row["filter"]}
    for prefix, rows in (("control", axes[:n]), ("fault", axes[n:]),
                         ("paired", [a for i, a in enumerate(axes[n:]) if not axes[i % n]])):
        tally = Counter(rows)
        for i, label in enumerate(("pass", "horizontal_only", "vertical_only", "both")):
            result[prefix + "_" + label] = tally[i]
    return result


def extract(folder, blocks):
    from deadreckon.bench import campaign as c

    m = json.loads((folder / "campaign.json").read_text(encoding="utf-8"))
    expected = c._manifest(m["name"], m["limit_m"])
    for k in ("code_sha256", "format", "kind", "seeds_per_block", "faults_per_seed",
              "vertical_limit_m", "filters", "mix", "how_many_faults", "sim_version"):
        if expected[k] != m[k]:
            raise ValueError(f"campaign mismatch for {k}")
    if blocks < 1 or blocks > m["committed_blocks"]:
        raise ValueError("requested block count is not committed")
    rows = sorted((counts(r, c.SEEDS) for r in c.finished(folder) if r["block"] < blocks),
                  key=lambda r: r["block"])
    if [r["block"] for r in rows] != list(range(blocks)):
        raise ValueError("missing block in requested range")
    return rows


def report(rows):
    if not rows or [int(r["block"]) for r in rows] != list(range(len(rows))):
        raise ValueError("expected contiguous blocks from zero")
    for name in sorted({r["filter"] for r in rows}):
        group = [r for r in rows if r["filter"] == name]
        print(name, len(group), "blocks")
        print("group pass horizontal_only vertical_only both")
        diffs = []
        for r in group:
            def total(prefix):
                values = [int(r[prefix + "_" + k]) for k in ("pass", "horizontal_only", "vertical_only", "both")]
                if min(values) < 0:
                    raise ValueError("negative count")
                return sum(values)
            if total("control") != 25 or total("fault") != 100 or total("paired") != 4 * int(r["control_pass"]):
                raise ValueError("invalid paired denominators")
            for k in ("pass", "horizontal_only", "vertical_only", "both"):
                if int(r["paired_" + k]) > int(r["fault_" + k]):
                    raise ValueError("paired subset exceeds fault count")
            diffs.append(100 * (int(r["control_pass"]) / 25 - int(r["fault_pass"]) / 100))
        for kind in ("control", "fault", "paired"):
            print(kind, *(sum(int(r[kind+"_"+k]) for r in group)
                          for k in ("pass", "horizontal_only", "vertical_only", "both")))
        if len(group) >= 30 and stdev(diffs) > 0:
            delta = mean(diffs)
            margin = 1.96 * stdev(diffs) / math.sqrt(len(group))
            print(f"Change in either-axis failures (percentage points) {delta:+.2f} "
                  f"approximate 95% interval [{delta-margin:+.2f}, {delta+margin:+.2f}]")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path)
    parser.add_argument("--campaign", type=Path)
    parser.add_argument("--blocks", type=int)
    args = parser.parse_args()
    if (args.blocks is None) != (args.campaign is None):
        parser.error("provide both --campaign and --blocks for extraction")
    if args.campaign:
        rows = extract(args.campaign, args.blocks)
        with args.csv.open("x", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
    else:
        with args.csv.open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
    report(rows)
