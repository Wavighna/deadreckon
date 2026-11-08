"""The acceptance report: one HTML file that loads nothing. It only shows what accept.collect worked out."""
import json
import math
from html import escape as esc

from evidence import FIELDS, UNSEEN

ESTIMATORS = {"monitored_ekf": "Monitored EKF", "loose_ekf": "Standard EKF", "dead_reckoning": "No GPS at all"}
FAULTS = {"drift": "gradual spoof", "jump": "sudden jump", "replay": "replayed signal", "loss": "GPS loss", "altitude": "altitude spoof", "gyro_bias": "gyro bias", "accel_bias": "accelerometer bias",
          "gyro_scale": "gyro scale error", "gyro_stuck": "gyro stuck", "imu_noise": "IMU noise"}
NAMES = {"replay_sha256": "Measurements SHA-256", "unsafe": "Crossed 50 m sideways", "misled": "Overconfident", "false_alarm": "False alarm", "detection": "Spoof detection", "unsafe_at_s": "Time it crossed 50 m",
         "worst_before_m": "Worst error before the fault", "worst_during_m": "Worst error during it", "worst_after_m": "Worst error after it", "end_m": "Error at the end", "nees": "NEES", "latency_s": "Time to detect",
         "at_start_m": "Error as the fault starts", "at_release_m": "Error as it ends", "mean_nis": "Mean NIS", "nis_epochs": "NIS epochs", "bound_out_s": "Time its 95% radius passed 500 m", "error_out_s": "Time its error passed 500 m",
         "radius_start_m": "95% radius as the fault starts", "radius_release_m": "95% radius as it ends", "radius_end_m": "95% radius at the end", "max_vertical_m": "Worst vertical error", "vertical_at_s": "Time it crossed 20 m vertically"}
EXACT = ("replay_sha256", "unsafe", "misled", "false_alarm", "detection", "latency_s")
STATES = {"agrees": "agrees", "disagrees": "disagrees", "did not finish": "did not finish", "stale": "stale receipt", "changed": "changed receipt", "not run": "not run"}

