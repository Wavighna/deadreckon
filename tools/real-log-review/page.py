"""The visual report: one HTML file with inline SVG, no network and no outside files."""
from __future__ import annotations

import math
from html import escape

FILTER = {"as_shipped": "default", "retuned": "retuned"}

CSS = """
:root{color-scheme:light;--bg:#fff;--ink:#191919;--soft:#666;--line:#e4e4e4;--error:#257de0;--radius:#f47230;--uncut:#00b894;--tuned:#6a4ce2;--plain:#a9a9a9;--wash:#f6f6f6}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#191919;--ink:#efefef;--soft:#9c9c9c;--line:#383838;--error:#338ced;--radius:#e76624;--uncut:#00a888;--tuned:#9887ef;--plain:#777;--wash:#222}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 system-ui,sans-serif}
main{max-width:780px;margin:0 auto;padding:40px 20px 64px}h1{font-size:28px;line-height:1.2;margin:0 0 12px}h2{font-size:20px;line-height:1.3;margin:44px 0 6px}
p{margin:0 0 12px}.soft,figcaption,caption{color:var(--soft);font-size:14px}figure{margin:16px 0 0}.wide{overflow-x:auto}
svg{display:block;width:100%;min-width:600px;height:auto;font:13px system-ui,sans-serif}svg text{fill:var(--soft)}svg text.k{fill:var(--ink)}
.grid{stroke:var(--line);stroke-width:1}.ref{stroke:var(--soft);stroke-width:1.5;stroke-dasharray:6 4}[data-tip]{outline:0}
.legend{display:flex;flex-wrap:wrap;gap:4px 18px;font-size:14px;margin:0 0 6px}.legend i{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:6px;vertical-align:-1px}
table{border-collapse:collapse;width:100%;font-size:14px;margin:12px 0;font-variant-numeric:tabular-nums}th,td{text-align:left;vertical-align:top;padding:7px 14px 7px 0;border-bottom:1px solid var(--line)}
th{font-weight:600}td.n,th.n{text-align:right;white-space:nowrap}caption{text-align:left;padding-bottom:4px}
details{margin:14px 0;border-top:1px solid var(--line);padding-top:10px}summary{cursor:pointer;font-weight:600}ul{padding-left:20px;margin:0}li{margin:5px 0}
#tip{position:fixed;pointer-events:none;background:var(--ink);color:var(--bg);font-size:13px;padding:5px 9px;border-radius:5px;max-width:280px;display:none;z-index:2}
"""
JS = """
const tip=document.getElementById('tip');const show=(e,x,y)=>{const m=e.target.closest&&e.target.closest('[data-tip]');if(!m){tip.style.display='none';return}
tip.textContent=m.dataset.tip;tip.style.display='block';if(x===undefined){const b=m.getBoundingClientRect();x=b.right;y=b.top}
tip.style.left=Math.max(4,Math.min(x+12,innerWidth-tip.offsetWidth-8))+'px';tip.style.top=Math.max(4,y-tip.offsetHeight-10)+'px'};
addEventListener('pointermove',e=>show(e,e.clientX,e.clientY));addEventListener('focusin',e=>show(e));for(const n of ['focusout','scroll'])addEventListener(n,()=>tip.style.display='none');
"""


def metres(x):
    return f"{x:,.0f} m" if x >= 100 else f"{x:.1f} m" if x >= 1 else f"{x:.2f} m"


def span(b):
    """Bounds as text, always as a range so that none reads as a measurement."""
    low, high = b
    if high is None:
        return f"at least {low:,.2f} m" if low else "unbounded"
    return f"{low:,.2f} to {high:,.2f} m" if low else f"at most {high:,.2f} m"


def cell(b):
    """Bounds for a table in metres. Large ones round outwards to whole metres, so they still hold."""
    low, high = b
    if high is None:
        return f"≥ {low:,.2f}" if low else "unbounded"
    small = high < 100
    top = f"{high:,.2f}" if small else f"{math.ceil(high):,}"
    return f"≤ {top}" if not low else f"{low:,.2f}–{top}" if small else f"{math.floor(low):,}–{top}"


def percent(x):
    return "not run" if x is None else f"{100 * x:.1f}%"


def tip(text):
    return f'data-tip="{escape(text, True)}" tabindex="0" role="img" aria-label="{escape(text, True)}"'


def text(x, y, s, cls="", anchor="start"):
    return f'<text x="{x:.1f}" y="{y:.1f}" class="{cls}" text-anchor="{anchor}">{escape(s)}</text>'


