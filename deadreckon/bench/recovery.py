"""Did the change make navigation slower to come back, or stop it coming back at all? Opt-in.

    python -m deadreckon.bench.recovery before after --out recovery         (a report; exits 0)
    python -m deadreckon.bench.recovery before after --out recovery --ci    (0 pass, 5 worse, 6 inconclusive)

`deadreckon gate compare` asks whether a flight became unsafe. A flight that was already unsafe and no longer
recovers does not change that answer, so it passes. This asks how each flight ended. It needs the 5 Hz traces
written by `python -m deadreckon.bench.explore trace`, and it changes no verdict and no exit code of the gate.

On each axis a flight ends in one of three ways, best first: inside the limit; inside, but only after leaving it
again (a relapse); or outside when the recording stops. A pair is worse if the candidate's ending is lower on
that list than the baseline's. See docs/recovery-gate.md.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

from ..reporting import document, esc
from . import gate, verdict
from .explore import AXES, SECOND, episodes, explore, load

FAIL, INCONCLUSIVE = 5, 6  # not 3, which the release gate uses for a new failure
ENDINGS = {(False, 0): "never left", (False, 1): "recovered", (False, 2): "relapsed, then recovered",
           (True, 1): "outside at the end", (True, 2): "relapsed, and outside at the end"}
RANK = {(False, 0): 0, (False, 1): 0, (False, 2): 1, (True, 1): 2, (True, 2): 2}


def endings(beyond):
    """Every (outside at the end, breaches up to 2) these samples allow. None is a missing sample, and is followed both ways.

    A flight goes out, and comes back in, only on six samples in a row, as everywhere else in the gate.
    """
    states = {(False, 0, 0)}  # outside now, samples in a row that say otherwise, breaches
    for sample in beyond:
        after = set()
        for out, run, breaches in states:
            for b in ((False, True) if sample is None else (sample,)):
                if b == out:
                    after.add((out, 0, breaches))
                elif run + 1 < SECOND:
                    after.add((out, run + 1, breaches))
                else:
                    after.add((b, 0, min(2, breaches + b)))
        states = after
    return {(out, breaches) for out, _, breaches in states}


def runs(mask, value):
    """[start, stop) of each stretch equal to `value`."""
    edges = [k for k in range(len(mask) + 1) if (k < len(mask) and mask[k] is value) != (k > 0 and mask[k - 1] is value)]
    return list(zip(edges[::2], edges[1::2]))


def one(series, limit, samples):
    """One axis of one version of one flight. Times are in seconds. `series` is None for a crash or a missing trace."""
    if series is None or limit is None:
        return {"ending": None, "possible": sorted(set(ENDINGS.values())), "episodes": None, "recovered_at_s": None, "missing_samples": None,
                "outside_s": None if samples is None else [0.0, samples / verdict.HZ], "brief_returns": None, "end_error_m": None, "last_10s_change_m": None}
    beyond = [None if e is None else e > limit for e in series]
    could = endings(beyond)
    found, missing, out = episodes(series, limit), beyond.count(None), beyond.count(True)
    at = lambda k: round((k + 1) / verdict.HZ, 1)
    told = [{"breach_s": None if a is None else at(a), "recovery_s": None if b in (None, -1) else at(b),
             "recovery": "unknown" if b is None else "not by the end" if b == -1 else "sustained"} for a, b in found]
    last, before = series[-1], series[-1 - 10 * verdict.HZ] if len(series) > 10 * verdict.HZ else None
    inside = [r for a, b in found if a is not None and b is not None for r in runs(beyond[a:None if b == -1 else b], False)]
    return {"ending": ENDINGS[next(iter(could))] if len(could) == 1 else None, "possible": sorted(ENDINGS[c] for c in could), "episodes": told,
            "recovered_at_s": told[-1]["recovery_s"] if told and len(could) == 1 else None, "missing_samples": missing,
            "outside_s": [out / verdict.HZ, (out + missing) / verdict.HZ],
            "brief_returns": None if missing else len(inside),  # back inside, but for under a second
            "end_error_m": last if last is None else round(last, 2),
            "last_10s_change_m": None if None in (last, before) else round(last - before, 2)}


def stuck(x):
    """Certainly outside when the recording stops, even if a gap hides how it got there."""
    return all(p in (ENDINGS[True, 1], ENDINGS[True, 2]) for p in x["possible"])


def weigh(old, new):
    """worse, better, same or unknown, whichever holds for every ending the samples allow."""
    by_name = {v: RANK[k] for k, v in ENDINGS.items()}
    signs = {int(np.sign(by_name[n] - by_name[o])) for o in old["possible"] for n in new["possible"]}
    return {1: "worse", -1: "better", 0: "same"}[signs.pop()] if len(signs) == 1 else "unknown"


def later(old, new, end):
    """How much later the candidate last came back: [seconds, exactly or at least]; None if there is nothing to compare."""
    if old["recovered_at_s"] is None:
        return None
    if new["recovered_at_s"] is not None:
        return [round(new["recovered_at_s"] - old["recovered_at_s"], 1), "exactly"]
    return [round(end - old["recovered_at_s"], 1), "at least"] if stuck(new) else None


def _spread(seeds, low, high):
    """Mean over pairs, and its 95% interval resampling whole seeds. Unknowns give a range, and widen the interval."""
    a, b = (gate.bootstrap(seeds, x, np.mean) for x in (low, high))
    by_seed = {s: sum(v for t, v in zip(seeds, low) if t == s) for s in seeds}
    alike = len({round(float(v), 6) for v in by_seed.values()}) == 1 and list(low) == list(high)
    return {"mean": [round(float(np.mean(low)), 4), round(float(np.mean(high)), 4)], "ci95": None if a is None else [a[0], b[1]], "seeds_all_alike": alike}


def compare(old, new):
    """Each argument is what explore.load() returned. Refuses whatever the gate and the explorer refuse."""
    explore(old, new)  # the two are a pair, and the traces agree with their recordings
    (a, _, ta), (b, _, tb) = old, new
    limits = {"across": a["limit_m"], "up": a.get("limit_vertical_m")}
    samples = next((t["samples"] for t in (ta, tb) if t), None)
    end = None if samples is None else samples / verdict.HZ
    gated = gate.compare(a, b)["overall"]
    pairs = []
    for r in a["flights"]:
        k = gate.key(r)
        traces = [t["flights"][k] if t else None for t in (ta, tb)]
        off = next((t["off"] for t in traces if t), None)
        for name, word, *_ in AXES:
            o, n = (one(t and t[name], limits[name], samples) for t in traces)
            pairs.append({"flight": k, "case": r["case"], "seed": r["seed"], "axis": word.lower(), "result": weigh(o, n), "baseline": o, "candidate": n,
                          "fault_s": next(([t["on"], t["off"]] for t in traces if t), None), "watched_after_fault_s": None if off is None else round(end - off, 1),
                          "later_s": later(o, n, end), "extra_outside_s": None if end is None else [round(n["outside_s"][0] - o["outside_s"][1], 1), round(n["outside_s"][1] - o["outside_s"][0], 1)],
                          "new_failure": k in gated["introduced" if name == "across" else "introduced_vertical"]})

    def part(axis, case=None):
        rows = [p for p in pairs if p["axis"] == axis and case in (None, p["case"])]
        seeds = [p["seed"] for p in rows]
        ended = lambda v, how: [int(how(x in (ENDINGS[True, 1], ENDINGS[True, 2]) for x in p[v]["possible"])) for p in rows]
        lo, hi = (np.subtract(ended("candidate", i), ended("baseline", j)) for i, j in ((all, any), (any, all)))
        return {"pairs": len(rows), **{w: sum(p["result"] == w for p in rows) for w in ("worse", "better", "same", "unknown")},
                "both_outside_at_end": sum(stuck(p["baseline"]) and stuck(p["candidate"]) for p in rows),
                "ended_outside_change": _spread(seeds, lo, hi),
                "extra_outside_s": None if end is None else _spread(seeds, *zip(*(p["extra_outside_s"] for p in rows)))}

    words = [w.lower() for _, w, *_ in AXES]
    worse, unknown = ([[p["flight"], p["axis"]] for p in pairs if p["result"] == w] for w in ("worse", "unknown"))
    return {"format": 1, "kind": "recovery-comparison", "outcome": "fail" if worse else "inconclusive" if unknown else "pass",
            "labels": [a["label"], b["label"]], "limits_m": limits, "recording_ends_s": end, "seeds": a["seeds"],
            "worse": worse, "unknown": unknown, "new_failures": gated["introduced_any"],
            "summary": {w: {"all": part(w), **{c: part(w, c) for c in a["cases"]}} for w in words}, "pairs": pairs}


# --- words

def told(x):
    """One version's history in words."""
    if x["episodes"] is None:
        return "unknown: no samples"
    if not x["episodes"]:
        return "never left"
    parts = [("unknown" if e["breach_s"] is None else f"{e['breach_s']:.1f} s") + " to " +
             (f"{e['recovery_s']:.1f} s" if e["recovery_s"] is not None else "the end" if e["recovery"] == "not by the end" else "unknown") for e in x["episodes"]]
    return ", then ".join(parts)


