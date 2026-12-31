"""Searches for ways to make a navigation system fail, shrinks what it finds, and estimates where safety ends.

1. Explore   random attacks, combinations, conditions and settings, each beside a clean control flight.
2. Shrink    drop every part of a failing case that isn't needed, then weaken what is left.
3. Confirm   fly it again, by the slow sealed path or as repeated autopilot flights.
4. Boundary  fly a range of strengths on seeds the search never saw, and say how often each fails. A boundary
             is only given if the results support one. docs/hunting.md has the rules.
"""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path

from ..rng import Stream
from ..threats import spec
from . import autopilot, cases, engine
from .judge import Limits

KINDS = {"unsafe": "error beyond the limit during the attack",
         "misled": "error beyond the limit while the system's own 95% bound said it was within it",
         "stuck": "still beyond the limit after genuine GPS returned",
         "false_alarm": "declared spoofing before there was any"}
# The one number that says how strong an attack is.
KNOB = {"jump": "size", "drift": "speed", "altitude": "speed", "replay": "delay", "gyro_bias": "size", "accel_bias": "size",
        "gyro_scale": "size", "gyro_stuck": "lasts", "imu_noise": "times", "baro_offset": "size", "compass_offset": "size"}
FAST = tuple(f for f in KNOB if f not in spec.NOT_FAST) + ("loss",)
# Settings worth varying on each autopilot, with values other than the default. From each project's own parameter lists.
SETTINGS = {"px4": {"EKF2_GPS_P_GATE": (3, 10), "EKF2_GPS_V_GATE": (3, 10), "EKF2_HGT_REF": (0,)},
            "ardupilot": {"EK3_GLITCH_RAD": (10, 50), "EK3_POS_I_GATE": (300, 1000), "EK3_SRC1_POSZ": (3,)}}
# The fast simulator's IMU is tactical grade: a bias worth degrees per second would only prove the obvious.
FAST_TOP = {("gyro_bias", "size"): 2000.0}
Z95, Z99 = 1.959964, 2.575829


def wilson(k, n, z=Z95):
    p, z2 = k / n, z * z
    mid, half = p + z2 / (2 * n), z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n))
    return max(0.0, (mid - half) / (1 + z2 / n)), min(1.0, (mid + half) / (1 + z2 / n))


# --- picking up an interrupted autopilot hunt

class Log:
    """Every flight's result, in the order the hunt asked for it. The same hunt with the same results asks for the same
    flights, so replaying this file brings an interrupted hunt back to where it stopped."""

    def __init__(self, path, about):
        self.path, self.about, self.n, self.known, self.began = Path(path), json.loads(json.dumps(about)), -1, {}, time.time()
        self.before = {"flights": 0, "failed": 0, "wall_s": 0.0}
        lines = []
        for line in self.path.read_text(encoding="utf-8").splitlines() if self.path.exists() else ():
            try:
                lines.append(json.loads(line))
            except ValueError:
                break  # cut off while it was being written
        self.sessions = sum("hunt" in x for x in lines) + 1
        at = 0.0
        for x in lines:
            if "hunt" in x:
                if x["hunt"] != self.about:
                    raise ValueError(f"{self.path} belongs to an unfinished hunt with other settings or software. "
                                     "Give another --out, or delete that file to start again.")
                self.before["wall_s"], at = self.before["wall_s"] + at, 0.0
            elif "batch" in x:
                self.known[x["batch"], x["kind"], x["i"]] = x
                self.before["flights"] += 1
                self.before["failed"] += x["result"] is None
                at = x["at"]
        self.before["wall_s"] += at
        self.path.write_text("".join(json.dumps(x) + "\n" for x in [*lines, {"hunt": self.about}]), encoding="utf-8")

    def batch(self, cases, controls):
        """What is already known about the next batch: (results by index, control results by key)."""
        self.n += 1
        self.asked = {"case": json.loads(json.dumps(cases)), "control": json.loads(json.dumps(controls))}
        got = {"case": {}, "control": {}}
        for kind, what in self.asked.items():
            for i, w in enumerate(what):
                x = self.known.get((self.n, kind, i))
                if x and x["what"] != w:
                    raise ValueError(f"{self.path} doesn't fit this hunt. Delete it to start again.")
                if x:
                    got[kind][i] = x["result"]
        return got["case"], {controls[i]: r for i, r in got["control"].items()}

    def add(self, kind, i, result):
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"batch": self.n, "kind": kind, "i": i, "what": self.asked[kind][i], "result": result,
                                "at": round(time.time() - self.began, 1)}) + "\n")


