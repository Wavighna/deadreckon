"""Step through a release comparison, flight by flight, in one offline page.

    python -m deadreckon.bench.explore trace before --estimator nav.py:Old     (writes before/traces.json)
    python -m deadreckon.bench.explore trace after  --estimator nav.py:New
    python -m deadreckon.bench.explore build before after --out explorer.html

`before` and `after` are folders written by `deadreckon gate record`. Those keep verdicts judged at 5 Hz, but
only a 1 Hz replay, and only of flights that failed. `trace` flies the recorded flights again, keeps every 5 Hz
sample, and refuses unless each one reproduces its recording. `build` works without traces, and then says what
is unknown. It never works out a 5 Hz event from a 1 Hz replay. See docs/release-explorer.md.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

import numpy as np

from .. import threats
from ..env import simulate
from ..reporting import document, esc
from ..rng import SIM_VERSION
from . import gate, verdict
from .seal import EstimatorFailed, drive

TRACE_FORMAT = 1
SERIES = ("across", "up", "across_bound", "up_bound")  # m; `up` is the size of the vertical error
SECOND = verdict.RUN  # samples in a row that make "for a second"
AXES = (("across", "Horizontal", "unsafe", "unsafe_at_s", "misled"),
        ("up", "Vertical", "unsafe_vertical", "unsafe_vertical_at_s", "misled_vertical"))
CHANGES = {"new": "New failure", "fixed": "Fixed", "both": "Unsafe in both", "safe": "Safe in both", "unknown": "Unknown"}


# --- reading files strictly

def _json(path):
    def no(x):
        raise ValueError(f"{path}: {x} is not a number this report can use")
    try:
        x = json.loads(Path(path).read_text(encoding="utf-8"), parse_constant=no)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as e:
        raise ValueError(f"{path} is not readable JSON: {e}") from None
    if not isinstance(x, dict):
        raise ValueError(f"{path} must hold a JSON object")
    return x


def _number(x, what, least=0.0, none=False):
    if x is None and none:
        return
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not abs(x) <= 1e300 or x < least:
        raise ValueError(f"{what} must be a number of at least {least:g}, not {x!r}")


def load(folder):
    """(recording, replays, traces or None), checked. A field that is absent stays absent; a wrong one is refused."""
    folder = Path(folder)
    rec, replays = _json(folder / "recording.json"), _json(folder / "replays.json")
    if rec.get("format") != gate.FORMAT:
        raise ValueError(f"{folder} is not a recording this version can read")
    if rec.get("kind") != "navigation-only":
        raise ValueError(f"{folder}: only navigation-only estimator recordings can be explored")
    for k, kind in (("label", str), ("estimator", str), ("sim_version", str), ("flights", list), ("cases", list), ("seeds", list),
                    ("deadreckon", str), ("python", str), ("numpy", str), ("platform", str)):
        if not isinstance(rec.get(k), kind):
            raise ValueError(f"{folder}: the recording's {k} is missing or malformed")
    if not all(isinstance(x, str) for x in rec["cases"] + rec["seeds"]):
        raise ValueError(f"{folder}: scenarios and seeds must be text")
    if not isinstance(rec.setdefault("source_sha256", None), (str, type(None))):
        raise ValueError(f"{folder}: source_sha256 is malformed")
    _number(rec.get("limit_m"), f"{folder}: limit_m", 1e-9)
    _number(rec.get("limit_vertical_m"), f"{folder}: limit_vertical_m", 1e-9, none=True)
    for r in rec["flights"]:
        if not isinstance(r, dict) or not all(isinstance(r.get(k), str) for k in ("case", "seed", "replay_sha256", "status")):
            raise ValueError(f"{folder}: a flight has no scenario, seed, status or replay hash")
        k = f"{folder}: {gate.key(r)}"
        if r["status"] not in ("flown", "crashed"):
            raise ValueError(f"{k}: unknown status {r['status']!r}")
        for name in ("unsafe", "misled"):
            if not isinstance(r.get(name), bool):
                raise ValueError(f"{k}: {name} must be true or false")
        for name in ("unsafe_vertical", "misled_vertical", "unsafe_either"):
            if r.get(name) is not None and not isinstance(r[name], bool):
                raise ValueError(f"{k}: {name} must be true, false or absent")
        if r["status"] == "crashed":
            continue
        _number(r.get("worst_m"), f"{k}: worst_m")
        if not isinstance(r.get("false_alarm"), bool) or r.get("detection") not in (None, *verdict.OUTCOMES[1:]):
            raise ValueError(f"{k}: its detection result is missing or malformed")
        if r.get("detection") == "detected":
            _number(r.get("latency_s"), f"{k}: latency_s")
        if r.get("unsafe_vertical") is not None and rec.get("limit_vertical_m") is None:
            raise ValueError(f"{k}: a vertical verdict without a vertical limit")
        for _, _, bad, at, _ in AXES:
            _number(r.get(at), f"{k}: {at}", 1 / verdict.HZ, none=True)
            if r.get(at) is not None and abs(r[at] * verdict.HZ - round(r[at] * verdict.HZ)) > 1e-6:
                raise ValueError(f"{k}: {at} is not the time of a {verdict.HZ} Hz sample")
            if bool(r.get(bad)) != (r.get(at) is not None):
                raise ValueError(f"{k}: {bad} and {at} contradict each other")
    keys = {gate.key(r) for r in rec["flights"]}
    for k, s in replays.items():
        if k not in keys:
            raise ValueError(f"{folder}: a replay belongs to no flight: {k}")
        if s is not None:
            _check_replay(f"{folder}: replay of {k}", s)
    path = folder / "traces.json"
    traces = _json(path) if path.exists() else None
    if traces is not None:
        _check_traces(folder, rec, replays, traces)
    return rec, replays, traces


def _check_replay(what, s):
    n = len(s["t"]) if isinstance(s, dict) and isinstance(s.get("t"), list) else 0
    if not n or any(not isinstance(s.get(k), list) or len(s[k]) != n for k in ("p", "q", "scale")):
        raise ValueError(f"{what}: its lists are missing or differ in length")
    for i, t in enumerate(s["t"]):
        _number(t, f"{what}: time")
        if abs(t - (i + 1)) > 1e-6:
            raise ValueError(f"{what}: it is not one sample a second")
    for k in ("p", "q"):
        for v in s[k]:
            if not isinstance(v, list) or len(v) != 3:
                raise ValueError(f"{what}: a position needs three numbers")
            for x in v:
                _number(x, f"{what}: position", -math.inf)
    for x in s["scale"]:
        _number(x, f"{what}: claimed radius")
    for k in ("on", "off"):
        _number(s.get(k), f"{what}: {k}")


def _check_traces(folder, rec, replays, x):
    what = f"{folder}/traces.json"
    if x.get("format") != TRACE_FORMAT or x.get("kind") != "estimator-traces":
        raise ValueError(f"{what} is not a trace file this version can read")
    if x.get("hz") != verdict.HZ:
        raise ValueError(f"{what}: events need {verdict.HZ} Hz samples, and this holds {x.get('hz')!r} Hz")
    if x.get("recording_sha256") != _digest(folder):
        raise ValueError(f"{what} was made from a different recording; run trace again")
    n, flights = x.get("samples"), x.get("flights")
    if isinstance(n, bool) or not isinstance(n, int) or n < SECOND or not isinstance(flights, dict):
        raise ValueError(f"{what}: samples or flights is malformed")
    if set(flights) != {gate.key(r) for r in rec["flights"]}:
        raise ValueError(f"{what}: it does not hold exactly the recorded flights")
    for r in rec["flights"]:
        k, s = gate.key(r), flights[gate.key(r)]
        if (s is None) != (r["status"] == "crashed"):
            raise ValueError(f"{what}: {k}: only a crashed flight has no trace")
        if s is None:
            continue
        if not isinstance(s, dict) or any(not isinstance(s.get(a), list) or len(s[a]) != n for a in SERIES):
            raise ValueError(f"{what}: {k}: each series needs {n} samples")
        for a in SERIES:
            for v in s[a]:
                _number(v, f"{what}: {k}: {a}", none=True)
        for a in ("on", "off"):
            _number(s.get(a), f"{what}: {k}: {a}")
        shown = replays.get(k)
        if shown:  # the coarse replay was written by the original recording, so it is a separate witness
            if n != verdict.HZ * len(shown["t"]):
                raise ValueError(f"{what}: {k}: it is not as long as the recorded replay")
            for i, (p, q, claim) in enumerate(zip(shown["p"], shown["q"], shown["scale"])):
                j = verdict.HZ * (i + 1) - 1
                # Slack is what rounding the replay to 0.1 m can move each figure. The replay's radius also uses
                # 5.991 where the verdict uses 5.991464547, a difference of 4 parts in 100,000.
                for a, seen, slack in (("across", math.hypot(q[0] - p[0], q[1] - p[1]), 0.1415),
                                       ("up", abs(q[2] - p[2]), 0.1001), ("across_bound", claim, 0.0501 + 5e-5 * claim)):
                    if s[a][j] is not None and abs(s[a][j] - seen) > slack:
                        raise ValueError(f"{what}: {k}: {a} disagrees with the recorded replay at {i + 1} s")


def _digest(folder):
    return hashlib.sha256((Path(folder) / "recording.json").read_bytes()).hexdigest()


# --- flying the recorded flights again, at full rate

def trace(folder, spec, fly=drive, say=print):
    """Writes folder/traces.json. One flight at a time; refuses at the first that differs from its recording."""
    folder = Path(folder)
    rec, replays, _ = load(folder) if not (folder / "traces.json").exists() else (None, None, None)
    if rec is None:
        raise ValueError(f"{folder}/traces.json already exists; move it away first")
    name = spec.replace("\\", "/").rsplit("/", 1)[-1]
    if name != rec["estimator"]:
        raise ValueError(f"{folder} was recorded with {rec['estimator']}, not {name}")
    if gate.source_hash(spec) != rec["source_sha256"]:
        raise ValueError(f"the source of {name} has changed since {folder} was recorded")
    if rec["sim_version"] != SIM_VERSION:
        raise ValueError(f"{folder} was recorded with simulator {rec['sim_version']}, and this is {SIM_VERSION}")
    rows, flights, count = {gate.key(r): r for r in rec["flights"]}, {}, None
    for case in rec["cases"]:
        seeds = tuple(rec["seeds"])
        logs, truth = simulate(case, seeds)
        th = threats.get(case)
        edges = th.phases(seeds)
        lies = th.spoof(seeds, np.array([1.0])) is not None or "replay" in getattr(th, "parts", {})
        for i, (seed, log) in enumerate(zip(seeds, logs)):
            k = f"{case}#{seed}"
            row = rows[k]
            if log.sha256() != row["replay_sha256"]:
                raise ValueError(f"{k}: the measurements differ from the recorded ones")
            try:
                trail = fly(spec, log)
            except EstimatorFailed as e:
                if row["status"] != "crashed":
                    raise ValueError(f"{k}: it crashed now and did not when recorded: {str(e)[-200:]}") from None
                flights[k] = None
                continue
            if row["status"] == "crashed":
                raise ValueError(f"{k}: it crashed when recorded and did not now")
            up = rec.get("limit_vertical_m")
            again = gate.judge(trail, truth.t, truth.p[:, i], edges[i], rec["limit_m"], lies, up if up is not None else verdict.UP)
            wrong = [f for f in again if f in row and row[f] != again[f]]
            if wrong:
                raise ValueError(f"{k}: flying it again gave a different {wrong[0]} ({again[wrong[0]]}, recorded {row[wrong[0]]})")
            clean = lambda v: [x if math.isfinite(x) else None for x in v.tolist()]  # missing, never zero
            err = trail.p - verdict.truth_at(truth.p[:, i])
            P = trail.P
            flights[k] = {
                "on": float(edges[i][1]), "off": float(edges[i][2]),
                "across": clean(np.hypot(err[:, 0], err[:, 1])), "up": clean(np.abs(err[:, 2])),
                "across_bound": clean(np.sqrt(5.991464547 * np.linalg.eigvalsh(P[:, :2, :2])[:, 1])),
                "up_bound": clean(verdict.UP_Z * np.sqrt(P[:, 2, 2]))}
            count = len(err)
            say(f"  {k}: reproduced, {count} samples")
    if count is None:
        raise ValueError("every flight crashed, so there is nothing to trace")
    x = {"format": TRACE_FORMAT, "kind": "estimator-traces", "hz": verdict.HZ, "samples": count,
         "recording_sha256": _digest(folder), "flights": flights}
    _check_traces(folder, rec, replays, x)
    (folder / "traces.json").write_text(json.dumps(x, allow_nan=False, separators=(",", ":")) + "\n", encoding="utf-8")
    return x


# --- events

def first_run(mask, start=0):
    """Where the first full second of True begins, at or after `start`: an index, -1 for none, None if unknowable.

    A missing sample is None. The answer counts only if it is the same whether those samples were True or False.
    """
    def find(fill):
        run = 0
        for i in range(start, len(mask)):
            run = run + 1 if (fill if mask[i] is None else mask[i]) else 0
            if run == SECOND:
                return i - SECOND + 1
        return -1
    a, b = find(True), find(False)
    return a if a == b else None


def episodes(error, limit):
    """[[breach, recovery], ...] as sample numbers. -1 is "did not happen" and None is "missing samples hide it".

    A breach is the first of six samples in a row beyond the limit, exactly as the gate judges it. A recovery is
    the first of the next six in a row back within it.
    """
    bad = [None if e is None else e > limit for e in error]
    good = [None if b is None else not b for b in bad]
    out, at = [], 0
    while True:
        breach = first_run(bad, at)
        if breach == -1:
            return out
        if breach is None:
            return out + [[None, None]]
        back = first_run(good, breach)
        out.append([breach, back])
        if back is None or back == -1:
            return out
        at = back


def _at(k):
    return round((k + 1) / verdict.HZ, 1)


def events(row, axis, limit, series, coarse):
    """What is known about one axis of one flight, in numbers and in words. Raises if the sources disagree."""
    name, _, bad, at, sure = axis
    unknown = {"state": "unknown", "breach": None, "recovery": None, "again": [], "sure": None}
    if row["status"] == "crashed":
        return {**unknown, "breach_says": "unknown: the estimator crashed", "recovery_says": "unknown: the estimator crashed"}
    if row.get(bad) is None:
        return {**unknown, "breach_says": "unknown: not judged in this recording", "recovery_says": "unknown: not judged in this recording"}
    out = {"state": "unsafe" if row[bad] else "safe", "breach": row.get(at), "recovery": None, "again": [], "sure": row.get(sure)}
    found = episodes(series[name], limit) if series else None
    if found is not None and [None, None] not in found[:1]:
        if (_at(found[0][0]) if found else None) != row.get(at):
            raise ValueError(f"{gate.key(row)}: the trace and the recording disagree about {at}")
    if series and row.get(sure) is not None:
        # A confirmed run proves overconfidence even if a gap hides its first onset.
        mask = [False if (e is not None and e <= limit) or (b is not None and b >= limit)
                else None if e is None or b is None else True
                for e, b in zip(series[name], series[name + "_bound"])]
        confirmed = first_run([x is True for x in mask]) >= 0
        possible = first_run([x is not False for x in mask]) >= 0
        if confirmed and not row[sure] or not possible and row[sure]:
            raise ValueError(f"{gate.key(row)}: trace contradicts {sure}")
    if not row[bad]:
        return {**out, "breach_says": "none", "recovery_says": "not needed"}
    out["breach_says"] = f"{row[at]:.1f} s"
    if found is None:
        why = "the 1 Hz replay is too coarse to place it" if coarse else "no samples were kept"
        return {**out, "recovery_says": f"unknown: {why}"}
    back = found[0][1]
    if back is None:
        return {**out, "recovery_says": "unknown: samples are missing"}
    if back == -1:
        last = series[name][-1]
        return {**out, "recovery_says": "not by the end" + (", though inside for under a second" if last is not None and last <= limit else "")}
    out["recovery"], out["recovery_says"] = _at(back), f"{_at(back):.1f} s"
    out["again"] = [[None if k is None or k == -1 else _at(k) for k in e] for e in found[1:]]
    if out["again"]:
        out["recovery_says"] += ", then unknown" if found[1] == [None, None] else f", then out again at {_at(found[1][0]):.1f} s"
    return out


def change(a, b):
    if "unknown" in (a["state"], b["state"]):
        return "unknown"
    return {("safe", "unsafe"): "new", ("unsafe", "safe"): "fixed", ("unsafe", "unsafe"): "both", ("safe", "safe"): "safe"}[a["state"], b["state"]]


def side(row, rec, replays, traces):
    """One version of one flight: its events, and samples in whole centimetres for the page."""
    k = gate.key(row)
    fine = traces["flights"][k] if traces else None
    coarse = None if fine else replays.get(k)
    cm = lambda v: [None if x is None else round(100 * x) for x in v]
    out = {"status": row["status"], "rate": 0, "on": None, "off": None, **{a: None for a in SERIES}}
    if fine:
        out.update(rate=verdict.HZ, on=fine["on"], off=fine["off"], **{a: cm(fine[a]) for a in SERIES})
        out["source"] = "5 Hz samples, flown again and matched to the recording"
    elif coarse:
        p, q = np.array(coarse["p"], float), np.array(coarse["q"], float)
        out.update(rate=1, on=coarse["on"], off=coarse["off"], across=cm(np.hypot(*(q - p)[:, :2].T)),
                   up=cm(np.abs((q - p)[:, 2])), across_bound=cm(coarse["scale"]))
        out["source"] = "1 Hz replay, rounded to 0.1 m; the claimed vertical bound was not kept"
    else:
        out["source"] = "the estimator crashed, so there are no samples" if row["status"] == "crashed" else \
            "no samples: this flight passed when it was recorded, so no replay was kept"
    limits = {"across": rec["limit_m"], "up": rec.get("limit_vertical_m")}
    out["events"] = {a[0]: events(row, a, limits[a[0]], fine, bool(coarse)) for a in AXES}
    return out


def explore(old, new):
    """The page's data. Each argument is what load() returned. Refuses whatever `gate compare` refuses."""
    (a, ra, ta), (b, rb, tb) = old, new
    try:
        c = gate.compare(a, b)
    except (KeyError, TypeError) as e:
        raise ValueError(f"a recording is damaged: the comparison could not use {e}") from None
    if ta and tb and ta["samples"] != tb["samples"]:
        raise ValueError("the two trace files hold flights of different lengths")
    rows, pairs = {gate.key(r): r for r in b["flights"]}, []
    for r in a["flights"]:
        k = gate.key(r)
        x, y = side(r, a, ra, ta), side(rows[k], b, rb, tb)
        if None not in (x["on"], y["on"]) and (x["on"], x["off"]) != (y["on"], y["off"]):
            raise ValueError(f"{k}: the two versions disagree about when the fault was on")
        pairs.append({"key": k, "case": r["case"], "seed": r["seed"], "sha": r["replay_sha256"], "sides": [x, y],
                      "change": {n: change(x["events"][n], y["events"][n]) for n, *_ in AXES},
                      "crash": "crashed" in (x["status"], y["status"]), "gate_new": k in c["overall"]["introduced_any"]})
    return {"labels": [a["label"], b["label"]], "limits": {"across": a["limit_m"], "up": a.get("limit_vertical_m")},
            "pairs": pairs, "versions": [c["baseline"], c["candidate"]], "sim_version": a["sim_version"]}