def table(head, rows, caption="", numeric=()):
    n = lambda i: ' class="n"' if i in numeric else ""
    return ('<div class="wide"><table>' + (f"<caption>{escape(caption)}</caption>" if caption else "") + "<tr>"
            + "".join(f"<th{n(i)}>{escape(h)}</th>" for i, h in enumerate(head)) + "</tr>"
            + "".join("<tr>" + "".join(f"<td{n(i)}>{escape(str(c))}</td>" for i, c in enumerate(r)) + "</tr>" for r in rows) + "</table></div>")


def legend(*items):
    return '<div class="legend">' + "".join(f'<span><i style="background:var(--{c})"></i>{escape(s)}</span>' for c, s in items) + "</div>"


def ranks_figure(r):
    left, right, step, top = 96, 700, 52, 34
    x = lambda m: left + (right - left) * m / 50
    rows = r["order_statistics"]["rows"]
    logs = list(dict.fromkeys(w["log"] for w in rows))
    low = top + step * len(logs)
    out = [f'<line class="grid" x1="{x(m)}" x2="{x(m)}" y1="{top}" y2="{low}"/>' + text(x(m), low + 18, f"{m} m", anchor="middle") for m in range(0, 51, 10)]
    h = r["headline"]
    for i, log in enumerate(logs):
        y, loose = top + step * i + step / 2, 0
        out.append(text(0, y + 4, log, "k"))
        mine = [w["retuned"]["30"]["error_bounds_m"] for w in rows if w["log"] == log]
        if all(b[0] > 50 for b in mine):
            out.append(text(x(21), y + 4, "both bounds above 8,000 m, not in the headline"))
            continue
        for k, b in enumerate(mine, 1):
            label = f"{log}, rank {k} of {len(mine)} at 30 s: conditional bound, {span(b)}"
            if b[1] - b[0] <= 0.1:
                m = sum(b) / 2
                out.append(f'<rect x="{x(m) - 2.5:.1f}" y="{y - 10}" width="5" height="20" rx="2" fill="var(--error)" {tip(label)}/>')
            else:
                yy = y - 13 + 8 * loose
                loose += 1
                out.append(f'<rect x="{x(b[0]):.1f}" y="{yy - 3}" width="{x(b[1]) - x(b[0]):.1f}" height="6" rx="3" fill="var(--error)" opacity=".3" {tip(label)}/>')
    m = h["published_median_m"]
    out.append(f'<line class="ref" x1="{x(m):.1f}" x2="{x(m):.1f}" y1="{top - 8}" y2="{low}"/>' + text(x(m), top - 14, f"published median {m} m", "k", "middle"))
    return f'<svg viewBox="0 0 720 {low + 26}" role="group" aria-label="Conditional bounds on ranked distances after 30 seconds without GPS, by recording">{"".join(out)}</svg>'


def rejection_figure(r):
    left, right, step = 170, 660, 44
    x = lambda f: left + (right - left) * f
    rows = r["divergence"]["rejection"]
    low = step * len(rows) + 4
    out = [f'<line class="grid" x1="{x(f / 4)}" x2="{x(f / 4)}" y1="0" y2="{low}"/>' + text(x(f / 4), low + 18, f"{25 * f}%", anchor="middle") for f in range(5)]
    for i, row in enumerate(rows):
        y = step * i + 6
        out.append(text(0, y + 20, row["source"], "k"))
        for j, (key, colour) in enumerate((("default", "plain"), ("retuned", "tuned"))):
            v = row[key]
            if v is None:
                continue
            w, yy = max(x(v) - left, 1.5), y + 16 * j
            label = f"{row['source']}, {key} filter: {percent(v)} of fixes rejected"
            c = min(4, w)
            out.append("" if not v else f'<path d="M{left} {yy}h{w - c:.1f}q{c} 0 {c} {c}v{14 - 2 * c}q0 {c} -{c} {c}h-{w - c:.1f}z" fill="var(--{colour})" {tip(label)}/>')
            out.append(text(left + w + 6, yy + 11, percent(v)))
    return f'<svg viewBox="0 0 720 {low + 26}" role="group" aria-label="Share of GPS fixes rejected">{"".join(out)}</svg>'


