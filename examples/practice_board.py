"""Render the checked-in practice scoreboard from published evidence only."""
import json
import sys
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def render(root):
    lines = [
        "# Navigation practice results",
        "",
        "**Ranked entries: none.** All scenarios and seeds are public. These are simulated outcomes.",
        "",
        "## Navigation only",
        "",
        "Each row covers the same 100 seeds (0–99). The six rows represent 600 estimator runs.",
        "Scores use weights 0.1.0. Higher scores are better. Distances in metres are horizontal",
        "errors at the end of the drift interval or its matching control interval.",
        "Relative NEES is the mean squared position error normalized by the reported covariance",
        "over that interval, divided by three for the three position axes.",
        "Large values indicate overconfidence. These are sample summaries without confidence",
        "intervals. Small score differences do not establish a winner.",
        "",
        "| Scenario | Estimator | Score | CEP50 | CEP90 | Relative NEES |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for scenario in ("open_sky", "slow_drift"):
        path = Path("results") / f"{scenario}_0-99.json"
        reports = read(root / path)
        expected = {"dead_reckoning", "loose_ekf", "monitored_ekf"}
        if len(reports) != 3 or {r["estimator"] for r in reports} != expected:
            raise ValueError(f"Incomplete estimator set in {path}")
        for r in sorted(reports, key=lambda item: -item["score"]):
            hashes = r["replay_sha256"]
            if (r["threat"] != scenario or r["runs"] != 100 or r["seeds"] != list(map(str, range(100)))
                    or r["weights_version"] != "0.1.0" or r["sim_version"] != "0.1.0"
                    or len(set(hashes)) != 100 or len(hashes) != 100 or hashes != reports[0]["replay_sha256"]):
                raise ValueError(f"Unmatched benchmark inputs in {path}")
            p = r["phases"]["drift"]
            lines.append(f"| [{scenario}](../{path.as_posix()}) | {r['estimator']} | {r['score']:.2f} | "
                         f"{p['cep50']:.2f} | {p['cep90']:.2f} | {p['anees']/3:.2f}× |")
    lines.extend([
        "", "[Replay the benchmark](verify.md) with the following command from the repository root.",
        "", "~~~sh", "deadreckon verify results/open_sky_0-99.json results/slow_drift_0-99.json --max-flights 600", "~~~",
        "", "## Full autopilot simulations", "",
        "Each cell pools five hover trials from [the initial run](data/hover.json) and five from",
        "[a repeat](data/hover-repeat.json). Seconds without position are shown as median and range.",
        "Missing position prevents measurement of error during that time. A zero breach count",
        "does not establish safety. Different vehicle models and sensor simulations preclude ranking.",
        "", "| Stack | Condition | Flights | Unavailable (s) | Observed breaches |",
        "|---|---|---:|---:|---:|",
    ])
    logs = set()
    batches = [read(root / "docs/data" / name) for name in ("hover.json", "hover-repeat.json")]
    if batches[0]["mission"] != batches[1]["mission"]:
        raise ValueError("Mismatched hover missions")
    for stack, version in (("ArduCopter", "4.7.3"), ("PX4", "1.17.0")):
        for case in ("control", "gps_loss"):
            flights = []
            for batch in batches:
                rows = [f for f in batch["flights"] if f["build"]["autopilot"] == stack
                        and f["build"]["version"] == version and f["case"] == case]
                if len(batch["flights"]) != 20 or sorted(f["trial"] for f in rows) != [1, 2, 3, 4, 5]:
                    raise ValueError("Incomplete hover evidence")
                flights.extend(rows)
            logs.update(f["log_sha256"] for f in flights)
            times = [f["unavailable_s"] for f in flights]
            breaches = sum(f["breach_s"] is not None for f in flights)
            lines.append(f"| {stack} {version} | {case} | {len(times)} | {median(times):.1f} "
                         f"({min(times):.1f}–{max(times):.1f}) | {breaches} |")
    if len(logs) != 40:
        raise ValueError("Duplicate flight evidence")
    lines.extend(["", "[Mission, exclusions, repeat tolerances and replay](paired-sitl.md).",
                  "Regenerate this page with `python3 examples/practice_board.py`.", ""])
    return "\n".join(lines)


if __name__ == "__main__":
    page = ROOT / "docs/practice.md"
    text = render(ROOT)
    if sys.argv[1:] == ["--check"]:
        if page.read_text(encoding="utf-8") != text:
            raise SystemExit("Outdated practice page")
    elif len(sys.argv) == 1:
        page.write_text(text, encoding="utf-8")
    else:
        raise SystemExit("usage: practice_board.py [--check]")
