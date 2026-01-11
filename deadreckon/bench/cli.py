from __future__ import annotations

import argparse
import json
import sys

from .. import __version__, threats
from ..ardupilot import run as ardupilot
from ..ardupilot.install import InstallFailed
from ..ardupilot.sitl import SimulationFailed
from ..env import simulate
from ..nav import REFERENCE
from ..score import ScoreError, get_backend, make_request, serve
from .seal import EstimatorFailed, run_all


def bench(threat, seeds, estimators, backend, workers=None):
    """Returns (reports, trails, logs, truth). trails[name] is a list with one Trail per seed."""
    logs, truth = simulate(threat, seeds)
    trails = {name: [] for name in estimators}
    jobs = [(name, log) for name in estimators for log in logs]
    for (name, _), trail in zip(jobs, run_all(jobs, workers)):
        trails[name].append(trail)
    reports = []
    for name in estimators:
        runs = [(log.sha256(), *tr.scored()) for log, tr in zip(logs, trails[name])]
        reports.append(backend(make_request(threat, seeds, name, runs)))
    return reports, trails, logs, truth


def table(reports):
    first = reports[0]
    names, single = list(first["phases"]), first["runs"] == 1
    rows = [["", "score"] + [h for n in names for h in (f"{n} {'miss' if single else 'CEP50/90'}", "NEES")]]
    for r in sorted(reports, key=lambda r: -r["score"]):
        row = [r["estimator"].split(":")[-1], f"{r['score']:.1f}"]
        for n in names:
            p = r["phases"][n]
            row.append(f"{p['cep50']:.1f} m" if single else f"{p['cep50']:.1f} / {p['cep90']:.1f} m")
            x = p["anees"] / 3
            row.append(f"{x:,.0f}x" if x >= 10 else f"{x:.2f}x")
        rows.append(row)
    width = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    lines = ["  ".join(c.ljust(w) if i == 0 else c.rjust(w) for i, (c, w) in enumerate(zip(row, width)))
             for row in rows] + [""]
    if single:
        lines.append("One seed, so these are single miss distances, not a CEP. Use --runs 100 for a CEP.")
    lines.append("NEES is relative to an honest filter: 1x is honest, 100x is badly overconfident.")
    lines.append(f"sim {first['sim_version']}  weights {first['weights_version']}  "
                 f"replay {first['replay_sha256'][0][:16]}" + ("" if single else f" (+{first['runs'] - 1})"))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="deadreckon", description="Ground truth for navigation that has to work when GPS lies.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bench", help="fly estimators through a threat and score them")
    b.add_argument("--threat", default="slow_drift", choices=sorted(threats.THREATS))
    b.add_argument("--seed", default="7", help="any string; with --runs, a starting integer")
    b.add_argument("--runs", type=int, default=1, help="number of consecutive seeds")
    b.add_argument("--estimator", action="append", metavar="NAME",
                   help=f"{', '.join(REFERENCE)}, package.module:Class or file.py:Class; repeatable")
    b.add_argument("--backend", default="local", choices=["local", "http"])
    b.add_argument("--backend-url", default="http://127.0.0.1:8420")
    b.add_argument("--workers", type=int)
    b.add_argument("--json", metavar="PATH", help="write the full report")
    b.add_argument("--viz", action="store_true", help="open the first seed in the browser")
    b.add_argument("--gif", metavar="PATH", help="record the first seed as a GIF (needs Chrome and Pillow)")
    s = sub.add_parser("serve", help="run the scorer for --backend http")
    s.add_argument("--port", type=int, default=8420)
    ap_cmd = sub.add_parser("ardupilot", help="fly a real ArduPilot simulation through GPS spoofing and get a report")
    ardupilot.add_arguments(ap_cmd)
    a = ap.parse_args(argv)
    if a.cmd == "ardupilot":
        try:
            return ardupilot.main(a)
        except (InstallFailed, SimulationFailed, ValueError, OSError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 1

    if a.cmd == "serve":
        server = serve(a.port)
        print(f"scoring on http://127.0.0.1:{server.server_port}/v1/score")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            return 0
    if a.runs < 1 or (a.runs > 1 and not a.seed.isdigit()):
        ap.error("--runs must be at least 1, and more than one run needs an integer --seed")
    seeds = (a.seed,) if a.runs == 1 else tuple(str(int(a.seed) + i) for i in range(a.runs))
    names = list(dict.fromkeys(a.estimator or REFERENCE))
    try:
        reports, trails, _, truth = bench(a.threat, seeds, names,
                                          get_backend(a.backend, a.backend_url), a.workers)
    except (EstimatorFailed, ScoreError) as e:
        print(f"run void: {e}", file=sys.stderr)
        return 1
    print(table(reports))
    if a.json:
        with open(a.json, "w") as f:
            json.dump(reports, f, indent=1)
    if a.viz or a.gif:
        from ..viz import record, scene, show
        data = scene(a.threat, seeds[0], truth, {n: trails[n][0] for n in names})
        if a.gif:
            record(data, a.gif)
            print("wrote", a.gif)
        if a.viz:
            show(data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