def growth_figure(r):
    top, low, wide = 40, 230, 236
    y = lambda m: low - (low - top) * (math.log10(m) + 1) / 3.2
    out = []
    for m in (0.1, 1, 10, 100):
        out.append(f'<line class="grid" x1="44" x2="720" y1="{y(m):.1f}" y2="{y(m):.1f}"/>' + text(38, y(m) + 4, f"{m:g} m", anchor="end"))
    for i, (name, g) in enumerate(r["divergence"]["growth"].items()):
        x0 = 56 + wide * i * 0.95
        x = lambda s: x0 + 150 * (s - 5) / 25
        head, _, tail = name.partition(", ")
        out.append(text(x0, 14, f"{head.capitalize()}, {g['windows']} windows", "k") + text(x0, 30, tail))
        ends = []
        for key, colour, label in (("radius_m", "radius", "reported 95% radius"), ("error_m", "error", "without GPS"), ("uncut_m", "uncut", "with GPS")):
            pts = list(zip((5, 10, 20, 30), g[key]))
            out.append(f'<polyline points="{" ".join(f"{x(s):.1f},{y(m):.1f}" for s, m in pts)}" fill="none" stroke="var(--{colour})" stroke-width="2" stroke-linejoin="round"/>')
            out += [f'<circle cx="{x(s):.1f}" cy="{y(m):.1f}" r="4.5" fill="var(--{colour})" stroke="var(--bg)" stroke-width="2" {tip(f"{name}: {label}, median {m} m at {s} s")}/>' for s, m in pts]
            ends.append((y(pts[-1][1]), metres(pts[-1][1])))
        for yy, label in ends:
            out.append(text(x(30) + 9, yy + 4, label))
        out += [text(x(s), low + 18, f"{s} s", anchor="middle") for s in (5, 10, 20, 30)]
    return f'<svg viewBox="0 0 720 {low + 26}" role="group" aria-label="Median distance and reported radius over time, logarithmic scale">{"".join(out)}</svg>'


