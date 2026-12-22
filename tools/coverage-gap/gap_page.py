"""The coverage-gap report: one HTML file that loads nothing. It only shows what coverage.json and next-sample.json hold."""
import json
from html import escape as esc

ESTIMATORS = {"monitored_ekf": "Monitored EKF", "loose_ekf": "Standard EKF", "dead_reckoning": "No GPS at all"}
FAULTS = {"drift": "Gradual spoof", "jump": "Sudden jump", "replay": "Replayed signal", "loss": "GPS loss",
          "altitude": "Altitude spoof", "gyro_bias": "Gyro bias", "accel_bias": "Accelerometer bias",
          "gyro_scale": "Gyro scale error", "gyro_stuck": "Gyro stuck", "imu_noise": "IMU noise"}
CONDITIONS = {"control": "No fault", "control_poor_imu": "No fault, IMU worse than its datasheet", **FAULTS,
              "two_faults": "Two faults", "three_faults": "Three faults"}
# word in a cell, meaning; the drawn marks fill up as the evidence grows
STATUS = {"gap": ("gap", "no check of any kind"),
          "paired_only": ("paired only", "only clean twins were checked, and the draw did not pick them"),
          "thin": ("thin", "checked, but too few times to reach {target}"),
          "covered": ("covered", "checked {target} times or more, or every run there is was checked"),
          "absent": ("no runs", "the campaign has no such flight, so nothing is missing")}
# title, what to know when reading it
DIMENSIONS = {
    "estimator": ("Estimator", ""),
    "condition": ("Condition", "One fault alone, two or three together, or none."),
    "outcome": ("Outcome", ""),
    "family": ("Each fault, alone or not", "A flight with two faults counts under both, so the shares add up to more than 100%."),
    "strength": ("Strength of a single fault", "Only flights with one fault. Low, middle and high are thirds of the range the campaign drew from."),
    "overconfident": ("Overconfident", "Over {h} m sideways while the estimator's own 95% radius stayed inside that limit."),
    "false_alarm": ("False alarm", "The estimator reported spoofing when there was none."),
    "detection": ("Spoof detection", ""),
    "airspeed": ("Airspeed", ""),
    "imu": ("IMU quality", "Errors compared with the IMU's datasheet."),
    "gust": ("Gusts", "Compared with normal turbulence."),
    "start": ("When the fault window starts", "Clean flights have a window too. Nothing happens in it."),
    "length": ("How long the fault window lasts", "Clean flights have a window too. Nothing happens in it.")}
LEVELS = {"estimator": ESTIMATORS, "condition": CONDITIONS, "family": FAULTS,
          "overconfident": {"yes": "Overconfident", "no": "Not overconfident"},
          "false_alarm": {"yes": "False alarm", "no": "No false alarm"},
          "detection": {"none": "No spoof to detect", "detected": "Detected", "missed": "Missed",
                        "alarmed_before_onset": "Alarm already on before the spoof"},
          "imu": {"datasheet": "As its datasheet or better", "to_3x": "Up to 3 times worse", "over_3x": "More than 3 times worse"}}
UNITS = {"airspeed": "m/s", "gust": "times normal", "start": "s", "length": "s"}

