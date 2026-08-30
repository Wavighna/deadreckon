from __future__ import annotations

import argparse
import json
import subprocess
import sys

from .. import __version__, threats
from ..ardupilot import run as ardupilot
from ..ardupilot.install import InstallFailed
from ..ardupilot.sitl import SimulationFailed
from ..env import simulate
from ..nav import REFERENCE
from ..score import ScoreError, get_backend, make_request, serve
from .seal import SCORE_EVERY, EstimatorFailed, run_all


THREAT_HELP = (f"{', '.join(sorted(threats.THREATS))}, or a description such as 'jump:size=80+flight:gust=2'; "
               "see `deadreckon attacks`")


def _params(items):
    out = {}
    for item in items:
        name, _, value = item.partition("=")
        try:
            out[name.strip()] = float(value)
        except ValueError:
            raise ValueError(f"{item!r}: expected NAME=NUMBER") from None
    return out


def _progress(done, total):
    print(f"\r  {done}/{total} flights", end="", flush=True)
    if done == total:
        print()


def bench(threat, seeds, estimators, backend, workers=None):
    """Returns (reports, trails, logs, truth). trails[name] is a list with one Trail per seed."""
    logs, truth = simulate(threat, seeds)
    trails = {name: [] for name in estimators}
    jobs = [(name, log) for name in estimators for log in logs]
    for (name, _), trail in zip(jobs, run_all(jobs, workers)):
        trails[name].append(trail)
    reports = []
    for name in estimators:
        runs = [(log.sha256(), *tr.scored(), tr.flags[SCORE_EVERY - 1::SCORE_EVERY])
                for log, tr in zip(logs, trails[name])]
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
    b.add_argument("--threat", default="slow_drift", type=threats.known, metavar="THREAT",
                   help=THREAT_HELP)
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
    sr = sub.add_parser("search", help="judge a large sweep of seeds for unsafe navigation, and report the compute cost")
    sr.add_argument("--threat", default="slow_drift", type=threats.known, metavar="THREAT",
                   help=THREAT_HELP)
    sr.add_argument("--estimator", default="monitored_ekf", choices=sorted(REFERENCE))
    sr.add_argument("--runs", type=int, default=200, help="number of seeds to fly (default 200)")
    sr.add_argument("--seed", type=int, default=100000, help="first seed (default 100000; above the tuning range)")
    sr.add_argument("--limit", type=float, default=50.0, help="horizontal error that counts as unsafe (default 50)")
    sr.add_argument("--workers", type=int, help="parallel worker processes (default: cores - 1)")
    sr.add_argument("--json", metavar="PATH", help="write the per-seed results and cost")
    rg = sub.add_parser("regress", help="diff two estimator builds over the same seeds: which failures a change introduced or fixed")
    rg.add_argument("--threat", default="slow_drift", type=threats.known, metavar="THREAT",
                   help=THREAT_HELP)
    rg.add_argument("--baseline", required=True, metavar="EST", help="the old build: a reference name, package.module:Class or file.py:Class")
    rg.add_argument("--candidate", required=True, metavar="EST", help="the new build, same forms")
    rg.add_argument("--runs", type=int, default=200, help="number of seeds (default 200)")
    rg.add_argument("--seed", type=int, default=100000, help="first seed (default 100000)")
    rg.add_argument("--limit", type=float, default=50.0, help="horizontal error that counts as unsafe (default 50)")
    rg.add_argument("--workers", type=int, help="parallel worker processes (default: cores - 1)")
    rg.add_argument("--json", metavar="PATH", help="write the full report")
    rg.add_argument("--fail-on-regression", action="store_true", help="exit non-zero if any flight newly fails (for CI)")
    sb = sub.add_parser("scoreboard", help="generate a self-contained results page (leaderboard, cost, methodology, replays)")
    sb.add_argument("--threat", default="slow_drift", type=threats.known, metavar="THREAT",
                   help=THREAT_HELP)
    sb.add_argument("--runs", type=int, default=100, help="seeds to score (default 100)")
    sb.add_argument("--seed", type=int, default=0, help="first seed (default 0)")
    sb.add_argument("--estimator", action="append", metavar="NAME", help=f"repeatable; default all of {', '.join(REFERENCE)}")
    sb.add_argument("--workers", type=int)
    sb.add_argument("--out", default="scoreboard.html", help="output HTML path (a .json is written beside it)")
    from . import verify
    verify.arguments(sub.add_parser("verify", help="repeat and check published practice reports using trusted built-in filters"))
    from . import gate, explore, recovery, decision
    decision.add_arguments(sub.add_parser("decision", help="combine release, recovery and independent audit checks"))
    recovery.add_arguments(sub.add_parser("recovery", help="compare recovery from matched 5 Hz release traces"))
    explore.add_arguments(sub.add_parser("explore", help="trace and compare paired estimator releases offline"))
    gate.add_arguments(sub.add_parser("gate", help="compare two versions of an estimator, for CI: exits 3 on a new unsafe flight"))
    from . import campaign_report
    campaign_report.add_arguments(sub.add_parser("campaign", help="up to millions of seeded navigation-only runs, resumable"))
    from . import real
    real.add_arguments(sub.add_parser("real", help="compare the simulator with a real PX4 log: drift when GPS is withheld"))
    s = sub.add_parser("serve", help="run the scorer for --backend http")
    s.add_argument("--port", type=int, default=8420)
    ap_cmd = sub.add_parser("ardupilot", help="fly a real ArduPilot simulation through GPS spoofing and get a report")
    ardupilot.add_arguments(ap_cmd)
    px4_cmd = sub.add_parser("px4", help="the same tests with a real PX4 simulation")
    ardupilot.add_arguments(px4_cmd, "px4")
    from ..sitl import run as sitl_compare
    sitl_compare.arguments(sub.add_parser("sitl", help="compare matched hover trials on ArduCopter and PX4"))
    h = sub.add_parser("hunt", help="search for ways to make an estimator or autopilot fail, shrink them, and find where safety ends")
    h.add_argument("target", help="monitored_ekf, your.module:Class, ardupilot-plane, px4-copter, or px4-copter@/your/PX4-Autopilot")
    h.add_argument("--attacks", type=int, help="random attacks to start from (default 400, or 40 for an autopilot)")
    h.add_argument("--seed", default="1", help="of the search itself; the same seed tries the same attacks")
    h.add_argument("--flights", type=int, help="flights per strength when estimating a boundary (default 40, or 10)")
    h.add_argument("--limit", type=float, default=50.0, help="unsafe horizontal error, m (default 50)")
    h.add_argument("--limit-vertical", type=float, default=20.0, help="unsafe vertical error, m (default 20)")
    h.add_argument("--param", action="append", default=[], metavar="NAME=VALUE", help="autopilot setting for every flight; repeatable")
    h.add_argument("--workers", type=int, help="processes, or simulators at once (default: all cores but one, or 2)")
    h.add_argument("--out", default="hunt", help="directory for hunt.json and one case file per finding (default hunt)")
    rp = sub.add_parser("reproduce", help="fly a saved case again and say whether the result matches")
    rp.add_argument("case", help="a case file written by hunt or campaign")
    rp.add_argument("--build", help="use your own autopilot build or source tree instead of the pinned release")
    sub.add_parser("attacks", help="list the attacks, faults and flight conditions, and their settings")
    a = ap.parse_args(argv)
    if a.cmd in ("hunt", "reproduce"):
        from . import cases, hunt
        from .judge import Limits
        try:
            if a.cmd == "reproduce":
                return cases.reproduce(a.case, a.build)
            real = cases.is_autopilot(a.target)
            t = hunt.tester(a.target, Limits(a.limit, a.limit_vertical), a.workers, params=_params(a.param))
            scale = {"points": 6, "refine": 1} if real else {}
            r = hunt.hunt(t, a.out, a.attacks or (40 if real else 400), a.seed, flights=a.flights or (10 if real else 40), **scale)
        except (InstallFailed, SimulationFailed, EstimatorFailed, ValueError, OSError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        print(f"{len(r['findings'])} findings from {r['runs']:,} {r['simulator']} runs in {r['cost']['wall_s']:.0f} s. "
              f"See {a.out}/hunt.json. Try: deadreckon reproduce {a.out}/<case>.json")
        return 0
    if a.cmd == "attacks":
        print(threats.spec.__doc__)
        for family, known in threats.spec.FAMILIES.items():
            print(family)
            for k, (default, lo, hi) in known.items():
                unit = threats.spec.UNITS.get((family, k), {"heading": "degrees", "axis": "0 forward, 1 right, 2 down"}.get(k, ""))
                print(f"  {k:8} default {default:<7g} from {lo:g} to {hi:<7g} {unit}")
        return 0
    if a.cmd == "sitl":
        try:
            return sitl_compare.main(a)
        except (ValueError, KeyError, OSError, RuntimeError, InstallFailed, SimulationFailed, subprocess.SubprocessError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
    if a.cmd in ("ardupilot", "px4"):
        try:
            return ardupilot.main(a)
        except (InstallFailed, SimulationFailed, ValueError, OSError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 1

    if a.cmd == "decision":
        return decision.run(a)
    if a.cmd == "recovery":
        return recovery.run(a)
    if a.cmd == "explore":
        return explore.run(a)

    if a.cmd == "verify":
        return verify.main(a)

    if a.cmd in ("gate", "campaign", "real"):
        try:
            return {"gate": gate, "campaign": campaign_report, "real": real}[a.cmd].main(a)
        except (ValueError, OSError, KeyError, ImportError, AttributeError, EstimatorFailed) as e:
            print(f"error: {e}", file=sys.stderr)
            return 1

    if a.cmd == "search":
        from . import search as search_mod
        seeds = tuple(str(a.seed + i) for i in range(a.runs))
        print(f"Flying {a.runs} seeded {a.threat} flights through {a.estimator}...", flush=True)
        rows, timing = search_mod.search(a.threat, a.estimator, seeds, a.limit,
                                         a.workers, on_progress=_progress)
        result = search_mod.summary(rows, timing, a.threat, a.estimator, a.limit)
        print(f"\n{result['unsafe']} of {result['flights']} flights became unsafe "
              f"({result['unsafe_fraction'] * 100:.1f}%); worst error {result['worst_error_m']:g} m "
              f"(seed {result['worst_seed']}).")
        print(f"Cost: {timing['wall_s']:g} s wall on {timing['workers']} workers, {timing['cpu_s']:g} s of CPU time "
              f"({timing['cpu_s_per_flight']:g} s per flight).")
        if a.json:
            with open(a.json, "w") as f:
                json.dump({"summary": result, "flights": rows}, f, indent=1)
            print(f"Wrote {a.json}")
        return 0

    if a.cmd == "regress":
        from . import search as search_mod
        seeds = tuple(str(a.seed + i) for i in range(a.runs))
        print(f"Flying {a.runs} {a.threat} seeds through baseline {a.baseline} and candidate {a.candidate}...",
              flush=True)
        try:
            report, _ = search_mod.regress(a.threat, a.baseline, a.candidate, seeds, a.limit,
                                           a.workers, on_progress=_progress)
        except (ValueError, ImportError, OSError, AttributeError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        intro, fixed = report["introduced"], report["fixed"]
        print(f"\nBaseline unsafe: {report['baseline']['unsafe']}/{report['flights']}   "
              f"Candidate unsafe: {report['candidate']['unsafe']}/{report['flights']}")
        print(f"Introduced {len(intro)} new failure(s); fixed {len(fixed)}; "
              f"net {report['net_unsafe_change']:+d}.")
        if intro:
            print(f"  newly failing seeds: {', '.join(intro[:20])}{' ...' if len(intro) > 20 else ''}")
        if fixed:
            print(f"  newly passing seeds: {', '.join(fixed[:20])}{' ...' if len(fixed) > 20 else ''}")
        if a.json:
            with open(a.json, "w") as f:
                json.dump(report, f, indent=1)
            print(f"Wrote {a.json}")
        return 1 if (a.fail_on_regression and intro) else 0

    if a.cmd == "scoreboard":
        from . import scoreboard as sb_mod
        from . import search as search_mod
        names = list(dict.fromkeys(a.estimator or REFERENCE))
        seeds = tuple(str(a.seed + i) for i in range(a.runs))
        print(f"Scoring {len(names)} estimators over {a.runs} {a.threat} seeds...", flush=True)
        try:
            reports, _, _, _ = bench(a.threat, seeds, names, get_backend("local", ""), a.workers)
        except (EstimatorFailed, ScoreError) as e:
            print(f"run void: {e}", file=sys.stderr)
            return 1
        print("Measuring cost...", flush=True)
        _, cost = search_mod.search(a.threat, "monitored_ekf", seeds, workers=a.workers)
        data = {"threat": a.threat, "reports": reports, "cost": cost, "generated": sb_mod.today(),
                "reproduce": ["python -m pip install git+https://github.com/Wavighna/deadreckon.git",
                              f"deadreckon bench --threat {a.threat} --seed {a.seed} --runs {a.runs}",
                              f"deadreckon scoreboard --threat {a.threat} --seed {a.seed} --runs {a.runs}"]}
        sb_mod.write(a.out, data)
        print(f"Wrote {a.out} and {a.out.rsplit('.', 1)[0]}.json")
        return 0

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
