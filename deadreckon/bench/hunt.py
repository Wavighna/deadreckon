"""Look for a navigation failure nobody described, then cut it down to the smallest one that still happens.

    search    draw scenarios at random, then keep changing the most promising ones
    minimise  drop every fault, and shrink every setting, that the failure does not need
    map       sweep the setting that matters most over many flights, and say whether there is an edge at all
    save      everything needed to fly it again: scenario, seed, versions, settings, inputs, outputs, verdicts

A scenario is always tried on a flight that is safe without it, so the fault is what broke navigation.
The target is anything with the methods of `Navigation` below; hunt_autopilot.py supplies real autopilots.
"""
from __future__ import annotations

import json
import math
import os
import platform
import shutil
import time
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from multiprocessing import get_context
from pathlib import Path

import numpy as np

from .. import __version__, threats
from ..rng import SIM_VERSION, Stream
from ..threats import spec
from . import mix, verdict
from .campaign import lies, machine

FORMAT = 1
GOALS = {"unsafe": "the true position error passed the limit for a second",
         "misled": "the error passed the limit for a second while the claimed 95% radius stayed inside it",
         "stuck": "the error was still past the limit at the end, long after every fault had stopped"}


def met(result, goal):
    return bool(result[goal])


class Navigation:
    """Navigation filters in deadreckon's own simulator. Repeats exactly, so once is enough."""
    kind, repeats = "navigation-only", 1
    families, faults, frame = spec.FAMILIES, mix.FAULTS, "flight"
    grid, flights = 21, 20  # how finely, and on how many flights, to map an edge

    def __init__(self, estimator, limit=50.0, workers=None):
        self.estimator, self.limit = estimator, limit
        self.workers = workers or max(1, (os.cpu_count() or 2) - 1)

    def __enter__(self):
        from .campaign import _one_thread
        _one_thread()
        self.pool = ProcessPoolExecutor(self.workers, mp_context=get_context("spawn"))
        return self

    def __exit__(self, *_):
        self.pool.shutdown(cancel_futures=True)

    def describe(self):
        return {"estimator": self.estimator, "deadreckon": __version__, "sim_version": SIM_VERSION, "limit_m": self.limit}

    def draw(self, s: Stream):
        """(parts, seed) at random."""
        return {**mix.faults(s), "flight": mix.conditions(s)}

    def seeds(self, name, n):
        return [f"{name}/{i}" for i in range(n)]

    def fly(self, jobs):
        """Results for a list of (scenario text, seed), in order."""
        groups = {}
        for i, (text, seed) in enumerate(jobs):
            c = threats.get(text).conditions
            groups.setdefault((c["gust"], c["speed"], c["imu"]), []).append((i, text, seed))
        size = max(8, min(48, -(-len(jobs) // self.workers)))
        work = [g[i:i + size] for g in (sorted(g, key=lambda x: x[2]) for g in groups.values()) for i in range(0, len(g), size)]
        out = [None] * len(jobs)
        for part, got in zip(work, self.pool.map(_fly_group, [(self.estimator, self.limit, [x[1:] for x in w]) for w in work])):
            for (i, _, _), r in zip(part, got):
                out[i] = r
        return out

    def record(self, folder, text, seed):
        """Flies one scenario again in a sealed process and keeps its inputs and outputs."""
        from ..env import simulate
        from .seal import drive
        (log,), truth = simulate(text, (seed,))
        trail = drive(self.estimator, log)
        folder.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(folder / "inputs.npz", align=log.align, imu=log.imu, home=[log.home.lat, log.home.lon, log.home.alt],
                            epoch=np.repeat(np.arange(len(log.gnss)), [len(e[0]) for e in log.gnss]),
                            **{k: np.concatenate([e[i] for e in log.gnss]) for i, k in enumerate(("prn", "pr", "prr", "sat_pos", "sat_vel"))})
        true = verdict.truth_at(truth.p)[:, 0]
        np.savez_compressed(folder / "flight.npz", t=trail.t, truth=true, p=trail.p, q=trail.q, P=trail.P, flags=trail.flags)
        th = threats.get(text)
        edges = th.phases((seed,))
        r = _results(trail.p[:, None], trail.P[:, None], trail.flags[:, None], true[:, None], edges, self.limit, [lies(th)])[0]
        return {**r, "replay_sha256": log.sha256()}, _shown(trail, true, edges[0])


def _shown(trail, true, edges):
    s = slice(4, None, 5)
    return {"t": trail.t[s].round(1).tolist(), "p": true[s].round(1).tolist(), "q": trail.p[s].round(1).tolist(),
            "scale": np.sqrt(5.991 * np.linalg.eigvalsh(trail.P[s][:, :2, :2])[:, 1]).round(1).tolist(),
            "on": float(edges[1]), "off": float(edges[2])}


def _results(p, P, flags, truth, edges, limit, lie):
    v = verdict.judge(p, P, flags, truth, edges, limit, lie)
    return [{"unsafe": bool(v["unsafe"][i]), "misled": bool(v["misled"][i]), "stuck": bool(v["end_m"][i] > limit),
             "worst_m": float(v["worst_m"][i]), "end_m": float(v["end_m"][i]),
             "unsafe_at_s": None if np.isnan(v["unsafe_at_s"][i]) else float(v["unsafe_at_s"][i]),
             "detection": verdict.OUTCOMES[v["detection"][i]],
             "nees": float(v["nees"][i])} for i in range(p.shape[1])]


@lru_cache(maxsize=2)
def _flights(seeds, conditions):
    from ..env import Flights
    return Flights(seeds, 450.0, dict(conditions))


def _fly_group(args):
    """Scenarios that share one set of flight conditions, flown together."""
    name, limit, jobs = args
    from ..nav import REFERENCE
    seeds = tuple(sorted({s for _, s in jobs}))
    ths = [threats.get(t) for t, _ in jobs]
    if name not in REFERENCE:
        return [_one(name, limit, t, s) for t, s in jobs]
    from . import batch
    f = _flights(seeds, tuple(ths[0].conditions.items()))
    col = [seeds.index(s) for _, s in jobs]
    per, imu, sky = {}, [], []
    for (text, _), th, i in zip(jobs, ths, col):
        if text not in per:
            per[text] = f.imu(th), f.gnss(th)
        imu.append(per[text][0][:, i])
        sky.append({k: v[:, i] for k, v in per[text][1].items()})
    tr = batch.fly(name, [f.truth.home[i] for i in col], f.align[col], np.stack(imu, 1),
                   {k: np.stack([h[k] for h in sky], 1) for k in sky[0]})
    edges = np.stack([th.phases(seeds)[i] for th, i in zip(ths, col)])
    return _results(np.nan_to_num(tr.p, nan=1e9), np.nan_to_num(tr.P, nan=1.0), tr.flags,
                    verdict.truth_at(f.truth.p)[:, col], edges, limit, [lies(th) for th in ths])


def _one(name, limit, text, seed):
    """Someone else's estimator, in its own process. A crash is a failure too."""
    from ..env import simulate
    from .seal import EstimatorFailed, drive
    (log,), truth = simulate(text, (seed,))
    th = threats.get(text)
    try:
        t = drive(name, log)
    except EstimatorFailed as e:
        return {"unsafe": True, "misled": False, "stuck": True, "worst_m": 1e9, "end_m": 1e9, "unsafe_at_s": None,
                "detection": "none", "nees": 1e9, "crashed": str(e)[-300:]}
    return _results(t.p[:, None], t.P[:, None], t.flags[:, None], verdict.truth_at(truth.p), th.phases((seed,)), limit, [lies(th)])[0]


# --- what a scenario is made of

def size(target, parts):
    """How drastic a scenario is, 0 to 1 per fault: where each strength sits in the range it was drawn from."""
    total = 0.0
    for family in parts:
        if family == target.frame or family not in target.faults:
            continue
        got = [_where(parts[family][k], *how) for k, how in target.faults[family][1].items() if how[2] == "log"]
        total += 0.3 + (sum(got) / len(got) if got else 0.5)
    return total


def _where(x, lo, hi, how):
    return min(1.0, max(0.0, math.log(max(abs(x), 1e-12) / lo) / math.log(hi / lo)))


def kinds(target, parts):
    return tuple(f for f in parts if f != target.frame)


def change(target, parts, s: Stream):
    """A neighbour: every strength moved a little, sometimes a fault fewer or another one swapped in."""
    out = {f: dict(v) for f, v in parts.items()}
    faults = kinds(target, out)
    u = s.uniform((3,))
    if len(faults) > 1 and u[0] < 0.25:
        del out[faults[int(u[1] * len(faults))]]
    elif u[0] > 0.85:
        extra = {f: v for f, v in target.draw(s).items() if f not in out and f != target.frame}
        out.update(dict(list(extra.items())[:1]))
    for f in out:
        known = target.faults.get(f, (0, {}))[1]
        for k, (lo, hi, how) in known.items():
            z, w = s.normal((2,))
            if how == "log":
                out[f][k] = float(f"{min(hi, max(lo, out[f][k] * math.exp(0.5 * z - 0.2))):.3g}")
            elif how == "even" and w > 0.5:
                out[f][k] = float(f"{min(hi, max(lo, out[f][k] + 0.15 * (hi - lo) * z)):.3g}")
    return out


def write(target, parts):
    text = spec.write(parts, target.families)
    return spec.write(spec.parse(text, target.families), target.families)


def parse(target, text):
    return spec.parse(text, target.families)


# --- searching

def control_text(target, parts):
    return write(target, {target.frame: parts[target.frame]} if target.frame in parts else {target.frame: {}})


def search(target, goal, budget, name="hunt-1", per_round=64, flights=8, say=print):
    """Spends `budget` faulted flights. Returns (failures, log). A failure is {text, seed, result, size, kinds}."""
    s, seeds = Stream(name, "hunt"), target.seeds(name, flights)
    tried, failures, near, controls, discarded, history = 0, {}, [], {}, 0, []
    while tried < budget:
        n = min(per_round, budget - tried)
        # The first third is blind. After that, two in three grow from what already looked promising.
        promising = sorted(failures.values(), key=lambda f: f["size"])[:12] + sorted(near, key=lambda f: -f["result"]["worst_m"])[:8]
        weather = target.draw(s).get(target.frame)
        jobs, blind = [], 0
        for _ in range(n):
            if tried < budget / 3 or not promising or s.uniform() < 1 / 3:
                parts, seed = {**target.draw(s)}, seeds[int(s.uniform() * len(seeds))]
                if weather:  # share the flights within a round; timing still varies
                    parts[target.frame] = {**weather, **{k: parts[target.frame][k] for k in ("start", "length")}}
                blind += 1
            else:
                f = promising[int(s.uniform() * len(promising))]
                parts, seed = change(target, f["parts"], s), f["seed"] if s.uniform() < 0.7 else seeds[int(s.uniform() * len(seeds))]
            jobs.append((parts, write(target, parts), seed))
        fresh = sorted({(control_text(target, p), seed) for p, _, seed in jobs} - set(controls))
        got = target.fly(fresh + [(t, seed) for _, t, seed in jobs])
        controls.update(zip(fresh, got))
        for (parts, text, seed), r in zip(jobs, got[len(fresh):]):
            c = controls[control_text(target, parts), seed]
            if c["unsafe"] or c["misled"] or c["stuck"]:
                discarded += 1  # this flight fails without any fault, so it proves nothing about the fault
                continue
            row = {"parts": parts, "text": text, "seed": seed, "result": r, "size": round(size(target, parts), 3), "kinds": kinds(target, parts)}
            if met(r, goal):
                old = failures.get(text)
                if not old:
                    failures[text] = row
            else:
                near = sorted([*near, row], key=lambda f: -f["result"]["worst_m"])[:30]
        tried += n
        history.append({"tried": tried, "blind": blind, "failures": len(failures),
                        "smallest": min((f["size"] for f in failures.values()), default=None)})
        say(f"  {tried} tried, {len(failures)} failures of {len({f['kinds'] for f in failures.values()})} kinds, smallest {history[-1]['smallest']}", flush=True)
    log = {"tried": tried, "control_flights": len(controls), "unsafe_controls": sum(c["unsafe"] for c in controls.values()),
           "discarded_because_control_failed": discarded, "rounds": history}
    return sorted(failures.values(), key=lambda f: f["size"]), log


# --- minimising

def minimise(target, goal, parts, seed, say=lambda s: None):
    """The smallest scenario found that still fails on this seed. Returns (parts, steps)."""
    steps, repeats = [], target.repeats
    parts = {f: dict(v) for f, v in parts.items()}

    def failing(options):
        """Which options still fail, every time, on flights whose control stays safe."""
        jobs = [(write(target, o), seed) for o in options for _ in range(repeats)]
        plain = [(control_text(target, o), seed) for o in options]
        unique = list(dict.fromkeys(plain))
        got = target.fly(unique + jobs)
        fine = {k: not (r["unsafe"] or r["misled"] or r["stuck"]) for k, r in zip(unique, got)}
        got = got[len(unique):]
        return [fine[plain[i]] and all(met(r, goal) for r in got[i * repeats:(i + 1) * repeats]) for i in range(len(options))]

    def attempt(what, options):
        """Takes the first option that still fails."""
        nonlocal parts
        options = [o for o in options if write(target, o) != write(target, parts)]
        if not options:
            return False
        for o, bad in zip(options, failing(options)):
            if bad:
                parts = o
                steps.append({"step": what, "now": write(target, parts)})
                say(f"    {what}: {steps[-1]['now']}")
                return True
        return False

    def but(family, **new):
        return {**parts, family: {**parts[family], **new}}

    if not failing([parts])[0]:
        return None, steps
    for _ in range(3):
        before = write(target, parts)
        while len(kinds(target, parts)) > 1 and attempt("drop a fault", [{f: v for f, v in parts.items() if f != k} for k in kinds(target, parts)]):
            pass
        frame = parts.get(target.frame, {})
        plain = {k: v[0] for k, v in target.families[target.frame].items()}
        attempt("ordinary conditions", [{**parts, target.frame: plain}])
        for k in frame:
            attempt(f"ordinary {k}", [but(target.frame, **{k: plain[k]})])
        for f in kinds(target, parts):
            for k, (lo, hi, how) in target.faults.get(f, (0, {}))[1].items():
                x, default = parts[f][k], target.families[f][k][0]
                if how == "log":  # smallest first
                    ladder = np.exp(np.linspace(math.log(lo), math.log(max(x, lo * 1.0001)), 13))[:-1]
                    attempt(f"smaller {f} {k}", [but(f, **{k: float(f"{v:.2g}")}) for v in ladder])
                    attempt(f"rounder {f} {k}", [but(f, **{k: float(f"{parts[f][k]:.{d}g}")}) for d in (1, 2)])
                else:
                    attempt(f"ordinary {f} {k}", [but(f, **{k: default})])
                    if how == "even":
                        attempt(f"rounder {f} {k}", [but(f, **{k: float(f"{parts[f][k]:.{d}g}")}) for d in (1, 2)])
        if write(target, parts) == before:
            break
    return parse(target, write(target, parts)), steps


# --- is there an edge?

def knob(target, parts):
    """The first strength of the first fault, which is what gets swept."""
    for f in kinds(target, parts):
        for k, (lo, hi, how) in target.faults.get(f, (0, {}))[1].items():
            if how == "log" and not (f == "loss" and not parts[f].get("every")):
                return f, k, lo, hi
    return None


def edge(target, goal, parts, name="edge", say=lambda s: None):
    """Sweeps the main strength over many flights and reports an edge only if the results support one."""
    from ..score.metrics import rate
    found = knob(target, parts)
    if not found:
        return {"justified": False, "why": "this failure has no adjustable strength"}
    f, k, lo, hi = found
    x0 = parts[f][k]
    values = [float(f"{v:.3g}") for v in np.exp(np.linspace(math.log(max(lo, x0 / 8)), math.log(min(hi, x0 * 8)), target.grid))]
    seeds = target.seeds(name, target.flights)
    plain = target.fly([(control_text(target, parts), s) for s in seeds])
    used = [s for s, r in zip(seeds, plain) if not (r["unsafe"] or r["misled"] or r["stuck"])]
    if len(used) < 3:
        return {"justified": False, "why": f"only {len(used)} of {len(seeds)} flights are safe without the fault"}
    jobs = [(write(target, {**parts, f: {**parts[f], k: v}}), s) for v in values for s in used for _ in range(target.repeats)]
    got = np.array([met(r, goal) for r in target.fly(jobs)]).reshape(len(values), len(used), target.repeats)
    noisy = int((got.any(-1) != got.all(-1)).sum())
    bad = got.mean(-1) > 0.5
    flips = np.abs(np.diff(bad.astype(int), axis=0)).sum(0)
    # A flight has one edge if it goes from safe to failing once, on the way up.
    single = (flips == 0) | ((flips == 1) & bad[-1])
    out = {"setting": f"{f}:{k}", "unit": spec.UNITS.get((f, k), ""), "values": values, "flights": len(used),
           "repeats": target.repeats, "share_failing": [rate(int(b.sum()), len(used)) for b in bad],
           "flights_with_no_single_edge": int((~single).sum()), "settings_with_mixed_repeats": noisy,
           "flights_that_never_failed": int((~bad.any(0)).sum()), "flights_that_always_failed": int(bad.all(0).sum())}
    crossing = single & ~bad[0] & bad[-1]
    if (~single).mean() > 0.1:
        why = f"{int((~single).sum())} of {len(used)} flights go back and forth between safe and failing as {f}:{k} grows"
    elif crossing.sum() < 0.5 * len(used):
        why = f"only {int(crossing.sum())} of {len(used)} flights cross from safe to failing within the range swept"
    else:
        at = np.array([math.sqrt(values[i - 1] * values[i]) for i in np.argmax(bad[:, crossing], 0)])
        rng = np.random.default_rng(0)
        mid = [float(np.median(at[rng.integers(0, len(at), len(at))])) for _ in range(1000)]
        step = values[1] / values[0]
        return {**out, "justified": True, "median_edge": float(f"{np.median(at):.3g}"), "flights_crossing": int(crossing.sum()),
                "ci95": [float(f"{np.percentile(mid, 2.5) / math.sqrt(step):.3g}"), float(f"{np.percentile(mid, 97.5) * math.sqrt(step):.3g}")],
                "range": [float(f"{at.min():.3g}"), float(f"{at.max():.3g}")]}
    return {**out, "justified": False, "why": why}


# --- keeping what was found

def save(folder, target, goal, case, steps, sweep, found):
    """Writes one case. Returns case.json's content."""
    folder = Path(folder)
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    text = write(target, case["parts"])
    result, shown = target.record(folder / "faulted", text, case["seed"])
    control, plain = target.record(folder / "control", control_text(target, case["parts"]), case["seed"])
    x = {"format": FORMAT, "kind": target.kind, "goal": goal, "means": GOALS[goal], "scenario": text, "seed": case["seed"],
         "settings": case["parts"], "found_as": found, "target": target.describe(), "machine": machine(),
         "result": result, "control": control, "minimising": steps, "edge": sweep,
         "found_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    (folder / "case.json").write_text(json.dumps(x, indent=1, allow_nan=False) + "\n", encoding="utf-8")
    (folder / "report.html").write_text(render(x, shown, plain), encoding="utf-8")
    return x


def repeat(folder, target, tolerance=0.5):
    """Flies a saved case again. Returns (matches, rows of name, then, now)."""
    folder = Path(folder)
    x = json.loads((folder / "case.json").read_text(encoding="utf-8"))
    rows, ok = [], True
    for which, text in (("result", x["scenario"]), ("control", control_text(target, x["settings"]))):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            now, _ = target.record(Path(d) / "again", text, x["seed"])
        for k in ("replay_sha256", "unsafe", "misled", "stuck", "worst_m", "end_m"):
            if k not in x[which]:
                continue
            a, b = x[which][k], now[k]
            same = abs(a - b) <= max(tolerance, 1e-3 * abs(a)) if isinstance(a, float) else a == b
            ok &= bool(same)
            rows.append((f"{'faulted' if which == 'result' else 'control'} {k}", a, b, same))
    return ok, rows


def sweep_text(e):
    if e.get("justified"):
        return (f"On {e['flights_crossing']} of {e['flights']} flights there is one edge. The median flight fails above "
                f"{e['setting']} = {e['median_edge']} {e['unit']} (95% interval {e['ci95'][0]} to {e['ci95'][1]}; single flights "
                f"from {e['range'][0]} to {e['range'][1]}).")
    return f"No single edge is reported: {e['why']}."


def render(x, shown, plain):
    from ..reporting import PLAYER, document, esc, table, viewer
    r, c, e = x["result"], x["control"], x["edge"] or {}
    title = {"unsafe": "Navigation went unsafe", "misled": "Navigation was wrong and sure of itself",
             "stuck": "Navigation never recovered"}[x["goal"]]
    body = "<div class='cards'>" + "".join(f"<div class='card'><div class='label'>{esc(a)}</div><b>{esc(b)}</b></div>" for a, b in (
        ("Worst error", f"{r['worst_m']:.0f} m"), ("Same flight, no fault", f"{c['worst_m']:.1f} m"),
        ("Error at the end", f"{r['end_m']:.0f} m"), ("Unsafe from", "never" if r["unsafe_at_s"] is None else f"{r['unsafe_at_s']:.0f} s"))) + "</div>"
    body += f"<p>The failure: {esc(x['means'])}. Limit {x['target']['limit_m']:g} m.</p>"
    body += viewer(["With the fault", "The same flight without it"], "Replay", "Amber marks the fault. Time zero is take-off.")
    if e.get("values"):
        body += f"<h2>Where does it start to fail?</h2><p>{esc(sweep_text(e))}</p>" + table(
            [e["setting"], "Flights failing", "95% interval"],
            [[f"{v:g} {e['unit']}", f"{s['count']}/{s['flights']}", f"{100 * s['ci95'][0]:.0f}% to {100 * s['ci95'][1]:.0f}%"]
             for v, s in zip(e["values"], e["share_failing"])])
        body += (f"<p class='small'>{e['repeats']} flight{'s' if e['repeats'] > 1 else ''} per setting and seed. Settings whose repeats disagreed: "
                 f"{e['settings_with_mixed_repeats']}. Flights that switched more than once: {e['flights_with_no_single_edge']}.</p>")
    elif e:
        body += f"<h2>Where does it start to fail?</h2><p>{esc(sweep_text(e))}</p>"
    body += "<h2>How it was cut down</h2>" + table(["Step", "Scenario"], [["found", x["found_as"]]] + [[s["step"], s["now"]] for s in x["minimising"]])
    body += f"""<h2>Fly it again</h2><pre>deadreckon hunt repeat {esc('CASE_FOLDER')}</pre>
<p>Kind of test: <strong>{esc(x['kind'])}</strong>. This is a simulation. It shows what this software did with these inputs, not what a
real aircraft would do.</p><details><summary>Scenario, seed and versions</summary><pre>{esc(json.dumps({k: x[k] for k in
        ('scenario', 'seed', 'target', 'machine', 'found_utc')}, indent=1))}</pre></details>"""
    about = [f"{x['scenario']}, seed {x['seed']}", f"No fault, seed {x['seed']}"]
    rows = [{**p, "unsafe_at": q["unsafe_at_s"], "about": a} for p, q, a in ((shown, r, about[0]), (plain, c, about[1]))]
    return document(title, x["kind"], x["scenario"], body, {"shown": rows}, """
const label='95% radius claimed (m)';
function replay(i){const s=data.shown[i];return {t:s.t,p:s.p,q:s.q,scale:s.scale,label,on:s.on,off:s.off,events:[{at:s.unsafe_at,label:'Unsafe'}],about:s.about};}
""" + PLAYER)


def hunt(target, goal, budget, out, name="hunt-1", keep=5, say=print):
    """The whole thing. Returns the saved cases."""
    out, began = Path(out), time.time()
    out.mkdir(parents=True, exist_ok=True)
    say(f"Searching {budget} {target.kind} flights for: {GOALS[goal]}", flush=True)
    failures, log = search(target, goal, budget, name, say=say)
    # One case per kind of failure: the mildest of each set of faults, minimised, then grouped again.
    first = {}
    for f in failures:
        first.setdefault(f["kinds"], f)
    cases, seen = [], set()
    for f in sorted(first.values(), key=lambda f: (len(f["kinds"]), f["size"])):
        if len(cases) >= keep:
            break
        say(f"  minimising {f['text']}", flush=True)
        parts, steps = minimise(target, goal, f["parts"], f["seed"])
        if parts is None:
            log.setdefault("did_not_repeat", []).append({"scenario": f["text"], "seed": f["seed"]})
            continue
        if kinds(target, parts) in seen:
            continue
        seen.add(kinds(target, parts))
        sweep = edge(target, goal, parts, f"{name}/edge")
        case = save(out / f"case-{len(cases) + 1}-{'-'.join(kinds(target, parts))}", target, goal, {"parts": parts, "seed": f["seed"]}, steps, sweep, f["text"])
        cases.append(case)
        say(f"  case {len(cases)}: {case['scenario']} (seed {case['seed']}), worst error {case['result']['worst_m']:.0f} m. {sweep_text(sweep)}", flush=True)
    x = {"format": FORMAT, "kind": target.kind, "name": name, "goal": goal, "target": target.describe(), "machine": machine(),
         "search": log, "failures": [{k: f[k] for k in ("text", "seed", "size", "result")} for f in failures],
         "cases": [{k: c[k] for k in ("scenario", "seed", "result", "control", "edge")} for c in cases],
         "wall_s": round(time.time() - began, 1)}
    (out / "hunt.json").write_text(json.dumps(x, indent=1, allow_nan=False) + "\n", encoding="utf-8")
    return cases


# --- command line

def add_arguments(p):
    sub = p.add_subparsers(dest="step", required=True)
    r = sub.add_parser("run", help="search, minimise, map and save")
    r.add_argument("--target", default="monitored_ekf", help="a reference filter, file.py:Class, package.module:Class, "
                   "ardupilot-plane, ardupilot-copter, px4-plane or px4-copter")
    r.add_argument("--goal", default="misled", choices=sorted(GOALS), help="what counts as a failure (default misled)")
    r.add_argument("--budget", type=int, default=1000, help="faulted flights to spend on the search (default 1000)")
    r.add_argument("--name", default="hunt-1", help="names the random draws; the same name repeats the same search")
    r.add_argument("--keep", type=int, default=5, help="how many different failures to minimise and save")
    r.add_argument("--limit", type=float, default=50.0)
    r.add_argument("--workers", type=int)
    r.add_argument("--binary", help="your own ArduPilot SITL binary")
    r.add_argument("--source", help="your own PX4-Autopilot source tree")
    r.add_argument("--out", default="hunt", metavar="DIR")
    q = sub.add_parser("repeat", help="fly a saved case again; exits 2 if it differs")
    q.add_argument("case", metavar="CASE_DIR")
    q.add_argument("--target", help="fly it on something else, such as a newer version")
    q.add_argument("--workers", type=int)
    q.add_argument("--binary")
    q.add_argument("--source")


def _target(a, name, limit):
    if name.startswith(("ardupilot-", "px4-")):
        from .hunt_autopilot import Autopilot
        return Autopilot(name, limit, a.workers, binary=a.binary, source=a.source)
    from .seal import load
    load(name)
    return Navigation(name, limit, a.workers)


def main(a) -> int:
    if a.step == "run":
        with _target(a, a.target, a.limit) as target:
            cases = hunt(target, a.goal, a.budget, a.out, a.name, a.keep)
        print(f"{len(cases)} cases saved in {a.out}" if cases else "No failure found within this budget. That is not proof that there is none.")
        return 0
    x = json.loads((Path(a.case) / "case.json").read_text(encoding="utf-8"))
    with _target(a, a.target or x["target"]["estimator"], x["target"]["limit_m"]) as target:
        ok, rows = repeat(a.case, target, getattr(target, "tolerance", 0.5))
    for name, was, now, same in rows:
        print(f"  {'same  ' if same else 'DIFFERS'}  {name:24} {was}  {now}")
    print("Repeated." if ok else "This run differs from the saved case.")
    return 0 if ok else 2