CSS = """:root{color-scheme:light;--ink:#172d32;--soft:#46615f;--green:#006d62;--red:#a94222;--line:#cfdbd7;--paper:#f4f7f5;--mark:#2a6fc0;--campaign:#f47230;--rule:#257de0;--band:#b6d5f8;--sample:#00b894}
*{box-sizing:border-box}body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.5 -apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;font-variant-numeric:tabular-nums}
@media(prefers-reduced-motion:no-preference){html{scroll-behavior:smooth}}
main{max-width:1120px;margin:auto;padding:24px 32px 56px}header{display:flex;justify-content:space-between;align-items:baseline;gap:16px;padding:8px 0 14px;border-bottom:2px solid var(--ink)}header b{font-size:21px;letter-spacing:-.6px}header span{color:var(--green);font-size:14px}
h1{font-size:clamp(30px,4.4vw,50px);line-height:1.08;letter-spacing:-.035em;margin:34px 0 12px;max-width:900px;text-wrap:balance}h2{font-size:24px;letter-spacing:-.02em;margin:44px 0 8px}h3{font-size:16px;margin:24px 0 6px}
p,li{max-width:78ch}p{margin:8px 0 14px}ul{padding-left:20px}li{margin:6px 0}.deck{font-size:18px;color:var(--soft)}.small{font-size:14px;color:var(--soft)}
.cards{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin:24px 0}.cards div{background:#fff;border:1px solid var(--line);border-radius:10px;padding:14px 18px}.cards b{display:block;font-size:30px;line-height:1.2;letter-spacing:-.02em;font-variant-numeric:normal}.cards span{font-size:14px;color:var(--soft)}
.note{background:#fff;border:1px solid var(--line);border-radius:10px;padding:14px 20px;margin:20px 0}.note h3{margin:0 0 4px;font-size:18px}.note p{margin:4px 0}.alert{border-color:var(--red)}
.scroll{overflow:auto;background:#fff;border:1px solid var(--line);border-radius:10px}.tall{max-height:520px}table{border-collapse:collapse;width:100%;font-size:14px}th,td{padding:7px 12px;text-align:right;border-bottom:1px solid #e5eae8;white-space:nowrap;vertical-align:top}
th{font-size:13px;font-weight:600;background:#e9efed;white-space:normal;vertical-align:bottom;position:sticky;top:0;min-width:84px}.left{text-align:left}tbody tr:last-child td{border-bottom:0}.long{min-width:250px;white-space:normal;overflow-wrap:anywhere}#rows td{white-space:normal;min-width:104px}#rows td:first-child{white-space:nowrap}.none{padding:10px 14px;color:var(--soft);font-size:14px}
.find{display:flex;flex-wrap:wrap;gap:12px 16px;align-items:end;margin:14px 0}.find span{display:block;font-size:13px;color:var(--soft);margin-bottom:4px}select,input{font:inherit;font-size:14px;color:var(--ink);background:#fff;border:1px solid #91a7a1;border-radius:7px;padding:0 11px;height:36px;max-width:100%}.find input{width:270px}:focus-visible{outline:3px solid var(--mark);outline-offset:1px}
fieldset{border:0;padding:0;margin:14px 0 6px;display:flex;flex-wrap:wrap;gap:8px}legend{font-size:13px;color:var(--soft);padding:0;margin-bottom:4px}fieldset label{font-size:14px;background:#fff;border:1px solid #91a7a1;border-radius:7px;padding:6px 12px 6px 9px;cursor:pointer}fieldset label:has(:checked){border-color:var(--ink);box-shadow:inset 0 0 0 1px var(--ink)}fieldset input{height:auto;margin:0 7px 0 0;accent-color:var(--ink)}
.legend{list-style:none;padding:0;margin:14px 0;font-size:14px}.legend li{display:grid;grid-template-columns:112px 1fr;gap:10px;margin:4px 0;align-items:center;max-width:none}.legend b{border-radius:6px;padding:2px 8px;font-weight:600;white-space:nowrap}
.mark{display:inline-block;width:11px;height:11px;margin-right:4px;vertical-align:-1px;border:1.5px solid;border-radius:50%;background:conic-gradient(currentColor var(--fill,0%),transparent 0)}.paired_only .mark{--fill:25%}.thin .mark{--fill:50%}.covered .mark{--fill:100%}.absent .mark{height:0;border-width:1px 0;border-radius:0;vertical-align:4px;margin-right:0}.legend .absent .mark{margin-right:5px}
.gap{background:#fbe0d8;box-shadow:inset 0 0 0 1.5px var(--red)}.paired_only{background:#fdebcd}.thin{background:#fdf6d8}.covered{background:#d9eee8}.absent{background:transparent;box-shadow:inset 0 0 0 1px #c3cfcb;color:var(--soft)}
#panels{display:grid;grid-template-columns:446fr 296fr 296fr;gap:12px;align-items:end}#panels h3{margin:14px 0 2px 3px}#panels h3 span{font-weight:400;font-size:13px;color:var(--soft)}
.grid{table-layout:fixed;border-collapse:separate;border-spacing:3px}.grid th,.grid td{background:none;border:0;padding:0;position:static;min-width:0;font-size:13px;line-height:1.25}.grid thead th{height:66px;font-size:12px;text-align:center;padding:0 2px 3px}.grid tbody th{text-align:left;vertical-align:middle;font-weight:500;padding-right:6px}.grid .name{width:150px}
.grid button{font:inherit;color:inherit;display:block;width:100%;min-height:44px;border:0;border-radius:6px;padding:4px 2px;cursor:pointer;text-align:center}.grid button b,.grid button>span{display:block;font-size:11px}.grid button b{font-size:13px;font-weight:600;white-space:nowrap;letter-spacing:-.02em}.grid button:hover{filter:brightness(.95)}.grid button[aria-pressed=true]{box-shadow:inset 0 0 0 2.5px var(--ink)}
@media(min-width:1100px){.panel+.panel .name{display:none}}
#detail dl{display:grid;grid-template-columns:repeat(5,1fr);gap:4px 18px;margin:12px 0}#detail dt{font-size:13px;color:var(--soft)}#detail dd{margin:0;font-size:20px;font-weight:600}#detail h4{margin:16px 0 6px;font-size:14px}#detail .scroll{max-height:300px}
.key{display:flex;flex-wrap:wrap;gap:6px 22px;font-size:14px;margin:10px 0}.key span{display:inline-flex;align-items:center;gap:8px}.key i{position:relative;flex:none;width:26px;height:16px}.key i *{left:50%}
.chart{list-style:none;margin:0;padding:14px 18px 10px;background:#fff;border:1px solid var(--line);border-radius:10px;font-size:14px}.chart li{position:relative;display:grid;grid-template-columns:250px 1fr 76px;gap:0 14px;align-items:center;max-width:none;margin:0;padding:2px 0}.chart li:hover{background:#f0f5f3}.chart .value{text-align:right}.head{font-size:13px;color:var(--soft)}
.plot{position:relative;height:28px}.plot u,.plot s,.plot em,.plot q,.plot small{position:absolute;top:50%;transform:translate(-50%,-50%)}.plot u{width:1px;height:32px;background:#e3e9e7}.plot small{color:var(--soft);font-size:13px}
.band{position:absolute;top:50%;height:12px;margin-top:-6px;background:var(--band);border-radius:4px}.key .band{left:0;width:26px}s{width:3px;height:18px;background:var(--rule);border-radius:1px}em{width:11px;height:11px;background:var(--campaign);rotate:45deg;transform-origin:0 0;box-shadow:0 0 0 2px #fff}q{width:12px;height:12px;border-radius:50%;background:var(--sample);box-shadow:0 0 0 2px #fff;quotes:none}.key i :is(s,em,q){position:absolute;top:50%;transform:translate(-50%,-50%)}
.tag{display:inline-block;border:1px solid var(--ink);border-radius:5px;padding:0 6px;font-size:12px;font-weight:600;background:#fdf6d8;margin-left:6px}.tip{position:absolute;left:264px;top:100%;z-index:2;background:var(--ink);color:#fff;border-radius:7px;padding:7px 11px;font-size:13px;opacity:0;pointer-events:none}.chart li:hover .tip{opacity:1}
details>summary{cursor:pointer}.more{margin:12px 0}.more>summary{font-weight:600;margin-bottom:8px}
@media(max-width:1099px){#panels{grid-template-columns:1fr}}
@media(max-width:820px){main{padding:14px 15px 40px}.cards{grid-template-columns:1fr 1fr}.find label,.find input,.find select{width:100%}.grid .name{width:88px}.grid tbody th{font-size:12px;overflow-wrap:anywhere}#detail dl{grid-template-columns:1fr 1fr}.chart{padding:12px}.chart li{grid-template-columns:1fr 60px}.chart .plot{grid-column:1/-1;grid-row:2;margin:0 8px}.tip{left:0}.legend li{align-items:start}}
@media(max-width:520px){.grid button{min-height:58px}.grid .mark{display:block;margin:0 auto 3px}.grid .absent .mark{margin:5px auto}.grid tbody th{font-size:11.5px;padding-right:2px}}"""