def render(r):
    h, d, c = r["headline"], r["divergence"], r["claim_counts"]
    g = d["growth"]
    rec, sim = g["recorded, retuned, accepted at cutoff"], g["simulated, retuned, IMU ×10"]
    one = d["retuned_rejections_from_one_log"]
    bad = next(x for x in d["recordings"] if x["log"] == one["log"])
    bias = [x["gyro_bias_over_default_prior"] for x in d["recordings"]]
    wider = [x["gyro_bias_over_simulated_x10"] for x in d["recordings"]]
    alike = min((x for x in d["recordings"] if x is not bad), key=lambda x: abs(x["gyro_bias_estimate_rad_s"] - bad["gyro_bias_estimate_rad_s"]))
    kept, total = d["accepted_at_cutoff"]["Simulated, IMU ×10"]
    s, dropped = d["simulator"], {}
    for log, b in h["median_without_log_bounds_m"].items():
        dropped.setdefault(span(b), []).append(log)
    parts = [f"""<h1>Recorded flight sensors: what the published evidence supports</h1>
<p>The published figures agree with each other. All {r['pooled_figures']['checked']} pooled recorded figures fit the per-recording figures beneath them, and no number in the report conflicts with its stored evidence. The measurements themselves could not be repeated: the raw recordings are not in the repository.</p>
<p class="soft">Commit {r['commit'][:7]}. An offline check of stored summaries. GPS was withheld in software, and the reference is the same receiver's own fix. Nothing here shows real spoofing, true position or safety in flight.</p>
<h2>What the headline median rests on</h2>
<p>The report gives a median of {h['published_median_m']} m after 30 s without GPS. With {h['windows']} windows, that is the mean of the 5th and 6th smallest distances. The published summaries bound the 5th at {span(h['fifth_smallest_bounds_m'])} and the 6th at {span(h['sixth_smallest_bounds_m'])}. A median between two measurements is normal and no contradiction.</p>
<p>The spread does show how much a median of ten depends on which recordings are in it. {' '.join(f"Without {' or without '.join(k)}, it is bounded at {v}." for v, k in dropped.items())}</p>
<figure>{legend(('error', 'conditional bound on one ranked distance (pale: only an upper limit)'))}<div class="wide">{ranks_figure(r)}</div>
<figcaption>Retuned filter, 30 s after GPS was withheld. Each mark bounds a rank within one recording. It is worked out from published medians and 90th percentiles. It is not an observed distance, and the order is by size, not time.</figcaption></figure>""",
             f"""<h2>One recording accounts for most rejected fixes after retuning</h2>
<p>{one['refused']} of the {one['of_all_refused']} rejections come from {one['log']}. Without it the retuned filter rejected {percent(one['rate_without_it'])} of recorded fixes. The simulated runs of the retuned filter rejected none.</p>
<figure>{legend(('plain', 'default filter'), ('tuned', 'retuned filter'))}<div class="wide">{rejection_figure(r)}</div><figcaption>Share of GPS fixes the filter rejected while GPS was available. The retuned filter was not run on the default simulated IMU.</figcaption></figure>""",
             f"""<h2>Where recorded and simulated results part</h2>
<p>With the retuned filter, the recorded median at 30 s is {rec['error_m'][3]} m and the simulated one {sim['error_m'][3]} m. Medians for the three recordings behind it range from {min(h['per_log_medians_m'][k] for k in h['median_without_log_bounds_m'])} to {max(h['per_log_medians_m'][k] for k in h['median_without_log_bounds_m'])} m, so the simulated figure falls inside their spread.</p>
<figure>{legend(('radius', 'reported 95% radius'), ('error', 'distance without GPS'), ('uncut', 'distance with GPS'))}<div class="wide">{growth_figure(r)}</div><figcaption>Medians by time since GPS was withheld, on a logarithmic scale.</figcaption></figure>
<p style="margin-top:16px">Staying inside the radius does not mean the estimate is good. Both windows from {one['log']} ended inside it, although their published median distance was {metres(h['per_log_medians_m'][one['log']])}. An accepted fix at cutoff is no guarantee either: with the default filter and tenfold simulated errors, {kept} of {total} windows began with an accepted fix, and only {d['simulated_x10_accepted_and_inside_at_30_s']} of those {kept} ended inside.</p>""",
             table(["", *(x["log"] for x in d["recordings"]), "Simulator"],
                   [["Median speed", *(f"{x['median_speed_m_s']} m/s" for x in d["recordings"]), "{}–{} m/s commanded".format(*s["commanded_speed_m_s"])],
                    ["Top speed", *(f"{x['top_speed_m_s']} m/s" for x in d["recordings"]), "not stored"],
                    ["GPS fixes per second", *(x["fix_hz"] for x in d["recordings"]), s["fix_hz"]],
                    ["IMU samples per second", *(x["imu_hz"] for x in d["recordings"]), s["imu_hz"]],
                    ["IMU time missing", *(percent(x["imu_time_missing"]) for x in d["recordings"]), "none"],
                    ["Gyro bias, against the default filter's assumption", *(f"{x['gyro_bias_over_default_prior']:.0f}×" for x in d["recordings"]), "about 1× (10× in the tenfold case)"]],
                   "Conditions differ in every row, so no gap can be put down to one cause."),
             f"""<p>The recorded vehicles barely moved. Median speed was {min(x['median_speed_m_s'] for x in d['recordings'])} to {max(x['median_speed_m_s'] for x in d['recordings'])} m/s, which the published report does not mention.</p>
<p><strong>A plausible reason the default filter rejects recorded GPS:</strong> it assumes a very steady gyro. PX4's own bias estimates in these recordings are {min(bias):.0f} to {max(bias):.0f} times that assumption, and {min(wider):.0f} to {max(wider):.0f} times the typical bias in the tenfold simulation. Those estimates come from another filter, and the link is untested.</p>
<p><strong>What sets {one['log']} apart is less clear.</strong> Its gyro bias is close to that of {alike['log']}, which recovered. It is the only recording with IMU time missing ({percent(bad['imu_time_missing'])}). One recording cannot show that this is the cause.</p>
<h2>What is missing</h2>""",
             table(["Missing", "Detail", "Effect"], [[m["what"], m["detail"], m["effect"]] for m in r["missing"]]),
             f"""<h2>Statements checked</h2><p>{c['matches']} match, {c['conflict']} conflicts, {c['narrower']} say more than their evidence and {c['not checkable']} cannot be checked offline. Results describe commit {r['commit'][:7]}. The README count and the rerun script finding are kept as history and are being fixed separately.</p>""",
             table(["Statement", "Where", "Result", "Why"], [[x["what"], x["where"], x["status"] if x["status"] != "narrower" else "wider than its evidence", x["note"] or x["basis"]]
                                                              for x in r["claims"] if x["status"] != "matches"]),
             "<details><summary>Every statement that matches</summary>" + table(["Statement", "Where", "Published", "Evidence", "Basis"],
                [[x["what"], x["where"], x["published"], x["evidence"], x["basis"] + (f" ({x['note']})" if x["note"] else "")] for x in r["claims"] if x["status"] == "matches"]) + "</details>",
             "<details><summary>Conditional bounds by rank</summary><p class=\"soft\">" + escape(r["order_statistics"]["meaning"].replace("`", "")) + "</p>" + "".join(
                 table(["Recording", "Rank", *(f"{t} s" for t in ("5", "10", "20", "30"))],
                       [[w["log"], f"{w['rank']}/{w['of']}", *(cell(w[f][t]["error_bounds_m"]) for t in ("5", "10", "20", "30"))] for w in r["order_statistics"]["rows"]],
                       f"Conditional bounds in metres on ranked distances without GPS, {label} filter. A row is not one window followed through time.", (2, 3, 4, 5)) for f, label in FILTER.items()) + "</details>",
             "<h2>Limits</h2><ul>" + "".join(f"<li>{escape(x)}</li>" for x in r["limits"]) + "</ul>"]
    return (f'<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Recorded flight sensors: evidence check</title>'
            f"<style>{CSS}</style></head><body><main>{''.join(parts)}</main><div id=\"tip\"></div><script>{JS}</script></body></html>\n")