# --- what is being tested

class Fast:
    """A navigation estimator in the fast simulator."""
    kind, digits, families, settings = "navigation-only", 3, FAST, {}

    def __init__(self, name, limits, workers=None, say=print):
        self.name, self.limits, self.workers, self.runs, self.cost = name, limits, workers, 0, 0.0

    def fly(self, todo):
        """[(outcome, control)] for [(attack, seed, settings)]."""
        need = list(dict.fromkeys((engine.control_of(a), s) for a, s, _ in todo))
        out, spent = engine.fly_many([self.name], need + [(a, s) for a, s, _ in todo], self.limits, self.workers)
        self.runs, self.cost = self.runs + spent["runs"], self.cost + spent["cpu_s"]
        control = dict(zip(need, out[self.name]))
        return [(r, control[engine.control_of(a), s]) for (a, s, _), r in zip(todo, out[self.name][len(need):])]

    def each(self, job, todo):
        """Runs investigations side by side, one process each."""
        if not todo:
            return
        with engine.pool(min(len(todo), self.workers or max(1, (os.cpu_count() or 2) - 1))) as ex:
            for got, runs, cost in ex.map(_alone, [(self.name, self.limits, job, a) for a in todo]):
                self.runs, self.cost = self.runs + runs, self.cost + cost
                yield got

    def check(self, attack):
        spec.Attack(attack)

    def describe(self):
        return {"target": self.name, "source_sha256": cases.source_sha256(self.name)}


class Real:
    """An autopilot in its own simulator. Noisy, so a failure must happen twice to count while shrinking."""
    kind, digits = "autopilot", 2

    def __init__(self, name, limits, workers=2, say=print, params=None):
        self.target, self.limits, self.workers, self.say, self.runs = autopilot.Target(name, params), limits, workers or 2, say, 0
        self.name, self.cost, self.lost, self.stalls, self.log = name, 0.0, 0, 0, None
        self.settings = SETTINGS[self.target.autopilot]
        self.families = tuple(f for f in KNOB if f in autopilot.HERE) + ("loss",)
        if self.target.autopilot == "px4":
            self.families = tuple(f for f in self.families if f not in ("gyro_bias", "accel_bias"))

    def fly(self, todo):
        out, controls, spent = autopilot.fly(self.target, todo, self.limits, self.workers, log=self.log)
        self.runs, self.cost = self.runs + spent["runs"], self.cost + spent["wall_s"]
        self.lost, self.stalls = self.lost + spent["failed_to_fly"], self.stalls + spent["simulator_stalls_discarded"]
        return [(r, controls[engine.control_of(a), str(s), tuple(x)]) for (a, s, x), r in zip(todo, out)]

    def each(self, job, todo):
        for a in todo:  # each one already flies side by side
            yield job(self, *a)

    def check(self, attack):
        self.target.check(attack)

    def describe(self):
        return self.target.describe()


def failed(pair, kind):
    """Whether an attacked flight failed while its control did not. None if either could not be flown."""
    r, c = pair
    if r is None or c is None:
        return None
    return bool(r.get(kind)) and not c.get(kind)


# --- explore

def _draw(u, family, k, fast=True):
    """A value for one setting from u in [0, 1). Strengths are spread over orders of magnitude, not evenly."""
    default, lo, hi = spec.FAMILIES[family][k]
    hi = FAST_TOP.get((family, k), hi) if fast else hi
    if k == "axis":
        return float(int(u * 3)) if fast else 0.0
    if k == "heading":
        return round(u * 360)
    if lo < 0:  # a strength in either direction
        size = hi * 10 ** (-2.5 * abs(2 * u - 1))
        return float(f"{math.copysign(size, u - 0.5):.3g}")
    lo = max(lo, hi * 1e-3)
    return float(f"{lo * (hi / lo) ** u:.3g}")