JS = r"""const d = JSON.parse(document.getElementById("data").textContent);
const $ = id => document.getElementById(id);
const el = (tag, props, ...kids) => {
  const e = Object.assign(document.createElement(tag), props);
  e.append(...kids.filter(k => k != null));
  return e;
};
const num = v => v == null ? "\u2013" : v > 0 && v < 0.005 ? "under 0.01" : v.toLocaleString("en-US", {maximumFractionDigits: v < 10 ? 2 : 1});
const pct = (v, digits = 2) => v == null ? "\u2013" : v > 0 && 100 * v < 10 ** -digits / 2 ? "under " + 10 ** -digits + "%" : (100 * v).toFixed(digits) + "%";
const points = v => v == null ? "\u2013" : (v > 0 ? "+" : "") + (100 * v).toFixed(2);
const many = (n, one, more) => num(n) + " " + (n === 1 ? one : more);
const long = text => el("div", {className: "long", textContent: text});

function table(head, rows, left, empty) {
  if (!rows.length) return el("div", {className: "none", textContent: empty});
  const line = (tag, cells) => el("tr", {}, ...cells.map((c, i) => el(tag, {className: i < left ? "left" : ""}, c)));
  return el("table", {}, el("thead", {}, line("th", head)), el("tbody", {}, ...rows.map(r => line("td", r))));
}

// The matrix
const same = (a, b) => a.estimator === b.estimator && a.condition === b.condition && a.outcome === b.outcome;
const kind = c => [d.names.estimator[c.estimator], d.names.condition[c.condition], d.names.outcome[c.outcome]];
const ratio = c => d.sample && c.population ? (c.sampled / d.sample) / (c.population / d.runs) : null;
const SHOW = {
  checked: c => num(c.sampled) + (c.paired ? "+" + num(c.paired) : ""),
  share: c => ratio(c) == null ? "\u2013" : ratio(c).toFixed(2) + "x",
  population: c => num(c.population),
  proposed: c => num(c.proposed)};
const buttons = new Map();   // button -> its cell, row by row over all panels
let picked;

function drawPanels() {
  const {estimators, conditions, outcomes, cells} = d.matrix;
  const bodies = estimators.map(() => el("tbody"));
  for (const condition of conditions) estimators.forEach((estimator, i) => {
    const row = el("tr", {}, el("th", {scope: "row", className: "name", textContent: d.names.condition[condition]}));
    for (const outcome of outcomes) {
      const button = el("button", {type: "button", tabIndex: -1}, el("b", {}, el("i", {className: "mark"}), el("span")), el("span"));
      buttons.set(button, cells.find(c => same(c, {estimator, condition, outcome})));
      row.append(el("td", {}, button));
    }
    bodies[i].append(row);
  });
  $("panels").replaceChildren(...estimators.map((estimator, i) => {
    const gaps = cells.filter(c => c.estimator === estimator && c.status === "gap").length;
    const head = outcomes.map(o => el("th", {scope: "col", textContent: d.names.outcome[o].replace(" m ", "\u00a0m ")}));
    return el("section", {className: "panel"},
      el("h3", {}, d.names.estimator[estimator] + " ", el("span", {textContent: many(gaps, "gap", "gaps")})),
      el("table", {className: "grid"}, el("thead", {}, el("tr", {}, el("td", {className: "name"}), ...head)), bodies[i]));
  }));
}

function fillCells() {
  const choice = document.querySelector("[name=view]:checked"), view = choice.value, label = choice.parentNode.textContent;
  $("viewnote").textContent = d.views[view];
  for (const [button, c] of buttons) {
    const word = d.status[c.status][0], value = c.population ? SHOW[view](c) : "";
    button.className = c.status;
    button.querySelector("b span").textContent = value;
    button.lastChild.textContent = word;
    button.setAttribute("aria-label", `${kind(c).join(", ")}: ${word}. ${label}: ${value || "none"}`);
  }
}

function pick(button) {
  if (picked) { picked.setAttribute("aria-pressed", "false"); picked.tabIndex = -1; }
  picked = button;
  button.setAttribute("aria-pressed", "true");
  button.tabIndex = 0;
  const c = buttons.get(button), [word, about] = d.status[c.status];
  const facts = [["Runs in the campaign", num(c.population)], ["Checked, drawn", num(c.sampled)], ["Checked, clean twins", num(c.paired)],
    ["Expected", num(c.expected)], ["Proposed next", num(c.proposed)]];
  const cases = d.cases.filter(x => same(x, c)), rows = d.rows.filter(x => same(x, c));
  $("detail").replaceChildren(
    el("h3", {textContent: kind(c).join(", ")}), el("p", {textContent: `${word[0].toUpperCase() + word.slice(1)}: ${about}.`}),
    el("dl", {}, ...facts.map(([a, b]) => el("div", {}, el("dt", {textContent: a}), el("dd", {textContent: b})))),
    el("h4", {textContent: "Published flights of this kind"}),
    el("div", {className: "scroll"}, table(["Case", "Receipt", "Same input as another run", "Scenario"],
      cases.map(x => [x.case, x.receipt, x.repeated_input ? "yes" : "no", long(x.scenario)]), 4, "None was drawn.")),
    el("h4", {textContent: "Proposed for this kind, not run"}),
    el("div", {className: "scroll"}, table(["Case", "Seed", "Scenario"], rows.map(x => [x.case, x.seed, long(x.scenario)]), 3, "Nothing is proposed.")));
}

function move(event) {
  const list = [...buttons.keys()], at = list.indexOf(event.target);
  const across = d.matrix.estimators.length * d.matrix.outcomes.length;
  const step = {ArrowLeft: -1, ArrowRight: 1, ArrowUp: -across, ArrowDown: across}[event.key];
  if (at < 0 || !step) return;
  event.preventDefault();
  list[at + step]?.focus();
}

function drawStatus() {
  const cells = d.matrix.cells.filter(c => c.status === $("status").value), runs = cells.reduce((sum, c) => sum + c.population, 0);
  $("statusnote").textContent = `${many(cells.length, "kind of flight", "kinds of flight")} with ${many(runs, "run", "runs")} of the campaign behind ${cells.length === 1 ? "it" : "them"}.`;
  $("statuslist").replaceChildren(table(["Estimator", "Condition", "Outcome", "Runs in the campaign", "Checked, drawn", "Checked, clean twins", "Expected", "Proposed next"],
    cells.map(c => [...kind(c), num(c.population), num(c.sampled), num(c.paired), num(c.expected), num(c.proposed)]), 3, "No kind of flight has this status."));
}

// The draw, one dimension at a time
function drawStrata() {
  const s = d.strata[$("dimension").value];
  const range = l => l.interval && d.sample ? l.interval.map(k => k / d.sample) : null;
  const top = Math.max(0.001, ...s.levels.flatMap(l => [l.population_share, l.sample_share, ...(range(l) || [])]));
  const step = [0.0005, 0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2].find(x => top / x <= 5);
  const end = Math.ceil(top / step - 1e-9) * step;
  const ticks = Array.from({length: Math.round(end / step) + 1}, (_, i) => i * step);
  const at = v => `left:${100 * v / end}%`;
  const marker = (tag, v) => v == null ? null : el(tag, {style: at(v)});
  const rows = s.levels.map(l => {
    const r = range(l), here = l.population > 0;
    const plot = el("div", {className: "plot", ariaHidden: "true"}, ...ticks.map(t => marker("u", t)),
      here && r ? el("div", {className: "band", style: `${at(r[0])};width:${100 * (r[1] - r[0]) / end}%`}) : null,
      ...(here ? [marker("s", l.expected_share), marker("em", l.population_share), marker("q", l.sample_share)] : []));
    const rule = r ? `, the rule gives ${pct(l.expected_share)} (${pct(r[0])} to ${pct(r[1])})` : "";
    const tip = here ? `Campaign ${pct(l.population_share)}${rule}, sample ${pct(l.sample_share)}` : "Not in the campaign, so nothing is missing";
    return el("li", {}, el("span", {}, l.name, l.unusual ? el("span", {className: "tag", textContent: "unusual"}) : null), plot,
      el("span", {className: "value", textContent: here ? pct(l.sample_share, 1) : "no runs"}), el("span", {className: "tip", textContent: tip}));
  });
  const digits = step < 0.001 ? 2 : step < 0.01 ? 1 : 0;
  const axis = el("li", {className: "head"}, el("span", {textContent: "Share of flights"}),
    el("div", {className: "plot"}, ...ticks.map(t => el("small", {style: at(t), textContent: (100 * t).toFixed(digits) + "%"}))),
    el("span", {className: "value", textContent: "Sample"}));
  $("chart").replaceChildren(axis, ...rows);
  $("levelnote").textContent = s.note;
  $("distance").textContent = s.distance == null ? "" : `To match the campaign's mix, ${pct(s.distance, 1)} of the sample would have to move to another line` +
    (s.design_distance == null ? "." : `. If every line sat exactly on the rule's average, it would still be ${pct(s.design_distance, 1)}.`);
  $("levels").replaceChildren(table(["Level", "Note", "Runs in the campaign", "Campaign share", "Flights the rule gives", "95% interval, flights", "Share the rule gives", "Flights in the sample",
    "Share in the sample", "Times the campaign share", "Shift from the rule, points", "Shift from luck, points", "Corrected share"],
    s.levels.map(l => [l.name, !l.population ? "not in the campaign" : l.unusual ? "unusual" : "", num(l.population), pct(l.population_share), num(l.expected),
      l.interval ? l.interval.map(num).join(" to ") : "\u2013", pct(l.expected_share), num(l.sampled), pct(l.sample_share), num(l.representation),
      points(l.design_shift), points(l.chance_shift), pct(l.weighted_share)]), 2));
}

// The proposal
function drawProposal() {
  const text = $("text").value.trim().toLowerCase(), wanted = ["estimator", "condition", "outcome"].map(k => [k, $(k).value]);
  const rows = d.rows.filter(x => wanted.every(([k, v]) => !v || x[k] === v) && [x.case, x.seed, x.scenario, x.replay_sha256].some(t => t.toLowerCase().includes(text)));
  $("found").textContent = `Showing ${num(rows.length)} of ${num(d.rows.length)}.`;
  $("rows").replaceChildren(table(["Case", "Estimator", "Condition", "Outcome", "Seed", "Scenario", "Why", "Shares a block",
    "Input SHA-256", "Run in the block", "Run of its clean twin", "Runs to choose from"],
    rows.map(x => [x.case, ...kind(x), x.seed, long(x.scenario), x.reason, x.shares_block ? "yes" : "no",
      long(x.replay_sha256), num(x.run), num(x.clean_twin_run), num(x.eligible_in_cell)]), 9, d.rows.length ? "No row fits. Widen the filters or clear the search." : "Nothing is proposed."));
}

drawPanels();
fillCells();
const largest = [...buttons].reduce((a, b) => (b[1].status === "gap" ? b[1].population : 0) > (a[1].status === "gap" ? a[1].population : 0) ? b : a);
pick(largest[0]);
drawStatus();
drawStrata();
drawProposal();
$("views").addEventListener("change", fillCells);
$("panels").addEventListener("keydown", move);
$("panels").addEventListener("click", event => {
  const button = event.target.closest("button");
  if (button) { pick(button); $("detail").scrollIntoView({block: "nearest"}); }
});
$("status").addEventListener("change", drawStatus);
$("dimension").addEventListener("change", drawStrata);
for (const id of ["estimator", "condition", "outcome", "text"]) $(id).addEventListener("input", drawProposal);"""


