"""One self-contained HTML file: the answer, the replay, the evidence and how to repeat it."""
from __future__ import annotations

import html
import json

import numpy as np

from ..viz.viewer import STATIC
from .analysis import HZ, is_doubt
from .sitl import DATA, FAULTS

NAMES = {("ardupilot", "plane"): "ArduPlane", ("ardupilot", "copter"): "ArduCopter",
         ("px4", "plane"): "PX4 plane", ("px4", "copter"): "PX4 copter"}
# Numberless, because the magnitude is read from the scenario itself (so edge-case reports are right too).
WHAT = {"slow_drift": "GPS position walked slowly sideways, with matching false velocity",
        "jump": "GPS position jumped sideways in one step",
        "altitude_drift": "GPS altitude walked slowly upwards",
        "carry_off": "GPS position was pulled sideways, then held there",
        "replay": "GPS repeated a genuine recording of the same flight",
        "gps_loss": "GPS lost its fix completely", "baro_offset": "The barometer read a false height",
        "compass_offset": "The compass was pulled by a false magnetic field", "gyro_bias": "Every gyro gained a false rotation",
        "accel_bias": "Every accelerometer gained a false acceleration"}


def name(test):
    return NAMES[test.get("autopilot", "ardupilot"), test["vehicle"]]


def version(test):
    return test.get("version") or test["ardupilot"]  # reports from before PX4 was supported


def how_much(scn: dict) -> str:
    """The spoof's size, in words, from the scenario itself."""
    if scn.get("jump"):
        return f", by {scn['jump']:.0f} m"
    if scn.get("speed"):
        return f", up to {scn['speed']:g} m/s" + (f" and {scn['cap']:g} m" if scn.get("cap") else "")
    if scn.get("delay"):
        return f" from {scn['delay']:g} s earlier"
    return "".join(f", by {size:g} {FAULTS[fault][0]}" for fault, size in scn.get("faults", ()))


def clock(t):
    t = int(t)  # rounds down, as the replay's clock does
    return f"{t // 60}:{t % 60:02d}"


def metres(x):
    return f"{x:.1f} m" if x < 10 else f"{x:,.0f} m"


def seconds(x):
    return f"{x:.1f} s" if x < 10 else f"{x:.0f} s"


def verdict(name, r):
    """(headline, explanation) in plain words."""
    vertical = r["worst_vertical_error_m"] / r["limit_vertical_m"] > r["worst_error_m"] / r["limit_m"]
    worst = r["worst_vertical_error_m"] if vertical else r["worst_error_m"]
    if r["unsafe_at"] is None:
        text = (f"{name} stayed within {r['limit_m']:g} m horizontally and {r['limit_vertical_m']:g} m "
                f"vertically of where it believed it was. The largest error while GPS was false was "
                f"{metres(r['worst_error_m'])} horizontally and {metres(r['worst_vertical_error_m'])} vertically.")
        if r.get("position_lost_at") is not None:
            return ("The autopilot gave up its position", text + f" But {seconds(r['position_lost_at'] - r['spoof_start'])} after the fault began it "
                    "said it no longer had a position, and error isn't counted after that. What it did next is in the replay.")
        return "Navigation stayed safe in this test", text
    head = f"Navigation became unsafe {seconds(r['unsafe_after_spoof_start'])} after spoofing began"
    text = f"At worst, {name} was {metres(worst)} {'in height ' if vertical else ''}from where it believed it was"
    text += "." if vertical else f", while claiming to be accurate to ±{metres(r['claimed_95_at_worst_m'])}."
    if not r["noticed_during_spoof"]:
        text += " It gave no sign of doubt while GPS was false."
        if r["noticed_at"] is not None:
            text += " It objected only once the genuine signal returned."
    elif r["noticed_at"] <= r["unsafe_at"]:
        text += (f" It showed doubt {seconds(max(0, r['noticed_at'] - r['spoof_start']))} after spoofing began, "
                 "but still used the false position anyway.")
    else:
        text += f" It first showed doubt {seconds(r['noticed_at'] - r['unsafe_at'])} after becoming unsafe."
    return head, text


def title(test):
    return f"{name(test)} {version(test)}"


def replay(f, control, r, caption):
    """The scene the viewer draws."""
    cov = np.stack([f.var[:, 0], np.zeros(len(f.t)), f.var[:, 1]], -1)
    # The log has no attitude for the belief; the aircraft icon borrows the true one.
    q = f.q_truth.round(4).tolist()
    end = float(f.t[-1]) + 1 / HZ
    return {"threat": "spoof", "caption": caption, "dt": 1 / HZ, "unsafe": r["unsafe_at"], "safeAgain": r["safe_again_at"],
            "phases": [{"name": "clean", "start": 0, "end": r["spoof_start"]},
                       {"name": "drift", "start": r["spoof_start"], "end": r["spoof_end"]},
                       {"name": "release", "start": r["spoof_end"], "end": end}],
            "truth": {"p": f.truth.round(2).tolist(), "q": q}, "route": control.truth[::5].round(1).tolist(),
            "estimators": [{"name": "autopilot", "label": "Autopilot", "p": f.belief.round(2).tolist(), "q": q,
                            "cov": cov.round(4).tolist(), "miss": f.miss.round(2).tolist(), "flags": []}]}