def propose(rng, tester):
    """A random (attack, settings). One attack or two at once, often in unusual conditions."""
    for _ in range(1000):
        u = rng.uniform(40)
        names = [tester.families[int(u[0] * len(tester.families))]]
        if u[1] < 0.35:
            names.append(tester.families[int(u[2] * len(tester.families))])
        parts, i = {}, 3
        for f in dict.fromkeys(names):
            parts[f] = {}
            for k, v in spec.FAMILIES[f].items():
                keep = f in ("drift", "altitude") and k == "cap" and u[i] < 0.5 or f == "loss" and u[i] < 0.6
                parts[f][k] = v[0] if keep else _draw(u[i + 1], f, k, tester.kind != "autopilot")
                i += 2
        if len(parts) == 2 and {"jump", "drift"} == set(parts):
            parts["drift"]["heading"] = parts["jump"]["heading"]
        if u[30] < 0.6:
            how = parts["flight"] = {}
            if tester.kind == "autopilot":
                if tester.target.autopilot == "ardupilot":
                    how["wind"] = round(12 * u[31])
                how["length"] = round(60 + 180 * u[32])
            else:
                how.update(gust=round(4 * u[31], 2), speed=round(30 + 50 * u[33]) if u[34] < 0.5 else 0.0,
                           imu=float(f"{10 ** (0.7 * u[35]):.2g}"), length=round(30 + 270 * u[32]))
        settings = ()
        if tester.settings and u[36] < 0.3:
            name = list(tester.settings)[int(u[37] * len(tester.settings))]
            options = tester.settings[name]
            settings = ((name, options[int(u[38] * len(options))]),)
        try:
            attack = spec.canonical(spec.write(parts))
            tester.check(attack)
            return attack, settings
        except ValueError:
            continue
    raise RuntimeError("could not propose a valid attack")


def explore(tester, n, seed, say):
    rng, todo = Stream(seed, "hunt"), []
    for i in range(n):
        attack, settings = propose(rng, tester)
        todo.append((attack, f"{seed}-explore-{i}" if tester.kind != "autopilot" else str(1 + i % 5), settings))
    say(f"Flying {n} random attacks, each with a clean control.")
    return list(zip(todo, tester.fly(todo)))


# --- shrink

def knob(attack):
    """(family, setting) that says how strong this attack is, or None."""
    p = spec.parse(attack)
    if set(p) == {"flight"}:  # nothing but conditions: whichever one is unusual
        return next((("flight", k) for k in ("imu", "gust", "wind", "speed") if p["flight"][k] != spec.FAMILIES["flight"][k][0]), None)
    for f in p:
        if f == "loss":
            return "flight", "length"
        if f in KNOB:
            return (f, "cap") if p[f].get("cap") else (f, KNOB[f])
    return None


def with_value(attack, where, value):
    p = spec.parse(attack)
    p.setdefault(where[0], {k: v[0] for k, v in spec.FAMILIES[where[0]].items()})[where[1]] = value
    return spec.write(p)