def num(value, digits=0):
    return "\u2013" if value is None else f"{value:,.{digits}f}"


def pct(value):
    return "\u2013" if value is None else f"{100 * value:.2f}%"


def many(n, one, more):
    return f"{n:,} {one if n == 1 else more}"


def table(head, rows, left=1):
    def line(tag, cells):
        return "<tr>" + "".join(f"<{tag}{' class=left' if i < left else ''}>{esc(str(c))}</{tag}>" for i, c in enumerate(cells)) + "</tr>"
    return f"<div class=scroll><table><thead>{line('th', head)}</thead><tbody>{''.join(line('td', r) for r in rows)}</tbody></table></div>"


def options(names):
    return "".join(f'<option value="{esc(str(k))}">{esc(v)}</option>' for k, v in names.items())


def level_name(dimension, level, outcomes):
    if dimension == "strength":
        family, third = level.split(":")
        return f"{FAULTS[family]}, {third}"
    if level == "by_seed":
        return "Chosen by the seed"
    if dimension in UNITS:
        return f"{level.replace('under_', 'Under ').replace('over_', 'Over ').replace('-', ' to ')} {UNITS[dimension]}"
    return {**LEVELS, "outcome": outcomes}[dimension][level]


def headline(checked, gaps, present):
    if not checked:
        return f"No flight has been checked yet, which leaves {many(present, 'kind', 'kinds')} of flight unchecked"
    who = "The one checked flight" if checked == 1 else f"The {checked:,} checked flights"
    if not gaps:
        return f"{who} {'reaches' if checked == 1 else 'reach'} every kind of flight in the campaign"
    return f"{who} {'leaves' if checked == 1 else 'leave'} {many(gaps, 'kind', 'kinds')} of flight unchecked"