# --- the page

def render(d) -> str:
    A, B = d["labels"]
    pairs = d["pairs"]
    count = lambda axis, what: sum(p["change"][axis] == what for p in pairs)
    body = "<div class='cards'>" + "".join(f"<div class='card'><div class='label'>{esc(t)}</div><b class='{cls}'>{n}</b></div>" for t, n, cls in (
        ("New, horizontal", count("across", "new"), "bad" if count("across", "new") else ""),
        ("New, vertical", count("up", "new"), "bad" if count("up", "new") else ""),
        ("Fixed, horizontal", count("across", "fixed"), ""), ("Fixed, vertical", count("up", "fixed"), ""),
        ("Unknown on an axis", sum("unknown" in p["change"].values() for p in pairs), ""), ("Pairs", len(pairs), ""))) + "</div>"
    options = "".join(f"<option value='{k}'>{v}</option>" for k, v in CHANGES.items())
    cases = "".join(f"<option value='{esc(c)}'>{esc(c)}</option>" for c in dict.fromkeys(p["case"] for p in pairs))
    body += f"""<h2 id="pairs">Flight pairs</h2>
<div class="filters" role="group" aria-label="Filter the flight pairs">
<label>Horizontal<select id="f-across"><option value="">Any</option>{options}</select></label>
<label>Vertical<select id="f-up"><option value="">Any</option>{options}</select></label>
<label>Scenario<select id="f-case"><option value="">Any</option>{cases}</select></label>
<label class="check"><input type="checkbox" id="f-gate"> Only what fails the gate</label>
<button id="f-clear" type="button">Clear filters</button></div>
<p id="shown" class="small" role="status"></p>"""
    head = "".join(f"<th scope='col'>{x}</th>" for x in ("Pair", "Horizontal", "First breach", "Recovery", "Vertical", "First breach", "Recovery"))
    rows = ""
    for i, p in enumerate(pairs):
        cells = ""
        for axis, *_ in AXES:
            x, y = (s["events"][axis] for s in p["sides"])
            cells += f"<td><span class='tag {p['change'][axis]}'>{CHANGES[p['change'][axis]]}</span></td>" + "".join(
                f"<td><span class='v'>{esc(A)}</span> {esc(x[w])}<br><span class='v'>{esc(B)}</span> {esc(y[w])}</td>" for w in ("breach_says", "recovery_says"))
        note = "<br><small>crashed</small>" if p["crash"] else ""
        rows += f"<tr data-i='{i}'><th scope='row'><button type='button' class='pick' data-i='{i}'>{esc(p['key'])}</button>{note}</th>{cells}</tr>"
    body += f"<div class='scroll tall' tabindex='0' role='region' aria-labelledby='pairs'><table><thead><tr>{head}</tr></thead><tbody id='rows'>{rows}</tbody></table></div>"
    body += """<h2 id="now">Selected pair</h2>
<div class="plot" id="player" role="group" aria-labelledby="now" aria-describedby="keys" tabindex="0">
<div class="row"><strong id="name"></strong><span><button type="button" id="prev">Previous pair</button> <button type="button" id="next">Next pair</button></span></div>
<div class="key small"><span><i class="k-err"></i>True error</span><span><i class="k-claim"></i>95% bound the estimator claimed</span><span><i class="k-limit"></i>Limit</span><span><i class="k-fault"></i>Fault active</span></div>
<div id="charts"></div>
<label for="tick">Time, both versions: <span id="clock"></span></label>
<input type="range" id="tick" min="0" step="1" value="0">
<div class="row"><span><button type="button" id="play">Play</button> <button type="button" id="back">Previous event</button> <button type="button" id="on">Next event</button></span><span id="phase" class="small"></span></div>
<p id="said" class="small" role="status"></p>
<div class="scroll"><table><thead><tr><th scope="col">At this time</th><th scope="col">Error</th><th scope="col">Claimed 95% bound</th><th scope="col">Within its claim?</th><th scope="col">Sure while unsafe, whole flight</th></tr></thead><tbody id="values"></tbody></table></div>
<p id="keys" class="small">Keys, while the focus is in this panel: <kbd>←</kbd> <kbd>→</kbd> one sample, with <kbd>Shift</kbd> one second,
<kbd>Home</kbd> <kbd>End</kbd> start and end, <kbd>Space</kbd> play or pause, <kbd>[</kbd> <kbd>]</kbd> previous and next event, <kbd>P</kbd> <kbd>N</kbd> previous and next pair.</p>
<p class="small" id="sources"></p></div>"""
    up = d["limits"]["up"]
    body += f"""<h2>How to read it</h2>
<p><strong>First breach</strong> is the first of six samples in a row (one second at 5 Hz) with the true error beyond the limit: {d['limits']['across']:g} m
horizontally, {f'{up:g} m vertically' if up is not None else 'and no vertical limit was recorded'}. It is the time the release gate recorded.
<strong>Recovery</strong> is the first of the next six samples in a row back within the limit. The gate does not judge recovery; this page adds it.
Times are sample times, so the crossing itself happened up to 0.2 s earlier.</p>
<p><strong>Unknown</strong> means the recording cannot answer. It never counts as safe. A 1 Hz replay can be drawn, but no breach, recovery or
one-second hold is worked out from it. The claimed bound is the estimator's own 95% figure: a radius horizontally, plus or minus 1.96 standard deviations vertically.</p>
<p>These are fast navigation-only simulations of synthetic flights. They are not autopilot flights or real ones.</p>
<details><summary>Versions and input hashes</summary><pre>{esc(json.dumps({'baseline': d['versions'][0], 'candidate': d['versions'][1], 'sim_version': d['sim_version'], 'measurements': {p['key']: p['sha'] for p in pairs}}, indent=1))}</pre></details>"""
    small = {k: d[k] for k in ("labels", "limits")}
    small["pairs"] = [{k: p[k] for k in ("key", "case", "sides", "change", "gate_new")} for p in pairs]
    return document("Release regression explorer", "Synthetic estimator pairs", f"{A} against {B}, on identical measurements",
                    f"<style>{STYLE}</style>" + body, small, JS)