def shrink(tester, case, kind, floor=1e-3):
    """The simplest and weakest version of a case that still fails in the same way on the same seed."""
    attack, seed, settings = case
    repeats = 2 if tester.kind == "autopilot" else 1

    def fails(options):
        got = tester.fly([(a, seed, s) for a, s in options for _ in range(repeats)])
        got = [failed(g, kind) for g in got]
        return [all(x is True for x in got[i:i + repeats]) for i in range(0, len(got), repeats)]

    def simpler(attack, settings):
        p, out = spec.parse(attack), []
        attacks = [f for f in p if f != "flight"]
        for f in p if attacks else ():
            if f == "flight" or len(attacks) > 1:
                out.append((spec.write({k: v for k, v in p.items() if k != f}), settings))
        strength = knob(attack)
        for f in p:
            for k, (default, _, _) in spec.FAMILIES[f].items():
                if p[f][k] != default and (f, k) != strength:
                    out.append((spec.write({**p, f: {**p[f], k: default}}), settings))
        out += [(attack, tuple(x for x in settings if x != drop)) for drop in settings]
        return out

    while True:
        options = simpler(attack, settings)
        good = [o for o, bad in zip(options, fails(options)) if bad] if options else []
        if not good:
            break
        attack, settings = min(good, key=lambda o: (len(spec.parse(o[0])), len(o[0]), len(o[1])))
    where = knob(attack)
    value = spec.parse(attack).get(where[0], {}).get(where[1]) if where else None
    if value:
        # Bisect on a log scale. This finds a failing value with a passing one just below it: an edge for this
        # flight, not a boundary for all of them.
        sign, hi, lo = math.copysign(1, value), abs(value), abs(value) * floor
        lowest = max(spec.FAMILIES[where[0]][where[1]][1], 0)
        lo = max(lo, lowest, 5.0 if where == ("flight", "length") else 0)
        probes = 3 if tester.kind == "autopilot" else 9
        first = True
        while hi / lo > (1.02 if tester.kind != "autopilot" else 1.15):
            between = [lo * (hi / lo) ** ((i + 1) / (probes + 1)) for i in range(probes)]
            if where == ("flight", "length"):
                between = sorted({float(round(v)) for v in between} - {lo, hi})
            tries = ([lo] if first else []) + between
            if not tries:
                break
            bad = fails([(with_value(attack, where, sign * v), settings) for v in tries])
            weakest = next((v for v, x in zip(tries, bad) if x), hi)
            lo, hi, first = max([v for v in tries if v < weakest], default=lo), weakest, False
            if hi <= lo:
                break
        step = 10 ** (math.floor(math.log10(hi)) - tester.digits + 1)
        tidy = min(math.ceil(hi / step - 1e-9) * step, abs(value))
        for v in (tidy, hi):  # a rounder number, if it fails too
            smaller = with_value(attack, where, sign * float(f"{v:.6g}"))
            if fails([(smaller, settings)])[0]:
                attack = smaller
                break
    return attack, seed, settings


# --- boundary

def assess(rows):
    """What a table of [value, failures, flights] supports. Values are strengths, in increasing order."""
    rows = [r for r in rows if r[2]]
    ci = [wilson(k, n) for _, k, n in rows]
    wide = [wilson(k, n, Z99) for _, k, n in rows]
    out = {"verdict": "undetermined", "safe_up_to": None, "unsafe_from": None}
    down = [(rows[i][0], rows[j][0]) for i in range(len(rows)) for j in range(i + 1, len(rows)) if wide[i][0] > wide[j][1]]
    if down:
        return {**out, "verdict": "non-monotonic", "less_at_higher_strength": list(down[0]),
                "why": f"failures were significantly rarer at {down[0][1]:g} than at {down[0][0]:g}, so there is no single boundary"}
    safe = [i for i, c in enumerate(ci) if c[1] < 0.5]
    unsafe = [i for i, c in enumerate(ci) if c[0] > 0.5]
    if not unsafe:
        most = max((c[1] for c in ci), default=1.0)
        return {**out, "verdict": "no boundary found", "safe_up_to": rows[safe[-1]][0] if safe else None,
                "why": f"no strength tested fails in most flights (highest upper 95% bound {most:.0%})"}
    if not safe:
        return {**out, "verdict": "no safe strength found", "unsafe_from": rows[unsafe[0]][0],
                "why": "even the weakest strength tested fails too often"}
    a, b = rows[safe[-1]][0], rows[unsafe[0]][0]
    if a >= b:
        return {**out, "why": "the results contradict each other"}
    out.update(safe_up_to=a, unsafe_from=b)
    rare = [v for (v, k, n) in rows if k / n <= 0.1 and v <= a]
    usual = [v for (v, k, n) in rows if k / n >= 0.9 and v >= b]
    out["from_rare_to_usual"] = [rare[-1] if rare else None, usual[0] if usual else None]
    spread = usual[0] / rare[-1] if rare and usual else math.inf
    out["verdict"] = "sharp" if spread <= 1.5 else "gradual"
    out["why"] = (f"half of flights fail at some strength between {a:g} and {b:g} (95% confidence at each end)" +
                  ("" if spread <= 1.5 else "; the change is gradual, so do not read this as a safe limit"))
    return out