def intro(data, side):
    runs, seen = data["identity"]["population"]["runs"], data["identity"]["evidence"]
    counts, runs_in = data["matrix"]["counts"], data["matrix"]["runs_in"]
    present = sum(counts.values()) - counts["absent"]
    strayed = sum(c["outcome"] in ("sideways", "both") for c in data["cases"])
    factor = data["design"]["oversampling"]
    cards = [(num(counts["gap"]), f"of {many(present, 'kind', 'kinds')} of flight without any check, with {many(runs_in['gap'], 'run', 'runs')} behind them"),
             (num(seen["receipts_agree"]), f"of {many(seen['published'], 'drawn flight', 'drawn flights')} flown again, and in agreement with the record"),
             ("\u2013" if factor is None else f"{factor:.2f}x", f"the chance of being drawn for flights over {side} m sideways, compared with the others"),
             (num(data["proposed"]["count"]), "flights proposed for checking next, none of them run")]
    lost = [(seen["receipts_disagree"], "with a different result"), (seen["receipts_unfinished"], "not finished"), (seen["receipts_missing"], "without a receipt")]
    alert = "; ".join(f"{n:,} {text}" for n, text in lost if n)
    return f"""<header><b>deadreckon</b><span>Coverage gap</span></header>
<h1>{headline(seen['receipts_agree'], counts['gap'], present)}</h1>
<p class=deck>A campaign flew {many(runs, 'simulated navigation-only flight', 'simulated navigation-only flights')}. Of these, {many(seen['published'], 'was', 'were')} drawn to be flown again and compared with the record: {strayed:,} that strayed over {side} m sideways and {seen['published'] - strayed:,} that did not. This page shows which kinds of flight those checks reach and which they miss. These are simulations, not an autopilot or a real aircraft.</p>
<div class=cards>{''.join(f'<div><b>{value}</b><span>{esc(text)}</span></div>' for value, text in cards)}</div>
{f'<div class="note alert"><h3>Not every drawn flight counts as checked</h3><p>Of the {seen["published"]:,} drawn flights: {alert}. They are left out of every count of checked flights.</p></div>' if alert else ''}
<noscript><p class=note>The matrix, the chart and the lists need JavaScript. The same numbers are in coverage.json, coverage-matrix.csv and next-sample.csv.</p></noscript>"""