CSS = """:root{color-scheme:light;--ink:#172d32;--soft:#46615f;--green:#006d62;--red:#a94222;--line:#cfdbd7;--paper:#f4f7f5;--mark:#2a6fc0}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.5 -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;font-variant-numeric:tabular-nums}
main{max-width:1120px;margin:auto;padding:24px 32px 56px}header{display:flex;justify-content:space-between;align-items:baseline;gap:16px;padding:8px 0 14px;border-bottom:2px solid var(--ink)}header b{font-size:21px;letter-spacing:-.6px}header span{color:var(--green);font-size:14px}
h1{font-size:clamp(30px,4.4vw,50px);line-height:1.08;letter-spacing:-.035em;margin:34px 0 12px;max-width:900px;text-wrap:balance}h2{font-size:24px;letter-spacing:-.02em;margin:44px 0 8px}
p,li{max-width:78ch}p{margin:8px 0 14px}ul{padding-left:20px}li{margin:6px 0}.deck{font-size:18px;color:var(--soft)}.small{font-size:14px;color:var(--soft)}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin:24px 0}.cards div{background:#fff;border:1px solid var(--line);border-radius:10px;padding:14px 18px}.cards b{display:block;font-size:30px;line-height:1.2;letter-spacing:-.02em}.cards span{font-size:14px;color:var(--soft)}
.note{background:#fff;border:1px solid var(--line);border-radius:10px;padding:14px 20px;margin:20px 0}.note h2{margin:0 0 4px;font-size:18px}.note p{margin:4px 0}.hash{overflow-wrap:anywhere}
.gaps{background:#fff;border:1px solid var(--red);border-radius:10px;padding:14px 20px;margin:20px 0}.gaps h2{margin:0 0 4px;font-size:18px}.gaps ul{margin:6px 0}
.scroll{overflow-x:auto;background:#fff;border:1px solid var(--line);border-radius:10px}table{border-collapse:collapse;width:100%;font-size:14px}th,td{padding:7px 12px;text-align:right;border-bottom:1px solid #e5eae8;white-space:nowrap;vertical-align:top}
th{font-size:13px;font-weight:600;background:#e9efed;white-space:normal;vertical-align:bottom}th:first-child,td:first-child,.left{text-align:left}tbody tr:last-child td{border-bottom:0}td.wrap{white-space:normal;overflow-wrap:anywhere;text-align:left}
.find{display:flex;flex-wrap:wrap;gap:12px 16px;align-items:end;margin:14px 0}.find span{display:block;font-size:13px;color:var(--soft);margin-bottom:4px}select,button,input{font:inherit;font-size:14px;color:var(--ink);background:#fff;border:1px solid #91a7a1;border-radius:7px;padding:7px 11px;max-width:100%}button{cursor:pointer}:focus-visible{outline:3px solid var(--mark);outline-offset:1px}.find input{width:270px}
#cases{border:1px solid var(--line);border-radius:10px;background:#fff;overflow:hidden}#cases details{border-bottom:1px solid #e5eae8}#cases details:last-child{border:0}#cases summary{cursor:pointer;padding:9px 14px;display:grid;grid-template-columns:210px 140px 1fr 80px 130px;gap:10px;font-size:14px}
#cases summary:hover{background:#f0f5f3}#cases summary::marker{content:""}#cases summary span:first-child::before{content:"+";display:inline-block;width:16px;color:var(--soft)}#cases details[open] summary span:first-child::before{content:"\\2212"}
.inside{padding:4px 14px 16px 30px;font-size:14px}.inside dl{display:grid;grid-template-columns:190px 1fr;gap:4px 12px;margin:0 0 12px}.inside dt{color:var(--soft)}.inside dd{margin:0;overflow-wrap:anywhere}.inside h3{font-size:15px;margin:14px 0 6px}.inside table{font-size:13px}.inside th,.inside td{padding:5px 10px}
pre{font:13px/1.55 ui-monospace,SFMono-Regular,Menlo,monospace;background:var(--ink);color:#e6f8ee;border-radius:8px;padding:12px 14px;margin:0 0 8px;white-space:pre-wrap;overflow-wrap:anywhere}.good{color:var(--green)}.bad{color:var(--red);font-weight:600}.mute{color:var(--soft)}.none{padding:18px 20px;color:var(--soft)}
details>summary{cursor:pointer}.more{margin:12px 0}.more>summary{font-weight:600}
@media(max-width:820px){main{padding:14px 15px 40px}.cards{grid-template-columns:1fr 1fr}#cases summary{grid-template-columns:1fr 1fr;gap:2px 10px}.inside{padding-left:14px}.inside dl{grid-template-columns:1fr;gap:0}.inside dd{margin-bottom:6px}.find label,.find input,.find select{width:100%}}"""