def boundary(tester, attack, settings, kind, seed, flights=40, points=9, refine=4):
    """Failure rate against strength, on seeds the search did not use."""
    where = knob(attack)
    now = spec.parse(attack).get(where[0], {}).get(where[1]) if where else None
    if not now:
        return None
    sign, now = math.copysign(1, now), abs(now)
    top = spec.FAMILIES[where[0]][where[1]][2]
    length = where == ("flight", "length")
    if length and tester.kind == "autopilot":
        top = 240.0
    lo, hi = max(now / 8, 5.0 if length else spec.FAMILIES[where[0]][where[1]][1]), min(now * 8, top)
    tidy = (lambda v: float(round(v))) if length else (lambda v: min(max(float(f"{v:.3g}"), lo), hi))
    grid = sorted({tidy(lo * (hi / lo) ** (i / (points - 1))) for i in range(points)})
    seeds = [f"{seed}-boundary-{i}" if tester.kind != "autopilot" else str(100 + i) for i in range(flights)]
    results = {}

    def sweep(values):
        todo = [(with_value(attack, where, sign * v), s, settings) for v in values for s in seeds]
        got = [failed(g, kind) for g in tester.fly(todo)]
        for i, v in enumerate(values):
            results[v] = got[i * len(seeds):(i + 1) * len(seeds)]

    rows = lambda: [[v, sum(x is True for x in results[v]), sum(x is not None for x in results[v])] for v in sorted(results)]
    sweep(grid)
    for _ in range(refine):
        a = assess(rows())
        lo, hi = a["safe_up_to"], a["unsafe_from"]
        if a["verdict"] not in ("sharp", "gradual") or hi / lo < 1.08:
            break
        new = sorted({tidy(lo * (hi / lo) ** (i / 4)) for i in (1, 2, 3)} - set(results))
        if not new:
            break
        sweep(new)
    # The same flight failing at one strength and surviving a stronger one is non-monotonic, however few do it.
    order = sorted(results)
    flips = sum(any(a is True and b is False for a, b in zip(run, run[1:])) for run in zip(*(results[v] for v in order)))
    return {"setting": ":".join(where), "unit": spec.UNITS.get(where, ""), "sign": sign, "flights_per_strength": flights,
            "rows": [{"strength": v, "failed": k, "flights": n, "rate": k / n if n else None, "ci95": list(wilson(k, n)) if n else None}
                     for v, k, n in rows()],
            **assess(rows()), "seeds_that_fail_then_survive_a_stronger_attack": flips}


# --- all together

def _investigate(tester, start, kind, seed, flights, points, refine):
    """Shrinks, confirms and measures one failing case. Returns (finding, case file), or a message if it was a fluke."""
    case = shrink(tester, start, kind)
    r, c = tester.fly([case])[0]
    if not failed((r, c), kind):
        return f"  dropped: {case[0]} did not fail when flown once more"
    file = cases.make(tester.name, *case, r, c, tester.limits, kind, describe=tester.describe(),
                      note=f"Found by `deadreckon hunt`, search seed {seed}, from: {start[0]}")
    if tester.kind == "navigation-only":  # confirm by the separate-process path, one measurement at a time
        again, file["replay_sha256"] = cases.sealed(tester.name, case[0], case[1], tester.limits)
        differences = cases.compare(file, again)
        if differences:
            raise RuntimeError(f"the batched and sealed runs disagree on {case[0]}: {differences}")
        file["confirmed"] = "sealed run agrees"
    else:
        more = [failed(p, kind) for p in tester.fly([case] * 5)]
        file["confirmed"] = f"{sum(x is True for x in more)} of {sum(x is not None for x in more)} repeats fail"
    family = sorted(set(spec.parse(case[0])) - {"flight"}) or ["conditions"]
    return {"failure": kind, "family": family, "attack": case[0], "seed": case[1], "settings": dict(case[2]),
            "found_as": start[0], "confirmed": file["confirmed"], "result": r,
            "boundary": boundary(tester, case[0], case[2], kind, seed, flights, points, refine)}, file


def _alone(args):
    """Runs one investigation in a worker process, and brings back what it cost."""
    name, limits, job, a = args
    t = Fast(name, limits, 1)
    return job(t, *a), t.runs, t.cost


