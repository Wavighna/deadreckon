"""Offline evidence for the fixed, paired hover experiment."""
from __future__ import annotations

import json

from ..reporting import PLAYER, document, esc, table, viewer


def _cell(v):
    return "—" if v is None else f"{v:.2f}"


def _name(f):
    return f"{f['build']['autopilot']} {f['build']['version']} · {f['case'].replace('_', ' ')} · trial {f['trial']}"


def render(data):
    rows = data["flights"]
    impaired = [f for f in rows if f["case"] == "gps_loss"]
    controls = [f for f in rows if f["case"] == "control"]
    samples = impaired + controls
    cards = [
        ("Complete pairs", len(controls)),
        ("Fault runs with gaps", f"{sum(f['unavailable_s'] > 0 for f in impaired)} / {len(impaired)}"),
        ("Fault failsafes", f"{sum(f['failsafe_s'] is not None for f in impaired)} / {len(impaired)}"),
        ("Control failsafes", f"{sum(f['failsafe_s'] is not None for f in controls)} / {len(controls)}"),
    ]
    body = "<div class='cards'>" + "".join(
        f"<div class='card'><div class='label'>{esc(k)}</div><b>{esc(v)}</b></div>" for k, v in cards) + "</div>"
    body += viewer([_name(f) for f in samples], caption=(
        "Time zero is the first logged loss of a 3D fix or the equivalent control marker. "
        "Amber marks GPS loss. Grey marks unusable or missing positions. Playback runs at 2×."))
    body += "<h2>Every completed flight</h2>"
    body += table(
        ["Stack · case · trial", "Loss (s)", "Gaps (s)", "Failsafe at (s)", "Breach at (s)",
         "Max XY (m)", "Max Z (m)", "Min height (m)"],
        [[_name(f), *(_cell(f[k]) for k in ("observed_loss_s", "unavailable_s", "failsafe_s", "breach_s",
           "max_horizontal_m", "max_vertical_m", "lowest_height_m"))] for f in rows])
    body += """<p class="small">Times are relative to the test window. A dash means no observation.
A breach requires more than 50 m horizontal or 20 m vertical error for at least a continuous second.
Maxima only include available estimates from 0 to 26 seconds. Missing position is a separate outcome.
The sample count for gaps is divided by 5 Hz.</p>"""
    if "comparison" in data:
        body += "<h2>Replay check</h2>" + table(["Flight", "Outside tolerance"],
                [[" · ".join(map(str, r["flight"])), ", ".join(r["different"]) or "None"]
                 for r in data["comparison"]])
    body += f"""<h2>What these trials measure</h2>
<p>Both simulated multicopters take off and hover at a target of 30 m. Each pair includes a
clean run and a scheduled 12-second loss of GPS fixes. We check loss and recovery in the log
and align position and simulated truth on a 5 Hz clock. We reject incomplete controls before scoring.</p>
<p>ArduCopter uses a mission and its EKF failsafe message. PX4 uses SIH takeoff and the general
vehicle failsafe flag. They have different airframes, logging, uncertainty estimates, operating
modes and recovery policies. The event times are descriptive, and a failsafe can be protective.
These small repeated trials do not estimate fleet risk or rank the autopilots.</p>
<h2>Repeat on a fresh simulator</h2>
<p>Use the matching package and pinned simulator builds described in the installation guide.
Save the accompanying JSON as <code>hover.json</code>. The local replay writes a comparison
and returns exit code 2 if a measurement differs beyond the stated tolerance.</p>
<pre>deadreckon sitl --repeat hover.json {'--px4-build /path/to/build/px4_sitl_default ' if data['stack'] != 'copter' else ''}--out fresh</pre>
<p class="small">Recorded {esc(data['start_utc'])} · {esc(data['platform'])} · {esc(data['speedup'])}×
requested · {esc(data['wall_s'])} wall seconds · deadreckon {esc(data['package'])}</p>
<details><summary>Configuration, tolerances and source fingerprints</summary>
<pre>{esc(json.dumps({**{k: v for k, v in data.items() if k != 'flights'},
    "flights": [{k: f[k] for k in ("trial", "log", "log_sha256", "build")} for f in rows]}, indent=2))}</pre></details>"""
    return document("What changes when GPS drops out?", "Software in the loop",
                    f"{len(rows)} simulated hover flights. Matched controls show which changes coincide with GPS loss.",
                    body, data, JS + PLAYER)


JS = """
const flights=[...data.flights.filter(f=>f.case==='gps_loss'),...data.flights.filter(f=>f.case==='control')];
function replay(i){
 const f=flights[i], s=f.series;
 return {t:s.t,p:s.truth_ned_m,q:s.estimate_ned_m,scale:s.uncertainty_m,label:s.uncertainty_label,
         on:0,off:f.observed_loss_s,events:[{at:f.failsafe_s,label:'Failsafe'},{at:f.breach_s,label:'Breach'}],
         about:f.build.autopilot+' · '+f.log+' · '+f.unavailable_s+' s without a usable position'};
}
"""
