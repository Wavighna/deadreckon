"""The dashboard: one HTML file drawn from the result of robustness.py, with no outside files and no network."""
from __future__ import annotations

import math
from html import escape

SECONDS = ("5", "10", "20", "30")
GROUPS = {"accepted": "GPS accepted at cutoff", "all": "every complete window"}
KINDS = {"inconsistent": "✕ Inconsistent", "missing": "○ Missing", "caution": "! Caution"}

CSS = """
:root{color-scheme:light;--bg:#fff;--ink:#191919;--soft:#666;--line:#e4e4e4;--pooled:#257de0;--equal:#f47230;--wash:#f6f6f6}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#191919;--ink:#efefef;--soft:#9c9c9c;--line:#383838;--pooled:#338ced;--equal:#e76624;--wash:#242424}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 system-ui,sans-serif}
main{max-width:800px;margin:0 auto;padding:40px 20px 64px}h1{font-size:28px;line-height:1.2;margin:0 0 12px}h2{font-size:20px;line-height:1.3;margin:44px 0 6px}
p{margin:0 0 12px}.soft,figcaption,caption{color:var(--soft);font-size:14px}figure{margin:14px 0 0}.wide{overflow-x:auto}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px;margin:20px 0 0}.tiles div{background:var(--wash);border-radius:8px;padding:14px 16px;font-size:14px;color:var(--soft)}
.tiles b{display:block;font-size:26px;line-height:1.25;color:var(--ink);font-weight:600}
.pick{display:flex;flex-wrap:wrap;gap:10px 20px;margin:14px 0;font-size:14px}select{font:inherit;color:inherit;background:var(--bg);border:1px solid var(--soft);border-radius:6px;padding:4px 8px;margin-left:6px}
svg{display:block;width:100%;min-width:600px;height:auto;font:13px system-ui,sans-serif}svg text{fill:var(--soft)}svg text.k{fill:var(--ink)}.grid{stroke:var(--line);stroke-width:1}
.legend{display:flex;flex-wrap:wrap;gap:4px 18px;font-size:14px;margin:0 0 6px}.legend i{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:6px;vertical-align:-1px}
table{border-collapse:collapse;width:100%;font-size:14px;margin:12px 0;font-variant-numeric:tabular-nums}th,td{text-align:left;vertical-align:top;padding:7px 14px 7px 0;border-bottom:1px solid var(--line)}
th{font-weight:600}td.n,th.n{text-align:right;white-space:nowrap}caption{text-align:left;padding-bottom:4px}
.flags td:first-child{white-space:nowrap}@media(max-width:600px){th.n{white-space:normal}td,th{padding-right:10px}}
details{margin:14px 0;border-top:1px solid var(--line);padding-top:10px}summary{cursor:pointer;font-weight:600}ul{padding-left:20px;margin:0}li{margin:5px 0}[hidden]{display:none}[data-tip]{outline:0}
#tip{position:fixed;pointer-events:none;background:var(--ink);color:var(--bg);font-size:13px;padding:5px 9px;border-radius:5px;max-width:300px;display:none;z-index:2}
"""
JS = """
const g=document.getElementById('group'),s=document.getElementById('seconds'),tip=document.getElementById('tip');
const pick=()=>document.querySelectorAll('[data-view]').forEach(e=>e.hidden=e.dataset.view!==g.value+s.value);g.onchange=s.onchange=pick;pick();
const show=(e,x,y)=>{const m=e.target.closest&&e.target.closest('[data-tip]');if(!m){tip.style.display='none';return}
tip.textContent=m.dataset.tip;tip.style.display='block';if(x===undefined){const b=m.getBoundingClientRect();x=b.right;y=b.top}
tip.style.left=Math.max(4,Math.min(x+12,innerWidth-tip.offsetWidth-8))+'px';tip.style.top=Math.max(4,y-tip.offsetHeight-10)+'px'};
addEventListener('pointermove',e=>show(e,e.clientX,e.clientY));addEventListener('focusin',e=>show(e));for(const n of ['focusout','scroll'])addEventListener(n,()=>tip.style.display='none');
"""


def metres(x):
    return "not available" if x is None else f"{x:,.2f} m"


def bounds(b):
    """A range, or a limit when only one side is known."""
    if b is None:
        return "not available"
    low, high = b
    if high is None:
        return f"at least {low:,.2f} m"
    return f"{low:,.2f} to {high:,.2f} m" if low else f"at most {high:,.2f} m"


def percent(x):
    if x is None:
        return "not available"
    return f"{100 * x:.{2 if 0.9995 <= x < 1 else 1}f}%"  # 99.95% must not read as certainty


def tip(s):
    s = escape(s, True)
    return f'data-tip="{s}" tabindex="0" role="img" aria-label="{s}"'