STYLE = """
.cards{grid-template-columns:repeat(auto-fit,minmax(150px,1fr))}.card{padding:14px}.tall td,.tall th{padding:8px 9px;font-size:13px}#player td,#player th{text-align:left}
.filters{display:flex;flex-wrap:wrap;gap:12px;align-items:end}.filters select{display:block;font-weight:400;margin-top:4px}.check{font-weight:400;padding:8px 0}
.tall{max-height:420px;overflow:auto}.tall thead th{position:sticky;top:0;z-index:1}#rows td,#rows th{vertical-align:top;text-align:left}thead th{text-align:left!important}#rows th{background:#fff}
#rows tr[aria-selected=true] th,#rows tr[aria-selected=true] td{background:#e2efeb}.pick{font:13px ui-monospace,monospace}.v{color:#46615f;font-size:12px}
.tag{border:1px solid var(--line);border-radius:5px;padding:1px 7px;background:#fff}.tag.new{border-color:var(--red);color:var(--red);font-weight:600}.tag.fixed{border-color:var(--green);color:var(--green);font-weight:600}.tag.unknown{border-style:dashed;border-color:#5d7472}
.key{display:flex;flex-wrap:wrap;gap:6px 18px;margin:10px 0}.key i{display:inline-block;width:24px;margin-right:6px;vertical-align:middle;border-top:2px solid}.k-err{border-color:#b64928!important}.k-claim{border-color:#1f6fb2!important;border-top-style:dashed!important}.k-limit{border-color:#172d32!important;border-top-width:1px!important}.k-fault{height:12px;border:0!important;background:#fff0dc}
#charts{display:grid;grid-template-columns:1fr 1fr;gap:4px 18px}#charts svg{margin:4px 0}.none{border:1px dashed #5d7472;border-radius:8px;padding:16px;margin:4px 0;min-height:150px}
kbd{font:12px ui-monospace,monospace;border:1px solid #91a7a1;border-radius:4px;padding:0 5px;background:#fff}
:focus-visible{outline:3px solid #1f6fb2;outline-offset:2px}button:disabled{opacity:.5;cursor:default}
@media(max-width:760px){#charts{grid-template-columns:1fr}}
"""