def matrix(data, status, side):
    counts, runs_in = data["matrix"]["counts"], data["matrix"]["runs_in"]
    legend = "".join(f"<li><b class={k}><i class=mark></i>{word}</b><span>{esc(about)}. {many(counts[k], 'kind', 'kinds')}{f', {runs_in[k]:,} runs' if k in runs_in else ''}.</span></li>"
                     for k, (word, about) in status.items())
    views = {"checked": "Checked runs", "share": "Share compared with the campaign", "population": "Runs in the campaign", "proposed": "Proposed"}
    radios = "".join(f"<label><input type=radio name=view value={k}{' checked' if k == 'checked' else ''}>{v}</label>" for k, v in views.items())
    return f"""<h2>What the checks cover</h2>
<p>A kind of flight is one estimator, one condition and one outcome. Standard EKF is <code>loose_ekf</code> in the files, and No GPS at all is <code>dead_reckoning</code>. Over {side} m means for a full second. When a faulty flight is checked, the same flight without its fault is flown too. That is its clean twin.</p>
<ul class=legend>{legend}</ul>
<fieldset id=views><legend>Cells show</legend>{radios}</fieldset><p class=small id=viewnote></p>
<div id=panels></div>
<p class=small>Choose a cell to see what is in it. With the keyboard, move between cells with the arrow keys and press Enter. The kind selected at first is the gap with the most runs. Expected is how many flights of a kind the drawing rule picks on average.</p>
<div id=detail class=note aria-live=polite></div>
<h3>List the kinds by status</h3>
<div class=find><label><span>Status</span><select id=status>{options({k: f'{word} ({counts[k]})' for k, (word, _) in status.items()})}</select></label></div>
<p class=small id=statusnote></p><div id=statuslist class="scroll tall" tabindex=0 role=region aria-label="Kinds of flight by status"></div>"""


