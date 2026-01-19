"""A self-contained scoreboard: results, methodology, limitations, cost and how to reproduce — one HTML file.

Everything on the page is generated from real runs passed in: the leaderboard from scored bench reports
(each carrying its replay hashes), the cost from a measured search. Nothing here is hand-entered, so the
page can't drift from the numbers. Host it anywhere static (GitHub Pages, say) to make it a live board.
"""
from __future__ import annotations

import html
import json
from datetime import date

LIMITATIONS = [
    "The simulator is open, so anyone with a public seed can work out the truth. A trustworthy ranked "
    "board needs secret seeds revealed after each round; that is not built yet, so these are practice results.",
    "Nothing transmits. Threats are arithmetic on simulated pseudoranges — no RF, no signal generation, "
    "no receiver-specific attack recipes.",
    "Gravity stops at J2 and there is no aerodynamic model; truth and the reference filters share the same "
    "formulas, so the board does not test gravity or force modelling.",
    "\"Unsafe\" in the search is a moment-to-moment test (true error over the limit for a second), which is "
    "not the same as never recovering — many filters do recover once the real signal returns.",
]


def esc(x):
    return html.escape(str(x))


def _leaderboard_rows(reports):
    names = list(reports[0]["phases"])
    body = []
    for r in sorted(reports, key=lambda r: -r["score"]):
        cells = [f"<td class='name'>{esc(r['estimator'].split(':')[-1])}</td>",
                 f"<td class='score'>{r['score']:.1f}</td>"]
        for n in names:
            p = r["phases"][n]
            x = p["anees"] / 3
            nees = f"{x:,.0f}x" if x >= 10 else f"{x:.2f}x"
            cells.append(f"<td>{p['cep50']:.1f} / {p['cep90']:.1f} m</td><td>{esc(nees)}</td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    head = "<th>estimator</th><th>score</th>" + "".join(
        f"<th>{esc(n)} CEP50/90</th><th>NEES</th>" for n in names)
    return head, "\n".join(body)


def render(data: dict) -> str:
    """`data`: {threat, reports, cost, reproduce, generated}. Returns one standalone HTML document."""
    reports = data["reports"]
    head, rows = _leaderboard_rows(reports)
    first = reports[0]
    cost = data["cost"]
    lim = "\n".join(f"<li>{esc(t)}</li>" for t in LIMITATIONS)
    repro = "\n".join(f"<span class='prompt'>$</span> {esc(c)}" for c in data["reproduce"])
    hashes = "\n".join(f"<code>{esc(h)}</code>" for h in first["replay_sha256"][:5])
    more = "" if first["runs"] <= 5 else f"<p class='muted'>…and {first['runs'] - 5} more, one per seed.</p>"
    return TEMPLATE.format(
        threat=esc(data["threat"]), generated=esc(data["generated"]),
        sim=esc(first["sim_version"]), weights=esc(first["weights_version"]),
        runs=first["runs"], head=head, rows=rows, limitations=lim, reproduce=repro,
        hashes=hashes, more=more,
        flights=cost["flights"], wall=f"{cost['wall_s']:g}", workers=cost["workers"],
        core_s=f"{cost['core_seconds']:g}", per=f"{cost['flights_per_core_s']:g}",
        million=f"{cost['million_flights_core_hours']:g}")