# Times are integers in fifths of a second throughout, so both versions share one exact clock.
JS = r"""
const $=id=>document.getElementById(id),NS='http://www.w3.org/2000/svg',AX=[['across','Horizontal'],['up','Vertical']];
const rows=[...document.querySelectorAll('#rows tr')];
let cur=0,visible=[],cursors=[],timer=null,step=1,end=1;
const make=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;};
const draw=(p,tag,a,text)=>{const n=document.createElementNS(NS,tag);for(const k in a)n.setAttribute(k,a[k]);if(text!==undefined)n.textContent=text;p.appendChild(n);return n;};
const metres=v=>v===null||v===undefined?'unknown':(v/100).toFixed(2)+' m';
const secs=f=>(f/5).toFixed(1)+' s';
// The sample at fifth f, or null when this version has none there. Nothing is interpolated or held over.
function sample(s,name,f){
  if(!s.rate||!s[name])return null;
  const every=5/s.rate;if(f%every)return null;
  const v=s[name][f/every-1];return v===undefined?null:v;
}
function span(s){return s.rate?s.across.length*5/s.rate:0;}
function chart(host,side,label,name,title,top,last){
  const s=side,limit=data.limits[name];
  if(!s.rate){const b=make('div',undefined,'none');b.append(make('strong',title+', '+label),make('p','Unknown: '+s.source+'.'));host.append(b);return;}
  const W=Math.max(280,Math.floor(host.clientWidth/(innerWidth>760?2:1)-10)),H=178,L=44,R=W-8,T=26,B=H-24;
  const g=draw(host,'svg',{viewBox:`0 0 ${W} ${H}`,role:'img','aria-label':`${title} error and claimed bound, ${label}`});
  const x=f=>L+(R-L)*f/last,y=v=>B-(B-T)*Math.min(v,top)/top;
  const text=(a,b,t,end)=>draw(g,'text',{x:a,y:b,'font-size':12,fill:'#172d32','text-anchor':end||'start'},t);
  text(0,13,title+', '+label);
  if(s.on!==null)draw(g,'rect',{x:x(s.on*5),y:T,width:Math.max(0,x(s.off*5)-x(s.on*5)),height:B-T,fill:'#fff0dc'});
  for(const v of [0,top/2,top]){draw(g,'line',{x1:L,x2:R,y1:y(v),y2:y(v),stroke:'#cfdbd7'});text(L-5,y(v)+4,(v/100).toFixed(top<10000?1:0),'end');}
  for(const u of [0,.5,1])text(x(last*u),H-6,Math.round(last*u/5)+' s',u===0?'start':u===1?'end':'middle');
  if(limit!==null&&limit*100<=top)draw(g,'line',{x1:L,x2:R,y1:y(limit*100),y2:y(limit*100),stroke:'#172d32','stroke-width':1});
  let cut=false;
  for(const [k,c,dash] of [[name+'_bound','#1f6fb2','6 4'],[name,'#b64928','none']]){
    if(!s[k])continue;
    let d='',up=true;
    s[k].forEach((v,i)=>{if(v===null){up=true;return;}if(v>top)cut=true;d+=(up?'M':'L')+x((i+1)*5/s.rate).toFixed(1)+' '+y(v).toFixed(1);up=false;});
    draw(g,'path',{d,fill:'none',stroke:c,'stroke-width':2,'stroke-dasharray':dash,'stroke-linejoin':'round'});
  }
  const e=s.events[name];
  for(const [t,mark] of [[e.breach,'▼'],[e.recovery,'▲']])if(t!==null)draw(g,'text',{x:x(t*5),y:T+10,'font-size':12,'text-anchor':'middle',fill:'#172d32'},mark);
  const n=[];if(!s[name+'_bound'])n.push('claimed bound unknown');if(cut)n.push('bound runs off the scale');if(s.rate===1)n.push('1 Hz');
  if(n.length)text(R,13,n.join('; '),'end');
  cursors.push([draw(g,'line',{y1:T,y2:B,stroke:'#172d32','stroke-width':1.5}),x]);
}
function charts(){
  const p=data.pairs[cur],host=$('charts');host.replaceChildren();cursors=[];
  for(const [name,title] of AX){
    // One scale for both versions. A claimed bound may be vast, so it does not set the scale beyond twice the rest.
    let m=(data.limits[name]||0)*110,b=0;
    for(const s of p.sides){for(const v of s[name]||[])if(v>m)m=v;for(const v of s[name+'_bound']||[])if(v>b)b=v;}
    const top=Math.max(100,Math.min(Math.max(m,b),2*m)*1.04);
    p.sides.forEach((s,i)=>chart(host,s,data.labels[i],name,title,top,end));
  }
}
function moments(){
  const out=[];
  data.pairs[cur].sides.forEach((s,i)=>AX.forEach(([name,title])=>{
    const e=s.events[name],add=(t,what)=>{if(t!==null)out.push([Math.round(t*5),`${data.labels[i]}: ${title.toLowerCase()} ${what} at ${t.toFixed(1)} s`]);};
    add(e.breach,'breach');add(e.recovery,'recovery');for(const [b,r] of e.again){add(b,'later breach');add(r,'later recovery');}
  }));
  return out.sort((a,b)=>a[0]-b[0]);
}
function show(){
  const f=Number($('tick').value)*step,p=data.pairs[cur];
  for(const [c,x] of cursors){c.setAttribute('x1',x(f));c.setAttribute('x2',x(f));}
  $('clock').textContent=secs(f);$('tick').setAttribute('aria-valuetext',secs(f));
  const s0=p.sides.find(s=>s.on!==null);
  $('phase').textContent=!s0?'When the fault was active: unknown':f<=s0.on*5?'Before the fault':f<=s0.off*5?'Fault active':'After the fault';
  const body=$('values');body.replaceChildren();
  AX.forEach(([name,title])=>p.sides.forEach((s,i)=>{
    const e=sample(s,name,f),b=sample(s,name+'_bound',f),r=make('tr'),sure=s.events[name].sure;
    const gap=s.rate===1&&f%5?'no sample here (1 Hz)':null;
    const h=make('th',title+', '+data.labels[i]);h.scope='row';
    r.append(h,make('td',gap||metres(e)),make('td',s[name+'_bound']?gap||metres(b):'unknown'),make('td',e===null||b===null?'unknown':e<=b?'yes':'no'),make('td',sure===null||sure===undefined?'unknown':sure?'yes':'no'));
    body.append(r);
  }));
}
function pause(){clearInterval(timer);timer=null;$('play').textContent='Play';}
function seek(v){$('tick').value=v;show();}
function choose(i,say){
  pause();cur=i;const p=data.pairs[i];
  rows.forEach((r,k)=>{r.setAttribute('aria-selected',k===i);r.querySelector('button').setAttribute('aria-pressed',k===i);});
  step=p.sides.some(s=>s.rate===5)?1:5;end=Math.max(5,...p.sides.map(span));
  const none=!p.sides.some(s=>s.rate);
  $('tick').min=1;$('tick').max=end/step;
  for(const id of ['tick','play'])$(id).disabled=none;
  const ev=moments();for(const id of ['back','on'])$(id).disabled=none||!ev.length;
  $('name').textContent=p.key;
  $('sources').textContent=p.sides.map((s,k)=>data.labels[k]+': '+s.source).join('. ')+'.';
  charts();seek(ev.length&&!none?Math.ceil(ev[0][0]/step):1);
  const at=visible.indexOf(i);$('prev').disabled=at<=0;$('next').disabled=at<0||at>=visible.length-1;
  $('said').textContent=say?`${p.key} selected. ${ev.length?ev[0][1]+'.':'No breach on record.'}`:'';
}
function jump(way){
  const now=Number($('tick').value)*step,ev=moments();
  // On a 1 Hz clock an event can fall between ticks: go to the next tick and still name the exact time.
  const on=t=>Math.ceil(t/step)*step,next=way>0?ev.find(e=>on(e[0])>now):ev.filter(e=>on(e[0])<now).pop();
  pause();if(!next){$('said').textContent=way>0?'No later event.':'No earlier event.';return;}
  seek(on(next[0])/step);$('said').textContent=ev.filter(e=>on(e[0])===on(next[0])).map(e=>e[1]).join('; ')+'.';
}
function pairBy(way){const i=visible[visible.indexOf(cur)+way];if(visible.includes(cur)&&i!==undefined)choose(i,true);}
function play(){
  if(timer){pause();return;}if($('tick').disabled)return;
  if($('tick').value===$('tick').max)seek(1);$('play').textContent='Pause';
  timer=setInterval(()=>{const t=$('tick');seek(Math.min(Number(t.max),Number(t.value)+(step===1?5:1)));if(t.value===t.max)pause();},100);
}
function filter(){
  const h=$('f-across').value,v=$('f-up').value,c=$('f-case').value,g=$('f-gate').checked;
  visible=data.pairs.map((p,i)=>i).filter(i=>{const p=data.pairs[i];return(!h||p.change.across===h)&&(!v||p.change.up===v)&&(!c||p.case===c)&&(!g||p.gate_new);});
  rows.forEach((r,i)=>r.hidden=!visible.includes(i));
  $('shown').textContent=visible.length?`Showing ${visible.length} of ${data.pairs.length} pairs.`:'No pair matches. The panel below still shows the last one selected.';
  choose(visible.length&&!visible.includes(cur)?visible[0]:cur);
}
for(const id of ['f-across','f-up','f-case','f-gate'])$(id).onchange=filter;
$('f-clear').onclick=()=>{for(const id of ['f-across','f-up','f-case'])$(id).value='';$('f-gate').checked=false;filter();};
document.querySelectorAll('.pick').forEach(b=>b.onclick=()=>{choose(Number(b.dataset.i),true);$('player').scrollIntoView({block:'start'});$('player').focus({preventScroll:true});});
$('tick').oninput=()=>{pause();show();};
$('play').onclick=play;$('back').onclick=()=>jump(-1);$('on').onclick=()=>jump(1);$('prev').onclick=()=>pairBy(-1);$('next').onclick=()=>pairBy(1);
$('player').addEventListener('keydown',e=>{
  if(e.ctrlKey||e.metaKey||e.altKey)return;
  const t=$('tick'),move=n=>{pause();seek(Math.max(1,Math.min(Number(t.max),Number(t.value)+n)));},big=step===1?5:1;
  const act={ArrowLeft:()=>move(e.shiftKey?-big:-1),ArrowRight:()=>move(e.shiftKey?big:1),Home:()=>move(-1e9),End:()=>move(1e9),
    '[':()=>jump(-1),']':()=>jump(1),n:()=>pairBy(1),p:()=>pairBy(-1),N:()=>pairBy(1),P:()=>pairBy(-1)}[e.key];
  if(e.key===' '&&e.target.tagName!=='BUTTON'){e.preventDefault();play();}
  else if(act&&!(t.disabled&&/Arrow|Home|End|\[|\]/.test(e.key))){e.preventDefault();act();}
});
addEventListener('resize',()=>{charts();show();});
cur=Math.max(0,data.pairs.findIndex(p=>p.gate_new));filter();
"""


def add_arguments(p):
    sub = p.add_subparsers(dest="step", required=True)
    t = sub.add_parser("trace", help="fly a recording's flights again and keep every 5 Hz sample")
    t.add_argument("folder", metavar="RECORDING_DIR")
    t.add_argument("--estimator", required=True, help="the same estimator it was recorded with")
    b = sub.add_parser("build", help="write the page; needs no simulation")
    b.add_argument("baseline", metavar="BASELINE_DIR")
    b.add_argument("candidate", metavar="CANDIDATE_DIR")
    b.add_argument("--out", required=True, metavar="FILE.html")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m deadreckon.bench.explore")
    add_arguments(p)
    return run(p.parse_args(argv))


def run(a):
    try:
        if a.step == "trace":
            trace(a.folder, a.estimator, say=lambda s: print(s, flush=True))
            print(f"Wrote {Path(a.folder) / 'traces.json'}")
        else:
            page = render(explore(load(a.baseline), load(a.candidate)))
            with Path(a.out).open("x", encoding="utf-8", newline="") as f:
                f.write(page)
            print(f"Wrote {a.out} ({len(page.encode()) / 1e6:.1f} MB)")
    except (ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