def _seconds(v, sign=True):
    if v is None:
        return "unknown"
    low, high = (f"{x:+.1f}" if sign else f"{x:.1f}" for x in v)
    return f"{low} s" if low == high else f"{low} to {high} s"


def _interval(x, scale, digits=1):
    ci = x["ci95"]
    if x["seeds_all_alike"] and ci:  # a zero-width interval would read as certainty
        return "no spread: every seed changed alike"
    return "one seed, no interval" if ci is None else f"{scale * ci[0]:+.{digits}f} to {scale * ci[1]:+.{digits}f}"


def headline(r):
    n, u = len(r["worse"]), len(r["unknown"])
    s = f"{n} recover{'y is' if n == 1 else 'ies are'} worse" if n else "No recovery is known to be worse"
    return s + (f"; {u} cannot be judged." if u else ".")


def why(p):
    o, n = p["baseline"], p["candidate"]
    ended = lambda x: x["ending"] or ("outside at the end, after a gap" if stuck(x) else " or ".join(x["possible"]))
    lost = lambda x: "no samples" if x["missing_samples"] is None else f"{x['missing_samples'] or 'no'} samples missing"
    if p["result"] == "unknown":
        return f"{lost(o)} before, {lost(n)} now"
    s = f"{ended(o)} before, {ended(n)} now"
    if p["new_failure"]:
        s += "; the release gate reports this as a new failure"
    if p["result"] == "worse" and n["end_error_m"] is not None and stuck(n):
        s += f"; {n['end_error_m']:.1f} m out when the recording stops, {p['watched_after_fault_s']:.0f} s after the fault"
        if n["last_10s_change_m"] is not None:
            s += f", {'growing' if n['last_10s_change_m'] > 0 else 'shrinking'} {abs(n['last_10s_change_m']) / 10:.2f} m/s"
    return s