def hunt(tester, out, n=400, seed="1", kinds=("misled", "unsafe"), flights=40, say=print, points=9, refine=4):
    """Runs the whole search and writes `hunt.json` and one case file per finding into `out`."""
    out, began = Path(out), time.time()
    out.mkdir(parents=True, exist_ok=True)
    if tester.kind == "autopilot":
        log = out / "flights.jsonl"
        if (out / "hunt.json").exists():  # the last hunt here finished, so this is a new one
            (out / "hunt.json").unlink()
            log.unlink(missing_ok=True)
        tester.log = Log(log, {"target": tester.describe(), "limits": vars(tester.limits), "attacks": n, "seed": str(seed), "kinds": kinds,
                               "flights": flights, "points": points, "refine": refine, "versions": cases.versions()})
        before = tester.log.before
        tester.runs, tester.lost, tester.cost = before["flights"], before["failed"], before["wall_s"]
        if before["flights"]:
            say(f"Continuing an interrupted hunt: {before['flights']} flights are already done.")
    tried = explore(tester, n, seed, say)
    flown = [(c, p) for c, p in tried if None not in p]
    # A control that fails is a finding too: the conditions were enough, with no attack.
    alone = [((engine.control_of(a), s, x), (c, {})) for (a, s, x), (_, c) in flown if engine.control_of(a) != engine.CONTROL]
    dirty = sum(bool(c["unsafe"]) for _, (_, c) in flown)
    by_family = {}
    for (attack, _, _), pair in flown:
        name = "+".join(f for f in spec.parse(attack) if f != "flight")
        row = by_family.setdefault(name, {"flights": 0, **{k: 0 for k in KINDS}})
        row["flights"] += 1
        for k in KINDS:
            row[k] += failed(pair, k) is True
    say(f"{len(flown)} flown. " + ", ".join(f"{k} {sum(r[k] for r in by_family.values())}" for k in KINDS) +
        f". Unsafe controls: {dirty}.")
    found, reports = [], []
    for kind in kinds:
        hits = [(c, p) for c, p in flown + alone if failed(p, kind)]
        # The mildest failures first: they say most about where safety ends.
        hits.sort(key=lambda h: (len(spec.parse(h[0][0])), h[1][0]["severity"]))
        mildest = {}
        for case, _ in hits:
            mildest.setdefault(frozenset(spec.parse(case[0])) - {"flight"} or frozenset({"conditions"}), case)
        known = []
        for size in (1, 2):  # single causes first, then only the combinations they do not explain
            wave = [(f, c) for f, c in sorted(mildest.items(), key=lambda x: sorted(x[0]))
                    if len(f) == size and not any(k <= f for k in known)]
            for got in tester.each(_investigate, [(c, kind, str(seed), flights, points, refine) for _, c in wave]):
                if isinstance(got, str):
                    say(got)
                elif not any(x["failure"] == kind and x["family"] == got[0]["family"] for x in found):
                    found.append(got[0])
                    reports.append(got[1])
                    known.append(frozenset(got[0]["family"]))
                    edge = got[0]["boundary"]
                    say(f"  {kind}: {got[0]['attack']}{' ' + str(got[0]['settings']) if got[0]['settings'] else ''} "
                        f"(seed {got[0]['seed']}), {got[0]['confirmed']}" + (f"\n    {edge['verdict']}: {edge['why']}" if edge else ""))
    findings = []
    for i, (finding, file) in enumerate(zip(found, reports), 1):
        name = f"{i:02d}-{finding['failure']}-{'-'.join(finding['family'])}.json"
        (out / name).write_text(json.dumps(file, indent=1) + "\n", encoding="utf-8")
        findings.append({"case": name, **finding})
    report = {"format": cases.FORMAT, "simulator": tester.kind, "target": tester.describe(), "limits": vars(tester.limits),
              "search_seed": str(seed), "attacks_tried": n, "attacks_flown": len(flown), "unsafe_controls": dirty,
              "by_family": by_family, "findings": findings, "runs": tester.runs, "versions": cases.versions(),
              "cost": {"cpu_s" if tester.kind == "navigation-only" else "flight_wall_s": round(tester.cost, 1),
                       "wall_s": round(time.time() - began, 1)}}
    if tester.kind == "autopilot":
        report.update(could_not_fly=tester.lost, simulator_stalls_discarded=tester.stalls, sessions=tester.log.sessions)
        report["cost"]["wall_s"] = round(report["cost"]["wall_s"] + before["wall_s"], 1)
    (out / "hunt.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return report


def tester(name, limits=Limits(), workers=None, say=print, params=None):
    return Real(name, limits, workers, say, params) if cases.is_autopilot(name) else Fast(name, limits, workers, say)
