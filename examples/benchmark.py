"""Builds docs/benchmark.md from real recordings and a campaign summary. Nothing in the tables is typed by hand.

    python examples/benchmark.py summary.json before/ after/ ...      ("-" if there is no campaign yet) each folder is from `deadreckon gate record --autopilot`
"""
import json
import sys
from pathlib import Path

from deadreckon.bench import autopilot, gate
from deadreckon.score.metrics import rate

FAULT = autopilot.LENGTH  # s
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
        text += f", {worst[len(worst) // 2]:.0f} m off"
    during = sorted(x for x in lost if x <= FAULT)
    if during:
        text += f"; said it had no position after {during[len(during) // 2]:.0f} s" + (f" on {len(during)}" if len(during) < n else "")
    if len(lost) > len(during):
        text += f"; lost its position when true GPS returned on {len(lost) - len(during)}"
    split = sum(r["repeats_unsafe"] not in (0, r["repeats"]) for r in flown)
    return text + (f" (repeats disagree on {split})" if split else "")


def autopilots(folders):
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
    (DOCS / "data" / "benchmark-autopilots.json").write_text(json.dumps({"kind": "autopilot", "recordings": data}, indent=1) + "\n", encoding="utf-8")
    return "\n".join(out), sum(r["autopilot_flights"] for r in recs)


def references(s):
    def pct(r):
        lo, hi = r["ci95"]
        return f"{100 * r['rate']:.1f}% ({100 * lo:.1f} to {100 * hi:.1f})"
    out = ["| Filter | Runs | Unsafe with a fault | ...while sure it was fine | Unsafe with nothing wrong |", "|---|---|---|---|---|"]
    for name, f in s["filters"].items():
        clean = f["kinds"]["control"]["unsafe"]
        out.append(f"| `{name}` | {f['runs']:,} | {pct(f['all_faults']['unsafe'])} | {pct(f['all_faults']['misled'])} | {pct(clean)} |")
    return "\n".join(out)


if __name__ == "__main__":
    table, flights = autopilots(sys.argv[2:])
    s = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")) if sys.argv[1] != "-" else None
    page = (Path(__file__).parent / "benchmark.template.md").read_text(encoding="utf-8")
    for k, v in {"AUTOPILOTS": table, "FLIGHTS": f"{flights:,}", "REFERENCES": references(s) if s else "**Not published yet.** The campaign behind this table is still running.",
                 "RUNS": f"{s['runs']:,} navigation-only runs" if s else "not finished"}.items():
        page = page.replace("{" + k + "}", v)
    (DOCS / "benchmark.md").write_text(page, encoding="utf-8")
    print(page)