def draw(data, side, height):
    failed, others, factor = data["design"]["failures"], data["design"]["others"], data["design"]["oversampling"]
    levels = [x for s in data["strata"] for x in s["levels"] if x["population"]]
    measures = {"sideways": f"Over {side} m sideways", "height": f"Over {height} m in height", "overconfident": "Overconfident", "false_alarm": "False alarm"}
    rates = [(measures[r["measure"]], ESTIMATORS.get(r["estimator"], "All"), pct(r["population"]), pct(r["raw"]), pct(r["weighted"]), num(r["sampled"])) for r in data["rates"]]
    if factor is None:
        rough, how = "in two separate groups", "How much more often one group was drawn cannot be worked out, because at least one of the two groups has no checked flight."
    else:
        rough = f"{'about twice' if 1.75 <= factor < 2.25 else f'{factor:.1f} times'} as often as the other flights"
        how = f"A flight that strayed was {factor:.3f} times as likely to be drawn as one that did not. To undo this, each strayed flight counts for {num(failed['weight'], 1)} runs of the campaign and each other flight for {num(others['weight'], 1)}. That gives the corrected share."
    return f"""<h2>How lopsided is the draw</h2>
<p>Failures were drawn {rough}, on purpose. The rule was to draw a fixed number from each of the two groups, by chance within the group. The sample holds {failed['sampled']:,} of the {failed['population']:,} runs that strayed over {side} m sideways, and {others['sampled']:,} of the {others['population']:,} that did not. {how}</p>
{table(['Share of flights', 'Estimator', 'Campaign', 'Plain share in the sample', 'Corrected', 'Checked flights'], rates, 2)}
<p class=small>Overconfident means over {side} m sideways while the estimator's own 95% radius stayed inside that limit. False alarm means it reported spoofing when there was none. For all estimators together, the corrected share over {side} m sideways equals the campaign's by construction, so that line is not evidence of anything.</p>
<h3>Where the sample differs from the campaign</h3>
<p>The blue bar shows where the share would fall in at least 95 of 100 draws made by the same rule. A sample outside its bar is marked unusual. About 1 line in 20 can be unusual by luck alone. Here it is {sum(bool(x['unusual']) for x in levels)} of {len(levels)}, over all the choices below.</p>
<div class=find><label><span>Compare by</span><select id=dimension>{options({i: DIMENSIONS[s['dimension']][0] for i, s in enumerate(data['strata'])})}</select></label></div>
<p class=small id=levelnote></p>
<div class=key><span><i><em></em></i>Share in the campaign</span><span><i><b class=band></b><s></s></i>Share the rule gives on average, with its 95% interval</span><span><i><q></q></i>Share in the sample</span></div>
<ul class=chart id=chart></ul><p class=small id=distance></p>
<details class=more><summary>The same numbers as a table</summary><div id=levels class="scroll tall" tabindex=0 role=region aria-label="Shares by level"></div></details>"""


def identity(data):
    runs, seen = data["identity"]["population"], data["identity"]["evidence"]
    size, agree = seen["effective_size"], seen["receipts_agree"]
    part = "Yes" if agree == seen["published"] else "If its check agrees"
    rows = [("Published clean flights", num(seen["published_controls"]), part, "Drawn from the campaign. No fault."),
            ("Published faulty flights", num(seen["published_faulty"]), part, "Drawn from the campaign. One to three faults."),
            ("Paired checks of a clean twin", num(seen["paired_checks"]), "No", "Flown only because its faulty flight was checked. The draw did not pick it."),
            ("Repeats of the campaign's own replay", num(seen["already_replayed_by_campaign"]), "No", "The campaign had replayed these runs itself. Checking them again adds no new flights."),
            ("Published flights with a repeated input", num(seen["published_with_repeated_inputs"]), "Counted above", "Another run has exactly the same measurements.")]
    twins = "No clean twin is a published flight too, and none was flown twice." if not (seen["paired_also_published"] or seen["paired_shared"]) else f"{many(seen['paired_also_published'], 'clean twin is a published flight', 'clean twins are published flights')} too, and {many(seen['paired_shared'], 'paired check repeats', 'paired checks repeat')} a twin that was already flown."
    effective = "The effective size cannot be worked out without checked flights of both groups." if size is None else \
        f"Effective size: because strayed flights were drawn more often, these {agree:,} say roughly as much about the whole campaign as {size:,.0f} drawn evenly would."
    return f"""<h2>What counts as what</h2>
<p><b>The sample is {many(agree, 'flight', 'flights')}:</b> the published ones whose check agrees with the record. The lines below overlap or count different things. Do not add them up into one sample size.</p>
{table(['What', 'How many', 'Part of the sample', 'What it is'], rows, 4)}
<p>{twins} In all, {many(seen['distinct_runs_checked'], 'different run was', 'different runs were')} flown again, with {seen['distinct_inputs_checked']:,} different inputs, from {many(seen['distinct_seeds'], 'seed', 'seeds')} in {many(seen['distinct_blocks'], 'block', 'blocks')}. {many(seen['blocks_with_several'], 'block holds', 'blocks hold')} more than one of them.</p>
<p>{effective}</p>
<p class=small>The campaign has {runs['runs']:,} runs in {runs['blocks']:,} blocks: {runs['controls']:,} clean and {runs['faulty']:,} faulty, from {runs['seeds']:,} seeds and {runs['fault_settings']:,} fault settings. {many(runs['repeated_inputs'], 'run repeats', 'runs repeat')} the input of another run, which leaves {runs['distinct_inputs']:,} different inputs.</p>"""