def text(x, y, s, cls="", anchor="start"):
    return f'<text x="{x:.1f}" y="{y:.1f}" class="{cls}" text-anchor="{anchor}">{escape(s)}</text>'


def table(head, rows, caption="", numeric=()):
    n = lambda i: ' class="n"' if i in numeric else ""
    return ('<div class="wide"><table>' + (f"<caption>{escape(caption)}</caption>" if caption else "") + "<tr>"
            + "".join(f"<th{n(i)}>{escape(h)}</th>" for i, h in enumerate(head)) + "</tr>"
            + "".join("<tr>" + "".join(f"<td{n(i)}>{escape(str(c))}</td>" for i, c in enumerate(r)) + "</tr>" for r in rows) + "</table></div>")


def legend(*items):
    return '<div class="legend">' + "".join(f'<span><i style="background:var(--{c})"></i>{escape(s)}</span>' for c, s in items) + "</div>"


def ticks(top):
    """Round steps from 0 to at least `top`."""
    raw = max(top, 1e-9) / 4
    size = 10 ** math.floor(math.log10(raw))
    step = next(size * k for k in (1, 2, 2.5, 5, 10) if size * k >= raw)
    return [step * i for i in range(math.ceil(top / step - 1e-9) + 1)]


def compare_chart(rows, unit, label):
    """Two marks per row: a pooled value (or its bounds) and the value that weights recordings equally.

    rows: (name, (low, high) or None, value or None, tooltip for each)."""
    left, right, step = 150, 690, 42
    top = max([b[1] for _, b, _, _, _ in rows if b] + [v for _, _, v, _, _ in rows if v is not None] or [1])
    scale = ticks(top)
    x = lambda v: left + (right - left) * v / scale[-1]
    low = step * len(rows) + 4
    out = [f'<line class="grid" x1="{x(t):.1f}" x2="{x(t):.1f}" y1="0" y2="{low}"/>' + text(x(t), low + 18, f"{t:,.10g}{unit}", anchor="middle") for t in scale]
    for i, (name, pooled, equal, tip_pooled, tip_equal) in enumerate(rows):
        y = step * i + 22
        out.append(text(0, y + 4, name, "k"))
        if pooled:
            a, b = x(pooled[0]), x(pooled[1])
            wide = max(b - a, 6)
            out.append(f'<rect x="{(a + b - wide) / 2:.1f}" y="{y - 11}" width="{wide:.1f}" height="8" rx="3" fill="var(--pooled)" {tip(tip_pooled)}/>')
        if equal is not None:
            out.append(f'<circle cx="{x(equal):.1f}" cy="{y + 7}" r="5" fill="var(--equal)" {tip(tip_equal)}/>')
    return f'<svg viewBox="0 0 720 {low + 26}" role="group" aria-label="{escape(label, True)}">{"".join(out)}</svg>'


def bar_chart(rows, outcomes, label):
    """Share of equally likely draws. rows: (name, ways, tooltip)."""
    left, right, step = 150, 640, 28
    scale = ticks(max(w for _, w, _ in rows) / outcomes * 100)
    x = lambda v: left + (right - left) * v / scale[-1]
    low = step * len(rows) + 4
    out = [f'<line class="grid" x1="{x(t):.1f}" x2="{x(t):.1f}" y1="0" y2="{low}"/>' + text(x(t), low + 18, f"{t:g}%", anchor="middle") for t in scale]
    for i, (name, ways, note) in enumerate(rows):
        y, share = step * i + 5, 100 * ways / outcomes
        out.append(text(0, y + 13, name, "k"))
        if ways:
            w = max(x(share) - left, 2)
            c = min(4, w)
            out.append(f'<path d="M{left} {y}h{w - c:.1f}q{c} 0 {c} {c}v{18 - 2 * c}q0 {c} -{c} {c}h-{w - c:.1f}z" fill="var(--equal)" {tip(note)}/>')
        out.append(text(x(share) + 6, y + 13, f"{share:.1f}%"))
    return f'<svg viewBox="0 0 720 {low + 26}" role="group" aria-label="{escape(label, True)}">{"".join(out)}</svg>'