JS = """const d=JSON.parse(document.getElementById("data").textContent),$=i=>document.getElementById(i);
const el=(t,p,...k)=>{const e=Object.assign(document.createElement(t),p||{});e.append(...k.filter(x=>x!=null));return e};
const show=v=>v===null?"none":v===undefined?"not observable":typeof v==="boolean"?(v?"yes":"no"):typeof v==="number"?String(+v.toPrecision(6)):v.length===64?v.slice(0,16)+"\\u2026":v.replaceAll("_"," ");
const cell=(t,c)=>el("td",{textContent:t,className:c||""});
const TEXT={agrees:"agrees",differs:"differs",absent:"no value on either side",unseen:"not observable",missing:"missing"};
function flight(name,f){const rows=d.fields.map(([k,n],i)=>el("tr",null,cell(n),cell(show(f.r[i])),cell(k in d.unseen?"\\u2013":show(f.c[i])),cell(k in d.unseen?"\\u2013":show(f.a[i])),cell(TEXT[f.s[i]],f.s[i]==="agrees"?"good":f.s[i]==="absent"||f.s[i]==="unseen"?"mute":"bad")));
 return[el("h3",{textContent:name+", run "+f.run+" of the block"}),el("div",{className:"scroll"},el("table",null,el("thead",null,el("tr",null,...["Value","Ledger","This replay","Worked out from its samples","Result"].map(t=>el("th",{textContent:t})))),el("tbody",null,...rows)))]}
function open(x){const facts=[["Seed",x.seed],["Scenario",x.scenario],["Result",d.states[x.state]+(x.why.length?": "+x.why.join("; "):"")]];
 if(x.past.length>1)facts.push(["Every attempt",x.past.join(", then ")]);
 if(x.p)facts.push(["Took",`${x.p.wall_s} s, ${x.p.cpu_s} s of processor time, ${x.p.peak_mb} MB, exit code ${x.p.exit}`],["Started",x.at]);
 if(x.earlier)facts.push(["Against the campaign's own replay",x.earlier==="identical"?"identical, to the millimetre it was saved with":x.earlier]);
 if(x.ev)facts.push(["Evidence receipt SHA-256",x.ev]);if(x.sha)facts.push(["This suite's receipt",x.file+", SHA-256 "+x.sha]);
 return el("div",{className:"inside"},el("dl",null,...facts.flatMap(([a,b])=>[el("dt",{textContent:a}),el("dd",{textContent:b})])),el("pre",{textContent:x.command}),...(x.f?Object.entries(x.f).flatMap(([k,f])=>flight(k==="fault"?"The published run":x.slot?"The same flight without the fault":"The published run, a clean flight",f)):[]))}
function draw(){const q=$("find").value.trim().toLowerCase(),s=$("state").value,e=$("estimator").value;
 const list=d.cases.filter(x=>(s==="all"||x.state===s||s==="gap"&&x.state!=="agrees"||s==="again"&&x.past.length>1)&&(e==="all"||x.estimator===e)&&(!q||(x.id+" block "+x.block+" "+x.seed+" "+x.scenario+" "+x.kind+" "+(x.hash||"")).toLowerCase().includes(q)));
 $("found").textContent=`Showing ${list.length} of ${d.cases.length}.`;
 $("cases").replaceChildren(...(list.length?list.map(x=>{const b=el("details",null,el("summary",null,el("span",{textContent:`Block ${x.block}, slot ${x.slot}, index ${x.index}`}),el("span",{textContent:d.estimators[x.estimator]}),el("span",{textContent:x.kind}),el("span",{textContent:x.p?x.p.wall_s.toFixed(1)+" s":""}),el("span",{textContent:d.states[x.state],className:x.state==="agrees"?"good":"bad"})));
  b.addEventListener("toggle",()=>{if(b.open&&b.children.length<2)b.append(open(x))});return b}):[el("div",{className:"none",textContent:"No case fits. Widen the filters or clear the search."})]))}
for(const i of["find","state","estimator"])$(i).addEventListener("input",draw);draw();"""


def number(x):
    return f"{x:,}"


def table(head, rows, wrap=()):
    left = " class=left"
    top = "".join(f"<th{left if i in wrap else str()}>{h}</th>" for i, h in enumerate(head))
    cells = lambda r: "".join(f"<td{' class=wrap' if i in wrap else ''}>{c}</td>" for i, c in enumerate(r))
    return f"<div class=scroll><table><thead><tr>{top}</tr></thead><tbody>{''.join(f'<tr>{cells(r)}</tr>' for r in rows)}</tbody></table></div>"


def rule(k, tol):
    if k in UNSEEN:
        return "cannot be observed"
    if k in EXACT:
        return "exactly equal"
    if k.endswith("_s"):
        return f"within {tol['times_s']:g} s"
    return f"within {tol['relative'] * 100:g}%" if k == "nees" else f"within {tol['metres']:g} m, or {tol['relative'] * 100:g}% if larger"


def plain(x):
    """Two significant digits, never in powers of ten."""
    return f"{x:.{max(0, 1 - math.floor(math.log10(x)))}f}"


def widest(v, k):
    if "largest_difference" not in v:
        return "–"
    gap, share, unit = v["largest_difference"], v["share_of_allowed"], "" if k == "nees" else " s" if k.endswith("_s") else " m"
    return "0" if gap == 0 else plain(gap) + unit + ("" if share is None else f" ({plain(share * 100)}% of it)")


def kind(scenario):
    faults = [FAULTS.get(p.partition(":")[0], p.partition(":")[0]) for p in scenario.split("+")[:-1]]
    return (" + ".join(faults) or "no fault").capitalize()


def small(v):
    return float(f"{v:.9g}") if type(v) is float else v


def sessions(lines):
    out = []
    for x in lines:
        if x["event"] == "session":
            out.append([x["at"], x["workers"], x["kept"], x["to_run"], "no ending on record: killed, or still running", "–", "–", "–"])
        elif out:
            end = {"ended": "ran to the end", "interrupted": "interrupted"}.get(x["event"], "halted: " + x.get("why", ""))
            out[-1][4:] = [end, x["ran"], f"{x['wall_s'] / 60:.1f} min", f"{x['most_disk_mb']:g} MB"]
    return [[esc(str(c)) for c in r] for r in out]