def text(r):
    lines = [headline(r), f"{r['labels'][0]} before, {r['labels'][1]} after.", ""]
    for w, cases in r["summary"].items():
        s = cases["all"]
        lines.append(f"{w}: {s['worse']} worse, {s['better']} better, {s['same']} same, {s['unknown']} unknown of {s['pairs']}")
        if s["both_outside_at_end"]:
            lines.append(f"  {s['both_outside_at_end']} ended outside in both, so which would recover first is not known")
        if s["extra_outside_s"]:
            lines.append(f"  time outside the limit: {_seconds(s['extra_outside_s']['mean'])} a flight (95% interval {_interval(s['extra_outside_s'], 1)})")
        c = s["ended_outside_change"]
        lines.append(f"  share ending outside: {' to '.join(dict.fromkeys(f'{100 * x:+.1f}' for x in c['mean']))} points (95% interval {_interval(c, 100)})")
    for result, title in (("worse", "Worse"), ("unknown", "Cannot be judged")):
        rows = [p for p in r["pairs"] if p["result"] == result]
        if rows:
            lines += ["", title + ":"]
            for p in rows[:40]:
                lines += [f"  {p['flight']} ({p['axis']}): {why(p)}", f"    before {told(p['baseline'])}; now {told(p['candidate'])}"]
            if len(rows) > 40:
                lines.append(f"  and {len(rows) - 40} more, all in recovery.json")
    if r["new_failures"]:
        lines += ["", f"Separately, {len(r['new_failures'])} flights are new failures. That is `gate compare`'s job, and it exits 3 for them."]
    return "\n".join(lines)