def distance_view(r, group, second):
    """Leave-one-out and resampling for one group and time."""
    d, s = r["leave_one_out"]["distance"]["retuned"][group][second], r["resampling"]["distance"]["retuned"][group][second]
    full, equal = d["published_pooled_median_m"], d["recording_median_m"]
    rows = [("All in this group", None if full is None else (full, full), equal["all"],
             f"Published median over pooled windows: {metres(full)}", f"Median of recording medians: {metres(equal['all'])}")]
    for name in d["recordings"]:
        b, v = d["pooled_window_median_bounds_m"][name], equal["without"][name]
        rows.append((f"without {name}", b if b and b[1] is not None else None, v,
                     f"Without {name}, conditional bound on the pooled-window median: {bounds(b)}", f"Without {name}, median of recording medians: {metres(v)}"))
    spread = s["recording_median_distribution"]
    n = len(d["recordings"])
    bars = "" if not spread else f"""<h3 class="soft" style="margin:22px 0 6px">Redrawing the {n} recordings, all {s['outcomes']} ordered draws</h3><div class="wide">{bar_chart(
        [(metres(e['value_m']), e['ways'], f"{e['ways']} of {s['outcomes']} draws give {metres(e['value_m'])}") for e in spread], s['outcomes'], 'Median of recording medians across all draws')}</div>"""
    hidden = "" if (group, second) == ("accepted", "30") else " hidden"
    return (f'<div data-view="{group}{second}"{hidden}><div class="wide">{compare_chart(rows, " m", f"Median distance {second} s after GPS was withheld, leaving out each recording")}</div>'
            + table(["", "Pooled windows", "Median of recording medians"],
                    [(name, metres(full) if i == 0 else bounds(d["pooled_window_median_bounds_m"][d["recordings"][i - 1]]), metres(v)) for i, (name, _, v, _, _) in enumerate(rows)], numeric=(1, 2)) + bars + "</div>")


def rejection_views(r):
    out = []
    for key, title in (("retuned", "Retuned filter"), ("default", "Default filter")):
        block = r["leave_one_out"]["rejection"][key]
        rows = []
        for name, v in [("All recordings", block["all"])] + [(f"without {k}", v) for k, v in block["without"].items()]:
            p, m = v["pooled_rate"], v["mean_rate"]
            rows.append((name, None if p is None else (100 * p, 100 * p), None if m is None else 100 * m,
                         f"{name}: {v['refused']:,} of {v['fixes']:,} fixes rejected, {percent(p)}", f"{name}: mean of recording rates {percent(m)}"))
        out.append(f'<h3 class="soft" style="margin:18px 0 6px">{title}</h3><div class="wide">{compare_chart(rows, "%", title + ": share of GPS fixes rejected, leaving out each recording")}</div>')
    return "".join(out)


def redraw_rejection(r):
    """Resampled rejection rates in ten-point bins, and how they depend on the recording with the highest rate."""
    s = r["resampling"]["rejection"]["retuned"]
    worst = max(r["recordings"], key=lambda x: x["rejection"]["retuned"]["rate"] or 0)["id"]
    bins = [0] * 10
    for d in s["draws"]:
        bins[min(int(d["pooled_rate"] * 10), 9)] += d["ways"]
    drawn = {k: [d for d in s["draws"] if (d["counts"].get(worst, 0) > 0) == k] for k in (False, True)}
    absent = sum(d["ways"] for d in drawn[False])
    chart = bar_chart([(f"{10 * i} to {10 * i + 10}%", w, f"{w} of {s['outcomes']} draws reject {10 * i} to {10 * i + 10}% of fixes") for i, w in enumerate(bins)],
                      s["outcomes"], "Share of draws by rejection rate")
    return (f"<p>Redrawing the {len(r['recordings'])} recordings gives {s['outcomes']} equally likely ordered draws. {worst} is absent from {absent} of them, {percent(absent / s['outcomes'])}. "
            f"Those draws reject at most {percent(max(d['pooled_rate'] for d in drawn[False]))} of fixes. Every other draw rejects at least {percent(min(d['pooled_rate'] for d in drawn[True]))}.</p>"
            f'<figure><div class="wide">{chart}</div><figcaption>Retuned filter: share of the {s["outcomes"]} draws by pooled rejection rate. This describes sensitivity to which of these recordings were drawn. It does not give a population confidence interval.</figcaption></figure>')