def threshold(n):
    """The case whose error sat on the limit, with both heights in full."""
    limit = n["limit_m"]
    side = lambda v: f"{v:.6f} m, {'over' if v > limit else 'not over'}"
    at = next(s for s in n["samples"] if s["t_s"] == n["command"])
    ours, theirs = at["replay_m"], at["campaign_filter_m"]
    rows = [[f"{s['t_s']:.1f} s", side(s["campaign_filter_m"]), side(s["replay_m"]), f"{s['campaign_filter_m']:.3f} and {s['replay_m']:.3f}"] for s in n["samples"]]
    return f"""<h2>The case that sat on the limit</h2>
<p>In {esc(n['case'])} the ledger says that the height error passed {limit:g} m at {n['ledger']:g} s. The replay says {n['command']:g} s, one sample earlier. At {n['command']:g} s the replay's error was {ours:.6f} m, which is {(ours - limit) * 1000:.3f} mm over the limit. The campaign's filter gave {theirs:.6f} m, which is {(limit - theirs) * 1000:.3f} mm under it.</p>
{table(['Time', "Campaign's filter", 'This replay', 'Both, shown to three decimals'], rows)}
<ul><li><b>Why they differ.</b> The campaign flew many runs at once, and a replay flies one. Its code says that the two round differently in the last digits. Here that came to {abs(ours - theirs) * 1000:.2f} mm.</li>
<li><b>Display rounding is something else.</b> To three decimals both heights read {ours:.3f} m. No verdict is taken from a rounded number: each one compares the full value with {limit:g} m.</li>
<li><b>Why it agrees.</b> The campaign allows {n['tolerance_s']:g} s for a time, and one sample is {n['tolerance_s']:g} s. That tolerance was not changed. Two samples would have been a disagreement.</li>
<li><b>Where the campaign's height comes from.</b> The ledger does not hold it. It was measured again with the pinned code's own filter for many runs, which gave the ledger's measurements hash, crossing time and largest height error for this run.</li></ul>"""


