"""Builds docs/benchmark.md from real recordings and a campaign summary. Nothing in the tables is typed by hand.

    python examples/benchmark.py summary.json before/ after/ ...      each folder is from `deadreckon gate record --autopilot`
"""
import json
import sys
import tempfile
from statistics import median
from zipfile import ZipFile
from pathlib import Path

from deadreckon.bench import autopilot, gate
from deadreckon.score.metrics import rate

DOCS = Path(__file__).resolve().parent.parent / "docs"
WORDS = {"open_sky": "Nothing wrong (control)", "loss": "GPS lost", "drift:accel=0.1,speed=3": "GPS drifts away at 3 m/s", "jump:size=300": "GPS jumps 300 m",
         "replay:delay=20": "GPS from 20 s ago", "altitude:speed=0.5": "GPS height climbs 0.5 m/s", "baro_offset:size=40": "Barometer reads 40 m off",
         "compass_offset:size=0.5": "Compass pushed 0.5 gauss"}


def cell(rows):
    """What happened over the routes of one scenario."""
    flown = [r for r in rows if r["status"] == "flown"]
    if not flown:
        return "not flown"
    n, bad = len(flown), sum(r["unsafe"] for r in flown)
    lost = [r["position_lost_after_s"] for r in flown if r["position_lost_after_s"] is not None]
    text = f"**{bad}/{n} unsafe**" if bad else f"0/{n} unsafe"
    if bad:
        worst = sorted(max(r["worst_m"], r["worst_vertical_m"]) for r in flown if r["unsafe"])
        text += f", {median(worst):.0f} m off"
    during = [x for x in lost if x <= autopilot.LENGTH]
    if during:
        text += f", position lost on {len(during)}/{n} after {median(during):.0f} s"
    if len(lost) > len(during):
        text += f", position lost after the window on {len(lost) - len(during)}/{n}"
    split = sum(r["repeats_unsafe"] not in (0, r["repeats"]) for r in flown)
    return text + (f" (repeats disagree on {split})" if split else "")


def autopilots(folders, save=True):
    recs = [gate.load(f)[0] for f in folders]
    if any(r["kind"] != "autopilot" for r in recs):
        raise SystemExit("only autopilot recordings belong in this table")
    out = ["| | " + " | ".join(r["label"] for r in recs) + " |", "|---" * (len(recs) + 1) + "|"]
    for case in recs[0]["cases"]:
        out.append(f"| {WORDS.get(case, case)} | " + " | ".join(cell([f for f in r["flights"] if f["case"] == case]) for r in recs) + " |")
    noticed = []
    for r in recs:
        lied = [f for f in r["flights"] if f["status"] == "flown" and f["detection"]]
        x = rate(sum(f["detection"] == "detected" for f in lied), len(lied))
        noticed.append(f"{x['count']} of {x['flights']}")
    out.append("| Showed doubt while GPS was lying | " + " | ".join(noticed) + " |")
    out.append("| Flights | " + " | ".join(f"{r['autopilot_flights']}" + (f" ({r['could_not_fly']} failed to fly)" if r["could_not_fly"] else "") for r in recs) + " |")
    data = [{k: r[k] for k in ("label", "estimator", "source_sha256", "params", "seeds", "repeats", "autopilot_flights", "could_not_fly", "platform", "wall_s", "flights")} for r in recs]
    if save:
        (DOCS / "data" / "benchmark-autopilots.json").write_text(json.dumps({"kind": "autopilot", "recordings": data}, indent=1) + "\n", encoding="utf-8")
    return "\n".join(out), sum(r["autopilot_flights"] for r in recs)


def references(s):
    def pct(r):
        if r is None or r["ci95"] is None:
            return "no interval"
        lo, hi = r["ci95"]
        return f"{r['count']:,}/{r['runs']:,} · {100 * r['rate']:.2f}% ({100 * lo:.2f} to {100 * hi:.2f})"
    out = ["| Filter | Runs | Horizontal breach under fault | Overconfident breach under fault | Horizontal breach on nominal control |", "|---|---|---|---|---|"]
    for name, f in sorted(s["filters"].items()):
        clean = f["kinds"].get("control", {}).get("unsafe")
        out.append(f"| `{name}` | {f['runs']:,} | {pct(f['all_faults']['unsafe'])} | {pct(f['all_faults']['misled'])} | {pct(clean)} |")
    return "\n".join(out)


def build(s, folders=None):
    if (s.get("kind") != "navigation-only" or not s.get("complete") or s["missing_blocks"]
            or s["runs"] != sum(f["runs"] for f in s["filters"].values())
            or s["runs"] != s["blocks"] * 125 or s["controls"] != s["seeds"]
            or s["limit_m"] != 50):
        raise ValueError("expected a complete, internally consistent navigation campaign with a 50 m limit")
    if folders:
        table, flights = autopilots(folders)
    else:
        with tempfile.TemporaryDirectory() as tmp:
            with ZipFile(DOCS / "data/sitl-releases.zip") as archive:
                archive.extractall(tmp)
            groups = sorted(f.parent for f in Path(tmp).glob("*/recording.json"))
            table, flights = autopilots(groups, save=False)
    page = Path(__file__).with_name("benchmark.template.md").read_text(encoding="utf-8")
    counts = json.loads((DOCS / "data/million-counts.json").read_text(encoding="utf-8"))
    audit = ""
    if counts["blocks_sha256"] == s["blocks_sha256"]:
        audit = (f'Among {counts["eligible_faults"]:,} fault runs with a paired control inside both limits, '
                 f'{counts["paired_vertical_only"]:,} breached only the vertical limit. '
                 'A horizontal check alone misses these cases. [Ledger counts](data/million-counts.json)')
    machines = list(dict.fromkeys(
        f"{m['cores']}-core {m['cpu']} with {m['memory_gb']} GB RAM, {m['workers']} workers, "
        f"Python {m['python']} and NumPy {m['numpy']}" for m in s["sessions"]))
    return page.format(AUDIT=audit, MACHINES=" / ".join(machines), AUTOPILOTS=table, FLIGHTS=f"{flights:,}", REFERENCES=references(s),
                       RUNS=f"{s['runs']:,}", SEEDS=f"{s['seeds']:,}", FAULTS=f"{s['runs']-s['controls']:,}",
                       BREACHES=f"{s['unsafe']:,}", CONTROLS=f"{s['unsafe_controls']:,}",
                       BLOCKS=f"{s['blocks']:,}", CPU=s["cpu_hours"], WALL=s["wall_hours"],
                       FINGERPRINT=s["blocks_sha256"], ERRORS=s["errored_attempts"])


if __name__ == "__main__":
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DOCS / "data/million-summary.json"
    page = build(json.loads(path.read_text(encoding="utf-8")), sys.argv[2:])
    (DOCS / "benchmark.md").write_text(page, encoding="utf-8")
    print(page)