TEMPLATE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>deadreckon scoreboard</title>
<style>
  :root {{ --ink:#1a1d21; --muted:#5b6670; --line:#e3e7ea; --surface:#ffffff; --bg:#f6f8f9; --accent:#1fa893; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--ink);
    font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif; }}
  main {{ max-width:880px; margin:0 auto; padding:48px 24px 72px; }}
  h1 {{ font-size:28px; margin:0 0 4px; letter-spacing:-0.01em; }}
  h2 {{ font-size:18px; margin:40px 0 12px; }}
  .sub {{ color:var(--muted); margin:0 0 8px; }}
  .muted {{ color:var(--muted); font-size:13px; }}
  table {{ width:100%; border-collapse:collapse; margin-top:8px; background:var(--surface);
    border:1px solid var(--line); border-radius:10px; overflow:hidden; font-variant-numeric:tabular-nums; }}
  th,td {{ text-align:right; padding:10px 12px; border-bottom:1px solid var(--line); }}
  th {{ font-size:12px; text-transform:uppercase; letter-spacing:0.03em; color:var(--muted); font-weight:600; }}
  th:first-child, td.name {{ text-align:left; }}
  tr:last-child td {{ border-bottom:none; }}
  td.name {{ font-weight:600; }}
  td.score {{ font-weight:700; color:var(--accent); }}
  .cost {{ display:flex; flex-wrap:wrap; gap:20px; background:var(--surface); border:1px solid var(--line);
    border-radius:10px; padding:16px 20px; }}
  .cost div {{ min-width:120px; }}
  .cost b {{ display:block; font-size:22px; font-variant-numeric:tabular-nums; }}
  .cost span {{ color:var(--muted); font-size:13px; }}
  ul {{ padding-left:20px; }} li {{ margin:6px 0; }}
  pre {{ background:#11151a; color:#e6edf3; border-radius:10px; padding:16px 18px; overflow:auto; font-size:13px; }}
  .prompt {{ color:var(--accent); user-select:none; }}
  code {{ display:block; color:var(--muted); font-size:12px; word-break:break-all; }}
  footer {{ margin-top:48px; color:var(--muted); font-size:13px; border-top:1px solid var(--line); padding-top:16px; }}
</style></head>
<body><main>
  <h1>deadreckon scoreboard</h1>
  <p class="sub">What navigation does when GPS lies — measured, replayable, and open. Threat:
    <b>{threat}</b>. {runs} seeds. Generated {generated}.</p>

  <h2>Leaderboard</h2>
  <table><thead><tr>{head}</tr></thead><tbody>
  {rows}
  </tbody></table>
  <p class="muted">Score is a weighted geometric mean of accuracy (CEP) and honesty (NEES), out of 100, so
    neither buys the other. NEES is relative to an honest filter: 1× is honest, 100× is badly overconfident.
    Phases are before / during / after the threat.</p>

  <h2>Cost</h2>
  <div class="cost">
    <div><b>{flights}</b><span>flights</span></div>
    <div><b>{wall}s</b><span>wall, {workers} workers</span></div>
    <div><b>{core_s}</b><span>core-seconds</span></div>
    <div><b>{per}</b><span>flights / core-second</span></div>
    <div><b>{million}</b><span>core-hours per million flights</span></div>
  </div>
  <p class="muted">The per-flight rate is measured on this run at {workers} workers; the million-flight
    figure is that rate extrapolated, not a million flights actually flown. The workload is memory-bound,
    so throughput scales sub-linearly past a handful of workers — more cores finish sooner but cost more
    core-hours.</p>

  <h2>Methodology</h2>
  <p>Each estimator runs sealed in its own process and sees one measurement at a time — never the truth,
    the seed or the threat. A run is identified by the SHA-256 of its quantised measurements, and the
    scorer recomputes truth from the seed and rejects any submission whose hash differs. Scoring rules are
    versioned (sim {sim}, weights {weights}).</p>

  <h2>Limitations</h2>
  <ul>{limitations}</ul>

  <h2>Reproduce</h2>
  <pre>{reproduce}</pre>
  <p class="muted">First replay hashes for the top row (one per seed):</p>
  {hashes}
  {more}

  <footer>deadreckon · ground truth for navigation that has to work when GPS lies.
    This is a practice board; see CONSTRAINTS.md for the full rules and schedule.</footer>
</main></body></html>
"""


def write(path, data):
    with open(path, "w", encoding="utf-8") as f:
        f.write(render(data))
    with open(path.rsplit(".", 1)[0] + ".json", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)


def today():
    return date.today().isoformat()