def render(x):
    n, c, tol, fields = x["cases"], x["counts"], x["tolerance"], x["fields"]
    unusable = c["stale"] + c["changed"] + c["not run"]
    gaps = [r for r in x["results"] if r["state"] != "agrees"]
    before = [r for r in x["results"] if len(r["attempts"]) > 1 and "disagrees" in r["attempts"][:-1]]
    failed = [r for r in x["results"] if len(r["attempts"]) > 1 and "did not finish" in r["attempts"][:-1]]
    body = f"""<header><b>deadreckon</b><span>Replay acceptance</span></header>
<h1>{c['agrees']} of {n} published replays agree with the campaign</h1>
<p class=deck>Every replay command listed in the campaign atlas was {'' if not unusable else 'to be '}run again with the pinned code, revision {esc(x['revision'][:7])}, and compared with the campaign's ledger. These are navigation-only simulations. None is an autopilot or a real aircraft.</p>
<div class=cards>{''.join(f'<div><b class={k}>{v}</b><span>{t}</span></div>' for v, t, k in ((c['agrees'], 'agree', 'good'), (c['disagrees'], 'disagree', 'bad' if c['disagrees'] else 'mute'), (c['did not finish'], 'did not finish', 'bad' if c['did not finish'] else 'mute'), (unusable, 'not run, or without a usable receipt', 'bad' if unusable else 'mute')))}</div>"""
    if x.get("amends"):
        a = x["amends"]
        body += f"<div class=note><h2>This is an amended report</h2><p>{'It rests on the same receipts, values, tolerances and results as the first one, and only adds to it.' if not a['changed'] else 'These parts of the results differ from the first one: ' + esc(', '.join(a['changed'])) + '.'} CHANGES.md, in the same folder, says what was added. The first report was left as it was: report.html, SHA-256 <span class=hash>{esc(a['report_sha256'])}</span>.</p></div>"
    if gaps:
        told = [r for r in gaps if r["state"] != "not run"]
        listed = "".join(f"<li>{esc(r['id'])}: {esc(STATES[r['state']])}. {esc('; '.join(r['why']))}</li>" for r in told[:25])
        waiting = f"<li>{c['not run']} not run yet</li>" if c["not run"] else ""
        body += f"<div class=gaps><h2>{len(gaps)} {'case is' if len(gaps) == 1 else 'cases are'} not accepted</h2><ul>{listed}{f'<li>And {len(told) - 25} more, in the list below</li>' if len(told) > 25 else ''}{waiting}</ul></div>"
    if before or failed:
        body += "<div class=gaps><h2>Not every case got its result at the first attempt</h2><ul>" + "".join(f"<li>{esc(r['id'])} disagreed before: {esc(', then '.join(r['attempts']))}</li>" for r in before) + "".join(f"<li>{esc(r['id'])}: {esc(', then '.join(r['attempts']))}</li>" for r in failed if r not in before) + "</ul></div>"
    f, near = x["flights"], x["close_calls"]
    earlier = x["against_published_replay"]
    unseen = max(fields[k]["unseen"] for k in UNSEEN)
    body += f"""<h2>What was compared</h2>
<p>{number(f['checked'])} flights: the {n - unusable - c['did not finish']} published runs with a result, and the clean twin that a command for a faulty run also flies. Each value was compared twice: as the command reports it, and as this suite works it out from the 5 Hz samples the command saved. The measurements' SHA-256 was taken over the saved bytes. The tolerances are the ones the campaign declared. Numbers on this page are rounded for reading. Every comparison and verdict used the full values.</p>
{table(['Value', 'Has to be', 'Agrees', 'Differs', 'Missing', 'No value', 'Not observable', 'Largest difference, and share of what is allowed'],
       [[esc(NAMES[k]), esc(rule(k, tol)), number(fields[k]['agrees']) if k not in UNSEEN else '–', *(f"<span class=bad>{number(fields[k][s])}</span>" if fields[k][s] else '0' for s in ('differs', 'missing')), number(fields[k]['absent']), number(fields[k]['unseen']), esc(widest(fields[k], k))] for k in FIELDS])}
<p class=small>“No value” means that neither side has one: a flight that never crossed a limit has no crossing time. It is counted apart so that it does not look like a comparison of numbers. The ledger keeps six significant digits, so part of every difference is rounding.</p>"""
    if f["checked"]:
        body += "<h2>Closest to the tolerance</h2>" + ("<p>No value used as much as a tenth of its tolerance.</p>" if not near else
            f"<p>{len(near)} {'value' if len(near) == 1 else 'values'} used a tenth or more of the tolerance. Every other number used less.</p>" + table(["Case", "Flight", "Value", "Ledger", "This replay", "Share of what is allowed", "Result"],
            [[esc(r["case"]), "published run" if r["flight"] == "fault" or r["case"].split("-")[1] == "0" else "its clean twin", esc(NAMES[r["field"]]), f"{r['ledger']:g}", f"{r['command']:.6g}", "–" if r["share_of_allowed"] is None else f"{r['share_of_allowed'] * 100:.0f}%", r["result"]] for r in near[:40]]))
        if any(r["field"].endswith("_s") and r["result"] == "agrees" for r in near):
            body += "<p class=small>Times are read at 5 Hz, so a crossing can only move by whole steps of 0.2 s. One step is what the campaign allows. It happens when an error sits almost exactly on the limit at one sample.</p>"
    if x.get("near_threshold"):
        body += threshold(x["near_threshold"])
    if earlier:
        rest = "" if set(earlier) == {"identical"} else f", {earlier.get('close', 0)} were within tolerance and {earlier.get('different', 0)} were different"
        body += f"<p>The campaign also published its own replay of each run. {number(earlier.get('identical', 0))} of {number(sum(earlier.values()))} gave the same measurements hash, the same verdicts and the same worst error to the millimetre{rest}.</p>"
    body += f"""<h2>What could not be checked</h2><ul>
<li>Mean NIS and the number of NIS epochs. The ledger has them for {number(unseen)} of these flights, but the filter does not report its innovations to a replay, so nothing here confirms them.</li>
<li>The {number(x['sample']['campaign_runs'] - n) if x['sample']['campaign_runs'] else ''} other runs of the campaign. The {n} are the ones it drew at random: {x['sample']['crossed_50_m']} that crossed 50 m sideways and {x['sample']['stayed_inside']} that did not. The share of failures in this list is therefore not a rate.</li>
<li>Whether the simulator and the rules for judging are right. A replay uses the same simulator. The errors and verdicts were worked out again by separate code, but to the same definitions.</li>
<li>The ledger's timings. They describe the campaign's own computer time.</li></ul>
<h2>The {n} cases</h2><div class=find><label><span>Result</span><select id=state><option value=all>All</option><option value=gap>Not accepted</option><option value=again>Run more than once</option>{''.join(f'<option value="{esc(k)}">{esc(t.capitalize())}</option>' for k, t in STATES.items() if c[k])}</select></label>
<label><span>Estimator</span><select id=estimator><option value=all>All</option>{''.join(f'<option value={k}>{t}</option>' for k, t in ESTIMATORS.items())}</select></label><label><span>Find a block, seed, fault or hash</span><input type=search id=find autocomplete=off></label></div>
<p class=small id=found></p><noscript><p>The list needs JavaScript. The same results are in results.json and in the receipts folder.</p></noscript><div id=cases></div>"""
    t = x["timing"]
    body += "<h2>How it ran</h2>"
    if t:
        body += f"""<p>{t['cases']} cases took {t['wall_s'] / 60:.0f} minutes of running time in all, at most two at once: {t['median_wall_s']:.1f} s for the middle case and {t['slowest_wall_s']:.1f} s for the slowest, with {t['most_memory_mb']} MB of memory at most for one. Other programs were using the computer, so these times are not a benchmark. {'Each command ran without network access and could write only to a work folder, enforced by macOS.' if x['versions']['confined'] else 'This system has no sandbox-exec, so nothing enforced that the commands stay off the network.'}</p>"""
    rows = sessions(x["journal"]["sessions"])
    body += table(["Session started (UTC)", "At once", "Receipts kept", "To run", "How it ended", "Ran", "Time", "Most disk used"], rows, (4,)) if rows else "<p>Nothing has been run yet.</p>"
    if x["journal"]["superseded"]:
        body += f"<details class=more><summary>{len(x['journal']['superseded'])} receipts were replaced</summary>{table(['Case', 'Kept as', 'Why'], [[esc(s['case']), 'superseded/' + esc(s['as_file']), esc(': '.join(s['because'][:2]))] for s in x['journal']['superseded']], (2,))}</details>"
    if x["journal"]["damaged_lines"]:
        body += f"<p class=small>{x['journal']['damaged_lines']} damaged {'line' if x['journal']['damaged_lines'] == 1 else 'lines'} in the journal, from a crash or an edit. No result rests on a damaged line.</p>"
    versions = {k: v for k, v in x["versions"].items() if k not in ("network_refused", "outside_writes_refused", "confined")}
    body += f"""<h2>Versions and inputs</h2><p>A receipt counts only while all of these are the same.</p>{table(['What', 'Value'], [[esc(k), esc(str(v))] for k, v in {'deadreckon revision': x['revision'], **x['bound_to']}.items()], (1,))}
<details class=more><summary>More about the replaying Python</summary>{table(['What', 'Value'], [[esc(k), esc(str(v))] for k, v in versions.items()], (1,))}</details>
<p class=small>Checksums and the journal show damage, mix-ups and edits to single receipts. They cannot show someone rewriting this whole folder to agree with itself. Running a command again can.</p>"""
    cases = []
    for r in x["results"]:
        y = {**{k: r[k] for k in ("id", "block", "slot", "index", "estimator", "seed", "scenario", "command", "state", "why")}, "past": r["attempts"], "kind": kind(r["scenario"])}
        if "process" in r:
            y.update(p=r["process"], at=r["started"], sha=r["receipt_sha256"], file=f"receipts/{r['block']:04d}-{r['slot']}-{r['index']:02d}.json", ev=(r["evidence"] or {}).get("receipt_sha256"), earlier=r.get("earlier"))
            if r["flights"]:
                y["f"] = {label: {"run": g["run"], **{a: [small(g[b].get(k)) for k in FIELDS] for a, b in (("r", "recorded"), ("c", "command"), ("a", "recomputed"))}, "s": [r["table"][label][k] for k in FIELDS]} for label, g in r["flights"].items()}
                y["hash"] = r["flights"]["fault" if r["slot"] else "control"]["recorded"]["replay_sha256"]
        cases.append(y)
    data = json.dumps({"fields": [[k, NAMES[k]] for k in FIELDS], "unseen": {k: 1 for k in UNSEEN}, "states": STATES, "estimators": ESTIMATORS, "cases": cases}, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    return f"""<!DOCTYPE html><html lang=en><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><meta http-equiv=Content-Security-Policy content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>Replay acceptance: {c['agrees']} of {n}</title><style>{CSS}</style></head><body><main>{body}</main><script type=application/json id=data>{data}</script><script>{JS}</script></body></html>
"""