def render(r):
    units, small, paired, loo = r["units"], r["small_sample"], r["paired"], r["leave_one_out"]
    kept, whole, inside = small["accepted"], small["all"], small["all_inside_radius"]
    share = max(r["recordings"], key=lambda x: x["fix_share"])
    last = paired["distance"]["30"]
    head = loo["distance"]["retuned"]["accepted"]["30"]
    without = head["recording_median_m"]["without"].values()
    known = [v for v in without if v is not None]
    worse = f" {' and '.join(last['higher'])} got worse." if last["higher"] else ""
    limit = lambda x: "not applicable" if x["lower"] is None else percent(x["lower"])
    options = lambda items, chosen: "".join(f'<option value="{k}"{" selected" if k == chosen else ""}>{escape(v)}</option>' for k, v in items)
    parts = [f"""<h1>How far do four recordings go?</h1>
<p>The published comparison counts {units['all']['windows']} windows, but they come from {units['all']['recordings']} recordings. Its headline of {metres(head['published_pooled_median_m'])} uses {units['accepted']['windows']} windows from {units['accepted']['recordings']}. Windows from one recording share a vehicle, sensors and a running filter, so the recording is the unit that counts.</p>
<p class="soft">Archived summaries at commit {r['source']['commit'][:7]}. No recording, estimator or simulator was run. Independence between recordings is assumed, not shown. Nothing here is evidence of safety in flight.</p>
<div class="tiles"><div><b>{units['accepted']['recordings']} recordings</b>behind the headline, not {units['accepted']['windows']} independent results</div>
<div><b>{percent(kept['coverage_by_recordings'])}</b>is the most confidence a range of {kept['recordings']} independent recordings can carry for a median</div>
<div><b>{small['recordings_needed_for_95_percent']} recordings</b>would be needed to reach 95% the same way</div></div>
<h2>Leaving out one recording</h2>
<p>At 30 s, the median of recording medians is {metres(head['recording_median_m']['all'])}. Leaving out one recording moves it to between {metres(min(known)) if known else 'an unknown value'} and {metres(max(known)) if known else 'an unknown value'}.</p>
<div class="pick"><label>Windows<select id="group">{options(GROUPS.items(), 'accepted')}</select></label><label>Time without GPS<select id="seconds">{options([(s, s + ' s') for s in SECONDS], '30')}</select></label></div>
{legend(('pooled', 'pooled windows (a bar is a conditional bound)'), ('equal', 'each recording counts once'))}"""]
    parts += [distance_view(r, g, s) for g in GROUPS if g in loo["distance"]["retuned"] for s in SECONDS]
    parts += [f"""<p class="soft">Retuned filter, distance from the withheld receiver fix. A pooled-window median without one recording cannot be computed, because window rows are not published. It can only be bounded. Bounds rest on ranks by size and carry no time order.</p>
<h2>Rejected fixes depend on one recording</h2>
<p>{share['id']} supplies {percent(share['fix_share'])} of all fixes, so pooling by fix gives it more say than the others.</p>
{legend(('pooled', 'each fix counts once'), ('equal', 'each recording counts once'))}{rejection_views(r)}{redraw_rejection(r)}
<h2>Did retuning help?</h2>
<p>Rejections fell in {paired['rejection']['lower_after_retuning']} of {paired['rejection']['of']} recordings. The exact two-sided sign test gives p = {paired['rejection']['p_two_sided']}, the smallest value {paired['rejection']['of']} recordings can produce. The 30 s distance fell in {last['lower_after_retuning']} of {last['of']} (p = {last['p_two_sided']}).{worse}</p>""",
              table(["Recording", "Rejected, default", "Rejected, retuned", "30 s median, default", "30 s median, retuned"],
                    [(x["id"], percent(x["rejection"]["default"]["rate"]), percent(x["rejection"]["retuned"]["rate"]),
                      *(metres(x["distance"][f].get("30", {}).get("median_m")) for f in ("default", "retuned"))) for x in r["recordings"]], numeric=(1, 2, 3, 4)),
              "<h2>Why the unit matters</h2>",
              table(["", "If windows were independent", "Counting recordings"],
                    [("Units behind the headline", kept["windows"], kept["recordings"]),
                     ("Highest confidence for a range around the median", percent(kept["coverage_if_windows_were_independent"]), percent(kept["coverage_by_recordings"])),
                     ("The same with every window included", percent(whole["coverage_if_windows_were_independent"]), percent(whole["coverage_by_recordings"])),
                     ("Units inside the reported 95% radius at 30 s", *(f"{inside[k]['inside']} of {inside[k]['of']}" for k in ("windows", "recordings"))),
                     ("Lower 95% limit on that share", limit(inside["windows"]), limit(inside["recordings"]))], numeric=(1, 2)),
              "<p>The left column overstates what the data supports. The right column still assumes that the recordings are independent and drawn from one population.</p>",
              '<h2>Missing data and cautions</h2><div class="flags">', table(["Kind", "Where", "Detail"], [(KINDS.get(f["kind"], f["kind"]), f["where"], f["detail"]) for f in r["flags"]]), "</div>",
              "<details><summary>Every leave-one-out distance</summary>" + table(
                  ["Filter", "Windows", "Time", "Left out", "Pooled windows", "Recording medians"],
                  [(f, g, s + " s", k, bounds(d["pooled_window_median_bounds_m"][k]), metres(d["recording_median_m"]["without"][k]))
                   for f, groups in loo["distance"].items() for g, times in groups.items() for s, d in times.items() for k in d["recordings"]], numeric=(4, 5)) + "</details>",
              "<h2>Limits</h2><ul>" + "".join(f"<li>{escape(x)}</li>" for x in r["limits"]) + "</ul>"]
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>How far do four recordings go?</title>'
            f'<style>{CSS}</style></head><body><main>{"".join(parts)}</main><div id="tip"></div><script>{JS}</script></body></html>\n')