# --- the page

BLUE, RUST, INK = "#1f6fb2", "#b64928", "#172d32"
STYLE = """
.time{min-width:720px}.time text{font:13px -apple-system,Segoe UI,sans-serif;fill:#172d32}.flight{background:#fff;border:1px solid var(--line);border-radius:10px;padding:14px 18px;margin:12px 0}
.flight h3{margin:0 0 4px}.flight p{margin:4px 0}.flight .scroll{border:0}.flight.worse{border-left:6px solid var(--red)}.flight.unknown{border-left:6px dashed #5d7472}
.key{display:flex;flex-wrap:wrap;gap:6px 18px}.key i{display:inline-block;width:26px;height:12px;margin-right:6px;vertical-align:middle}td,th{text-align:left}
"""


def _timeline(p, traces, limit, end):
    """Two bars on one clock, one for each version, and for a worse pair the errors behind them."""
    L, W, H = 130, 1000, 92
    x = lambda s: L + (W - L - 70) * s / end
    o = [f"<rect x='{x(p['fault_s'][0]):.1f}' y='4' width='{x(p['fault_s'][1]) - x(p['fault_s'][0]):.1f}' height='68' fill='#fff0dc'/>"] if p["fault_s"] else []
    for y, v, label, color, t in ((12, "baseline", p["labels"][0], BLUE, traces[0]), (44, "candidate", p["labels"][1], RUST, traces[1])):
        o.append(f"<text x='{L - 8}' y='{y + 15}' text-anchor='end'>{esc(label[:16])}</text>")
        o.append(f"<line x1='{x(0)}' x2='{x(end)}' y1='{y + 10}' y2='{y + 10}' stroke='#91a7a1'/>")
        if t is None:
            o.append(f"<rect x='{x(0)}' y='{y}' width='{x(end) - x(0)}' height='20' fill='url(#gap)'/><text x='{x(end) + 6}' y='{y + 15}'>unknown</text>")
            continue
        beyond = [None if e is None else e > limit for e in t]
        block = lambda a, b, h, extra: f"<rect x='{x(a / verdict.HZ):.1f}' y='{y + 10 - h / 2}' width='{max(1.0, x(b / verdict.HZ) - x(a / verdict.HZ)):.1f}' height='{h}' {extra}/>"
        for a, b in episodes(t, limit):
            if a is not None and b is not None:
                o.append(block(a, len(t) if b == -1 else b, 20, f"fill='{color}' fill-opacity='.25' stroke='{color}'"))
        o += [block(a, b, 10, f"fill='{color}'") for a, b in runs(beyond, True)]
        o += [block(a, b, 20, "fill='url(#gap)' stroke='#5d7472'") for a, b in runs(beyond, None)]
        if stuck(p[v]):
            o.append(f"<text x='{x(end) + 6}' y='{y + 15}'>▶ still out</text>")
    if p["result"] == "worse" and None not in traces:
        top, base = 1.05 * max([limit] + [e for t in traces for e in t if e is not None]), 230
        y = lambda e: base - 120 * e / top
        for t, color, dash in ((traces[0], BLUE, "6 4"), (traces[1], RUST, "none")):
            d, up = "", True
            for k, e in enumerate(t):
                if e is not None:
                    d += f"{'M' if up else 'L'}{x((k + 1) / verdict.HZ):.1f} {y(e):.1f}"
                up = e is None
            o.append(f"<path d='{d}' fill='none' stroke='{color}' stroke-width='2' stroke-dasharray='{dash}'/>")
        for e, name in ((0, "0 m"), (limit, f"limit {limit:g} m"), (top, f"{top:.0f} m")):
            o.append(f"<line x1='{L}' x2='{x(end)}' y1='{y(e):.1f}' y2='{y(e):.1f}' stroke='{INK if e == limit else '#cfdbd7'}'/><text x='{L - 8}' y='{y(e) + 4:.1f}' text-anchor='end'>{name}</text>")
        H = 256
    o += [f"<text x='{x(end * f):.1f}' y='{H - 4}' text-anchor='{a}'>{end * f:.0f} s</text>" for f, a in ((0, "start"), (1 / 3, "middle"), (2 / 3, "middle"), (1, "end"))]
    label = f"{p['flight']}, {p['axis']}. {p['labels'][0]}: {told(p['baseline'])}. {p['labels'][1]}: {told(p['candidate'])}."
    return f"<div class='scroll' tabindex='0' role='region' aria-label='Timeline'><svg class='time' viewBox='0 0 {W} {H}' role='img' aria-label='{esc(label)}'>{''.join(o)}</svg></div>"