def proposal(proposed, outcomes):
    shared, short = sum(bool(r["shares_block"]) for r in proposed["rows"]), proposed["shortfalls"]
    lacking = [(ESTIMATORS[s["estimator"]], CONDITIONS[s["condition"]], outcomes[s["outcome"]], *(num(s[k]) for k in ("population", "checked", "wanted", "proposed", "short"))) for s in short]
    head = ["Estimator", "Condition", "Outcome", "Runs in the campaign", "Checked", "Wanted", "Proposed", "Still short"]
    selects = "".join(f"<label><span>{title}</span><select id={i}><option value=\"\">All</option>{options(names)}</select></label>"
                      for i, title, names in (("estimator", "Estimator", ESTIMATORS), ("condition", "Condition", CONDITIONS), ("outcome", "Outcome", outcomes)))
    return f"""<h2>What to check next</h2>
<p>This list has {many(proposed['count'], 'flight', 'flights')}, chosen so that each kind of flight gets up to {many(proposed['target'], 'check', 'checks')}. <b>Nothing in it has been run.</b> It cannot be used to estimate a rate, because the outcomes were already known when the flights were chosen.</p>
<p>No flight in it is published, is the clean twin of a published one, or shares a seed or an input with one. {f"{many(shared, 'row shares', 'rows share')} a block with a published flight or another choice, because no other block was left." if shared else ''}</p>
<div class=find>{selects}<label><span>Find a case, seed, scenario or hash</span><input type=search id=text autocomplete=off></label></div>
<p class=small id=found aria-live=polite></p><div id=rows class="scroll tall" tabindex=0 role=region aria-label="Proposed flights"></div>
<h3>Kinds the proposal cannot fill</h3>
{f"<p>{many(len(short), 'kind of flight stays', 'kinds of flight stay')} short, because the campaign has no more runs that are free to use. The clean twins that the proposed faulty flights would fly as well are not counted, so less may be missing afterwards.</p>{table(head, lacking, 3)}" if short else '<p>None. Every kind of flight in the campaign would reach its number.</p>'}
<p class=small>Name of this list: {esc(proposed['label'])}. The same campaign, number of checks and name give the same list.</p>"""


def limits():
    return """<h2>What this does not show</h2><ul>
<li>How often faults happen. The campaign's mix is what somebody chose to test.</li>
<li>Whether the simulator is right. Agreement shows that the numbers repeat.</li>
<li>As many separate situations as there are runs. The runs in a block share their weather and fault settings.</li>
<li>Every way to be missing something. These kinds are one way to cut the campaign, and a covered kind can still hold untested settings.</li></ul>"""


def render(data):
    side, height = (f"{data['limits_m'][k]:g}" for k in ("horizontal", "vertical"))
    outcomes = {"neither": "Stayed inside", "sideways": f"Over {side} m sideways only", "height": f"Over {height} m in height only", "both": "Both"}
    status = {k: (word, about.format(target=data["target"])) for k, (word, about) in STATUS.items()}
    design, proposed, sample, runs = data["design"], data["proposed"], data["identity"]["evidence"]["receipts_agree"], data["identity"]["population"]["runs"]
    usual = [None if not g["weight"] or not sample else runs / sample / g["weight"] for g in (design["failures"], design["others"])]
    pull = "" if None in usual else f" The rule alone puts flights over {side} m sideways near {usual[0]:.2f}x and the others near {usual[1]:.2f}x."
    views = {"checked": "Drawn flights that were checked. A second number, after the plus sign, counts clean twins that were checked but not drawn.",
             "share": f"A kind's share of the sample divided by its share of the campaign. 1.00x means the same share.{pull}",
             "population": "How many runs of the campaign are of this kind.", "proposed": "How many flights of this kind are proposed for checking next. None has been run."}
    strata = [{**s, "note": DIMENSIONS[s["dimension"]][1].format(h=side),
               "levels": [{**x, "name": level_name(s["dimension"], x["level"], outcomes)} for x in s["levels"]]} for s in data["strata"]]
    embedded = {"runs": runs, "sample": sample, "status": status, "views": views, "strata": strata, "matrix": data["matrix"], "cases": data["cases"],
                "rows": proposed["rows"], "names": {"estimator": ESTIMATORS, "condition": CONDITIONS, "outcome": outcomes}}
    island = json.dumps(embedded, sort_keys=True, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
    inputs = table(["File", "SHA-256"], [("receipts, all together" if k == "receipts" else k, v) for k, v in sorted(data["inputs"].items())], 2)
    body = "\n".join((intro(data, side), matrix(data, status, side), draw(data, side, height), identity(data), proposal(proposed, outcomes), limits(),
                      f"<h2>Inputs</h2><p>Campaign {esc(data['campaign'])}. The numbers on this page come from exactly these files.</p>{inputs}"))
    return f"""<!DOCTYPE html><html lang=en><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1"><meta http-equiv=Content-Security-Policy content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>Coverage gap: {esc(data['campaign'])}</title><style>{CSS}</style></head><body><main>{body}</main><script type=application/json id=data>{island}</script><script>{JS}</script></body></html>
"""