def events(f, r):
    """(time, text, kind) rows for the timeline."""
    rows = [(r["spoof_start"], "Spoofing starts", "mark"), (r["spoof_end"], "Spoofing stops, genuine GPS returns", "mark"),
            (r["worst_at"], f"Largest error while spoofed: {metres(r['worst_error_m'])} horizontally, "
                            f"{metres(r['worst_vertical_error_m'])} vertically", "mark")]
    if r["unsafe_at"] is not None:
        rows.append((r["unsafe_at"], f"Unsafe: error passes {r['limit_m']:g} m horizontally or "
                                     f"{r['limit_vertical_m']:g} m vertically", "bad"))
    if r["safe_again_at"] is not None:
        rows.append((r["safe_again_at"], "Error back within limits", "mark"))
    rows += [(t, m, "doubt" if is_doubt(m) else "said") for t, m in f.messages if not m.startswith("deadreckon")]
    return sorted(rows, key=lambda x: x[0])


def write(path, f, control, r, test):
    """`test` is everything needed to repeat the run; it is embedded in the page."""
    label = title(test)
    head, text = verdict(label, r)
    scenario = test["scenario_name"]
    data = {"replay": replay(f, control, r, f"{label}  {scenario}"),
            "chart": {"t": f.t.round(1).tolist(), "miss": np.maximum(f.miss, f.miss_up if scenario.startswith("altitude") else 0).round(2).tolist(),
                      "claim": f.claim.round(2).tolist(), "limit": r["limit_vertical_m"] if scenario.startswith("altitude") else r["limit_m"],
                      "vertical": scenario.startswith("altitude")}}
    esc = html.escape
    rows = "".join(f'<tr class="{k}"><td>{clock(t)}</td><td>{esc(m)}</td>'
                   f'<td>{"autopilot" if k in ("said", "doubt") else ""}</td></tr>' for t, m, k in events(f, r))
    recovered = "not within this test" if r["unsafe_at"] is not None and r["safe_again_at"] is None else (
        "-" if r["unsafe_at"] is None else f"{seconds(r['safe_again_at'] - r['spoof_end'])} after genuine GPS returned")
    facts = [
        ("Autopilot first showed doubt", "never" if r["noticed_at"] is None else
         f"{clock(r['noticed_at'])}, " + ("while spoofed" if r["noticed_during_spoof"] else "after spoofing had stopped")),
        ("Furthest from the unspoofed route", metres(r["furthest_off_route_m"])),
        ("Highest GPS consistency ratio while spoofed", f"{r['highest_test_ratio_during_spoof']:.2f} (autopilot rejects above 1)"),
        ("Back within limits", recovered),
        ("Same flight without spoofing, largest error", f"{metres(r['control_worst_error_m'])} horizontally, "
                                                        f"{metres(r['control_worst_vertical_error_m'])} vertically"),
    ]
    custom = ""
    if r.get("came_down_at"):
        facts.append(("Aircraft came down", f"{clock(r['came_down_at'])}, before the test was over"))
    if test["custom_params"] or test["custom_mission"]:
        what = " and ".join(w for w, on in (("parameters", test["custom_params"]), ("mission, with its coordinates", test["custom_mission"])) if on)
        custom = f'<p class="note"><strong>Before you share this file:</strong> it contains your {what}, so that others can repeat the test.</p>'
    page = (DATA / "report.html").read_text(encoding="utf-8")
    put = {"TITLE": esc(f"{head} ({label}, {scenario})"), "HEAD": esc(head), "TEXT": esc(text),
           "SETUP": esc(f"{label}, simulated. {WHAT.get(scenario, scenario)}{how_much(test['scenario'])}, "
                        f"for {seconds(r['spoof_end'] - r['spoof_start'])}."),
           "FACTS": "".join(f"<div><dt>{esc(a)}</dt><dd>{esc(b)}</dd></div>" for a, b in facts),
           "EVENTS": rows, "CUSTOM": custom, "FINGERPRINT": esc(test["fingerprint"]), "BINARY": esc(test["binary_sha256"]),
           "VERSION": esc(test["deadreckon"]), "COMMAND": test.get("autopilot", "ardupilot"),
           "PROJECT": "PX4" if test.get("autopilot") == "px4" else "ArduPilot", "CHARTNAME": "Height error" if data["chart"]["vertical"] else "Horizontal error"}
    for k, v in put.items():
        page = page.replace("{{" + k + "}}", v)
    # Script text last, so nothing in it can be mistaken for a placeholder.
    safe = lambda s: s.replace("</", "<\\/")
    page = page.replace("/*DATA*/", safe(json.dumps(data))).replace("/*TEST*/", safe(json.dumps({"test": test, "result": r})))
    page = page.replace("/*VIEWER*/", (STATIC / "viewer.js").read_text(encoding="utf-8")).replace("/*THREE*/", (STATIC / "three.module.min.js").read_text(encoding="utf-8"))
    path.write_text(page, encoding="utf-8")


def embedded_test(text: str) -> dict:
    """Reads the test and result back out of a report."""
    if text.lstrip().startswith("{"):
        return json.loads(text)
    mark = '<script type="application/json" id="test">'
    if mark not in text:
        raise ValueError("this is not a deadreckon report")
    return json.loads(text.split(mark, 1)[1].split("</script>", 1)[0])