def render(r, old, new) -> str:
    A, B = r["labels"]
    head = "".join(f"<div class='card'><div class='label'>{t}</div><b class='{'bad' if t == 'Worse' and n else ''}'>{n}</b></div>" for t, n in (
        (w.capitalize(), sum(p["result"] == w for p in r["pairs"])) for w in ("worse", "better", "same", "unknown")))
    body = f"<div class='cards'>{head}</div><p>Each flight is counted once horizontally and once vertically.</p>"
    if r["new_failures"]:
        body += f"<p>Separately, the release gate finds {len(r['new_failures'])} new failures in this pair. This page does not repeat them as failures of its own.</p>"
    rows = [[w.capitalize(), "all scenarios" if c == "all" else c, s["pairs"], s["worse"], s["better"], s["unknown"], s["both_outside_at_end"],
             _seconds(s["extra_outside_s"] and s["extra_outside_s"]["mean"]), _interval(s["extra_outside_s"], 1) if s["extra_outside_s"] else "unknown",
             " to ".join(dict.fromkeys(f"{100 * x:+.1f}" for x in s["ended_outside_change"]["mean"])), _interval(s["ended_outside_change"], 100)]
            for w, cases in r["summary"].items() for c, s in cases.items()]
    table = lambda heads, rows: "<div class='scroll' tabindex='0' role='region' aria-label='Table'><table><thead><tr>" + "".join(f"<th scope='col'>{h}</th>" for h in heads) + "</tr></thead><tbody>" + \
        "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in row) + "</tr>" for row in rows) + "</tbody></table></div>"
    body += "<h2>Difference between versions</h2>" + table(("Axis", "Scenario", "Pairs", "Worse", "Better", "Unknown", "Outside at the end in both", "Extra time outside, mean", "95% interval, s",
                                                             "Share ending outside, points", "95% interval"), rows)
    n = len(r["seeds"])
    body += f"<p class='small'>Intervals resample whole seeds ({n} here), because one seed flies the same route in every scenario." + \
        (" With so few seeds they are coarse and probably too narrow." if n < 20 else "") + " Time outside counts every sample beyond the limit, inside this recording only.</p>"
    end = r["recording_ends_s"]
    groups = (("worse", "Worse"), ("unknown", "Cannot be judged"), ("better", "Better"), ("same", "Same ending: both inside, or both outside"))
    body += f"""<h2>Timelines</h2><svg width="0" height="0" aria-hidden="true" style="position:absolute;width:0;margin:0"><defs><pattern id="gap" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="6" height="6" fill="#fff"/><line x1="0" y1="0" x2="0" y2="6" stroke="#5d7472" stroke-width="3"/></pattern></defs></svg>
<div class="key small"><span><i style="background:{BLUE}"></i>{esc(A)} outside the limit</span><span><i style="background:{RUST}"></i>{esc(B)} outside the limit</span><span><i style="background:#c7dbec;border:1px solid {BLUE}"></i>pale: counted as outside, because no return lasted a second</span><span><i style="background:#fff0dc"></i>fault active</span><span><i style="background:repeating-linear-gradient(45deg,#5d7472 0 3px,#fff 3px 6px);border:1px solid #5d7472"></i>no evidence</span></div>"""
    quiet = 0
    axis = {word.lower(): name for name, word, *_ in AXES}
    for result, title in groups:
        cards = ""
        for p in (p for p in r["pairs"] if p["result"] == result):
            if result == "same" and p["baseline"]["ending"] == p["candidate"]["ending"] == ENDINGS[False, 0]:
                quiet += 1
                continue
            t = [x[2]["flights"][p["flight"]] if x[2] else None for x in (old, new)]
            limit = r["limits_m"][axis[p["axis"]]]
            drawn = _timeline({**p, "labels": r["labels"]}, [s and limit and s[axis[p["axis"]]] for s in t], limit, end) if end and limit else ""
            late = f" Last back inside {'at least ' if p['later_s'][1] == 'at least' else ''}{abs(p['later_s'][0]):.1f} s {'later' if p['later_s'][0] >= 0 else 'earlier'}." if p["later_s"] else ""
            cards += f"""<div class="flight {result}"><h3>{esc(p['flight'])}, {p['axis']}</h3><p>{esc(why(p)).capitalize()}.</p>{drawn}
<p class="small">{esc(A)}: {told(p['baseline'])}. {esc(B)}: {told(p['candidate'])}. Extra time outside {_seconds(p['extra_outside_s'])}.{late}</p></div>"""
        if cards:
            body += f"<h3>{title}</h3>{cards}"
    body += f"<p>{quiet} flight and axis combinations never left the limit in either version, and are not drawn.</p>" if quiet else ""
    body += """<h2>How to read it</h2><p>A flight goes out, and comes back, only when six 5 Hz samples in a row say so: one second. An error exactly at the limit is inside it.
A pair is worse if the candidate relapsed or was outside when the recording stopped, and the baseline ended better.</p>
<p><strong>Outside at the end</strong> is as far as the recording goes. The flight might have recovered later, so a delay is then given as "at least".
<strong>No evidence</strong> is never read as inside. A pair is judged only if every way of filling its gaps gives the same answer.</p>
<p>These are fast navigation-only simulations of synthetic flights, not autopilot or real ones.</p>"""
    return document(headline(r), "Recovery comparison", f"{A} against {B}, on identical measurements", f"<style>{STYLE}</style>" + body, r)


def add_arguments(p):
    p.add_argument("baseline", metavar="BASELINE_DIR")
    p.add_argument("candidate", metavar="CANDIDATE_DIR")
    p.add_argument("--out", required=True, metavar="DIR", help="recovery.json and recovery.html go here")
    p.add_argument("--ci", action="store_true", help=f"exit {FAIL} if a recovery is worse, {INCONCLUSIVE} if none is known to be but some cannot be judged")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m deadreckon.bench.recovery")
    add_arguments(p)
    return run(p.parse_args(argv))


def run(a):
    try:
        old, new = load(a.baseline), load(a.candidate)
        r = compare(old, new)
        page = render(r, old, new)
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "recovery.json").write_text(json.dumps(r, allow_nan=False, indent=1) + "\n", encoding="utf-8")
        (out / "recovery.html").write_text(page, encoding="utf-8")
    except (ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(text(r) + f"\n\nReport: {out / 'recovery.html'}")
    code = {"pass": 0, "fail": FAIL, "inconclusive": INCONCLUSIVE}[r["outcome"]]
    if a.ci:
        print(f"CI: {r['outcome']} (exit {code})")
        return code
    if code:
        print(f"Report only. With --ci this would exit {code} ({r['outcome']}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
