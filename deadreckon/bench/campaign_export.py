"""Exports one campaign record as evidence that someone else can check.

    deadreckon campaign replay --out big --block 12 --slot 3 --index 7 --save evidence

The record and its clean control are simulated again and navigated by the scalar reference filter in its own
sealed process, one after the other. Nothing is written unless both agree with what the campaign recorded.
What the filter was given, what it answered and the truth it never saw are kept in separate folders.
Every record is a synthetic navigation-only flight. See docs/campaign-export.md.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import shutil
from pathlib import Path

import numpy as np

from .. import __version__, threats
from ..env import simulate
from ..env.env import GNSS_EVERY
from ..reporting import PLAYER, document, esc, table, viewer
from ..rng import SIM_VERSION
from ..sensors.align import LSB as LSB_ALIGN
from ..sensors.gnss import LSB_RANGE, LSB_RATE, LSB_SAT_POS, LSB_SAT_VEL
from ..sensors.imu import LSB_THETA, LSB_V
from ..truth import DT
from ..types import Flags
from . import campaign, campaign_report, gate, verdict
from .seal import SAMPLE_EVERY, drive

FORMAT = 1
RELATIVE = 1e-3  # of the recorded value, where that is looser than campaign_report.TOLERANCE_M
VERTICAL_M = 20
NOT_RECHECKED = ("mean_nis", "nis_epochs")  # the public estimator protocol exposes no innovations
MAY_DIFFER = ("deadreckon", "numpy", "python")  # recorded in the receipt; the code hash and the replay decide


# --- choosing the record

def select(out, block, slot, index):
    """(manifest, row) for a record that this source tree is able to repeat."""
    out = Path(out)
    for name, x, top in (("slot", slot, campaign.FAULTS), ("index", index, campaign.SEEDS - 1)):
        if type(x) is not int or not 0 <= x <= top:
            raise ValueError(f"--{name} must be from 0 to {top}")
    m = json.loads((out / "campaign.json").read_text(encoding="utf-8"))
    if not isinstance(m, dict) or not isinstance(m.get("name"), str):
        raise ValueError(f"{out / 'campaign.json'} is not a campaign manifest")
    limit = m.get("limit_m")
    if type(limit) not in (int, float) or not math.isfinite(limit) or limit <= 0:
        raise ValueError("the campaign's horizontal limit is not a positive number")
    head = campaign._manifest(m["name"], limit)
    stale = [k for k in head if k not in MAY_DIFFER and m.get(k) != head[k]]
    if stale:
        raise ValueError(f"the campaign was flown with a different {', '.join(stale)}; install its source revision first")
    row = next((r for r in campaign.finished(out) if r["block"] == block), None)
    if row is None:
        raise ValueError(f"block {block} is not among the campaign's finished blocks")
    return m, row


# --- flying it again

def observe(name, row, r, limit):
    """Run `r` of a block, simulated alone and navigated by the sealed scalar filter."""
    slot, i = divmod(r, campaign.SEEDS)
    case, seed = row["scenarios"][slot], f"{name}/{row['block']}/{i}"
    th = threats.get(case)
    (log,), truth = simulate(case, (seed,))
    trail, edges = drive(row["filter"], log), th.phases((seed,))
    actual = verdict.truth_at(truth.p)
    if len(trail.t) != len(actual):
        raise ValueError(f"the filter gave {len(trail.t)} samples, expected {len(actual)}")
    v = verdict.judge(trail.p[:, None], trail.P[:, None], trail.flags[:, None], actual, edges, limit, [campaign.lies(th)])
    v = {k: x[0] for k, x in v.items()}
    err = trail.p - actual[:, 0]
    miss, high = np.hypot(err[:, 0], err[:, 1]), np.abs(err[:, 2])
    radius = np.sqrt(5.991464547 * np.linalg.eigvalsh(trail.P[:, :2, :2])[:, 1])
    first = lambda bad: (lambda k: (k + 1) / verdict.HZ if k >= 0 else np.nan)(verdict.lasting(bad[:, None])[0])
    start, release, end = (int(k) for k in np.rint(edges[0, 1:4] * verdict.HZ).astype(int) - 1)
    v.update(max_vertical_m=high.max(), vertical_at_s=first(high > VERTICAL_M), at_start_m=miss[start],
             at_release_m=miss[release], radius_start_m=radius[start], radius_release_m=radius[release], radius_end_m=radius[end])
    return {"slot": slot, "case": case, "seed": seed, "log": log, "truth": truth, "trail": trail, "edges": edges[0],
            "sha": log.sha256(), "verdict": v, "miss": miss, "high": high, "radius": radius,
            "misled_at": first((miss > limit) & (radius < limit))}


def _number(x):
    return None if np.isnan(x) else float(x)


def compare(row, r, seen):
    """(recorded, replayed, names that disagree) for one run."""
    v, wrong = seen["verdict"], []
    was = {"replay_sha256": row["replay_sha256"][r], **{k: row[k][r] for k in (*campaign.FLAGS, "detection", *campaign.NUMBERS)}}
    now = {"replay_sha256": seen["sha"], **{k: str(int(v[k])) for k in (*campaign.FLAGS, "detection")},
           **{k: _number(v[k]) for k in campaign.NUMBERS if k in v}}
    for k, x in now.items():
        old = was[k]
        if k in NOT_RECHECKED:
            continue
        if x is None or old is None or isinstance(x, str) or k == "latency_s":
            same = old == x
        elif type(old) not in (int, float) or not math.isfinite(old):
            same = False
        else:  # a time may move by one sample
            if k.endswith("_s"):
                allowed = 1 / verdict.HZ + 1e-9
            else:
                floor = 1e-6 if k == "nees" else campaign_report.TOLERANCE_M
                allowed = max(floor, RELATIVE * abs(old))
            same = abs(old - x) <= allowed
        if not same:
            wrong.append(k)
    if not wrong:
        for d in (was, now):
            d.update({k: d[k] == "1" for k in campaign.FLAGS}, detection=verdict.OUTCOMES[int(d["detection"])])
    return was, now, wrong


def events(seen):
    """Everything that happened, in time order. Flags are read at 5 Hz."""
    v, out = seen["verdict"], []
    if seen["slot"]:
        out += [(seen["edges"][1], "fault window starts"), (seen["edges"][2], "fault window ends")]
    out += [(at, name) for at, name in ((v["unsafe_at_s"], "unsafe"), (seen["misled_at"], "misled"),
                                        (v["vertical_at_s"], "vertical limit exceeded")) if not np.isnan(at)]
    before = 0
    for k, now in enumerate(seen["trail"].flags.astype(int)):
        for flag, on, off in ((Flags.COASTING, "filter coasting", "filter using GNSS"),
                              (Flags.SPOOF_DETECTED, "filter reports spoofing", "filter clears spoofing report")):
            if (now ^ before) & int(flag):
                out.append(((k + 1) / verdict.HZ, on if now & int(flag) else off))
        before = now
    return [{"t_s": float(t), "event": e} for t, e in sorted(out, key=lambda x: x[0])]


# --- the files

def _json(x):
    return (json.dumps(x, indent=1, allow_nan=False) + "\n").encode()


def _csv(columns):
    cells = [[repr(x) for x in np.asarray(c).tolist()] for c in columns.values()]
    return ("\n".join([",".join(columns), *map(",".join, zip(*cells))]) + "\n").encode()


def measurements(log):
    """(bytes, layout). The bytes are exactly what the replay hash is taken over, so any SHA-256 tool can check them."""
    head = json.dumps({"sim": SIM_VERSION, "dt": DT, "gnss_every": GNSS_EVERY,
                       "home": [int(round(x * 1e6)) for x in (log.home.lat, log.home.lon, log.home.alt)]}, sort_keys=True).encode()
    body = b"".join(np.ascontiguousarray(a).astype("<i8").tobytes() for a in (log.align, log.imu, *(x for e in log.gnss for x in e)))
    if hashlib.sha256(head + body).hexdigest() != log.sha256():
        raise ValueError("the measurement log's hash no longer matches this export format")
    return head + body, {
        "contains": "everything the filter was given, and no truth", "integers": "little-endian signed 64-bit, C order, after the header",
        "header_bytes": len(head), "header": "JSON; home is latitude and longitude in 1e-6 degrees, then altitude in 1e-6 m",
        "order": ["align", "imu", "gnss, epoch by epoch: prn, pr, prr, sat_pos, sat_vel"],
        "align": {"shape": list(log.align.shape), "columns": ["pn", "pe", "pd", "vn", "ve", "vd", "qw", "qx", "qy", "qz"], "scale": LSB_ALIGN},
        "imu": {"shape": list(log.imu.shape), "columns": ["dtheta_x", "dtheta_y", "dtheta_z", "dv_x", "dv_y", "dv_z"],
                "scale": [LSB_THETA] * 3 + [LSB_V] * 3, "units": ["rad"] * 3 + ["m/s"] * 3},
        "gnss": {"satellites_per_epoch": [len(e[0]) for e in log.gnss], "values_per_satellite": {"prn": 1, "pr": 1, "prr": 1, "sat_pos": 3, "sat_vel": 3},
                 "scale": {"prn": 1, "pr": LSB_RANGE, "prr": LSB_RATE, "sat_pos": LSB_SAT_POS, "sat_vel": LSB_SAT_VEL},
                 "units": {"pr": "m", "prr": "m/s", "sat_pos": "m, ECEF", "sat_vel": "m/s, ECEF"}}}


def _series(label, seen):
    trail, t = seen["trail"], (np.arange(len(seen["trail"].t)) + 1) / verdict.HZ
    flags = trail.flags.astype(int)
    state = {"radius95_m": seen["radius"], "coasting": flags & 1, "spoof_detected": flags >> 1 & 1}
    raw, layout = measurements(seen["log"])
    inside = (t > seen["edges"][1]) & (t <= seen["edges"][2]) & (seen["slot"] > 0)
    return {f"inputs/{label}.bin": raw, f"inputs/{label}.json": _json(layout),
            f"estimates/{label}.csv": _csv({
                "t_s": t, **{f"p{a}_m": trail.p[:, i] for i, a in enumerate("ned")}, **{f"q{a}": trail.q[:, i] for i, a in enumerate("wxyz")},
                **{f"P_{a}{b}_m2": trail.P[:, i, j] for i, a in enumerate("ned") for j, b in enumerate("ned") if i <= j}, "flags": flags, **state}),
            f"truth/{label}-errors.csv": _csv({"t_s": t, "horizontal_error_m": seen["miss"], "vertical_error_m": seen["high"], **state,
                                               "in_fault_window": inside.astype(int)})}


def _truth(seen):
    s, t = slice(SAMPLE_EVERY, None, SAMPLE_EVERY), seen["truth"]
    p, v, q = (x[s, 0] for x in (t.p, t.v, t.q))
    return _csv({"t_s": (np.arange(len(p)) + 1) / verdict.HZ, **{f"p{a}_m": p[:, i] for i, a in enumerate("ned")},
                 **{f"v{a}_m_s": v[:, i] for i, a in enumerate("ned")}, **{f"q{a}": q[:, i] for i, a in enumerate("wxyz")}})


def axis_summary(chosen):
    horizontal = chosen["unsafe"]
    vertical = chosen["vertical_at_s"] is not None
    if horizontal and vertical:
        return "both limits exceeded"
    if horizontal:
        return "horizontal limit exceeded"
    if vertical:
        return "vertical limit exceeded"
    return "no sustained breach"


def _page(receipt, flown):
    rec, flights, shown = receipt["record"], receipt["flights"], []
    for label, seen in flown.items():
        about = f"{rec['filter']}, {seen['case']}, seed {seen['seed']}, replay {seen['sha'][:16]}"
        s = gate.replay(seen["trail"], seen["truth"].t, seen["truth"].p[:, 0], seen["edges"])
        if not seen["slot"]:
            s.update(on=0.0, off=0.0)  # nothing goes wrong in a control
        first = {}
        for e in flights[label]["events"]:
            if not e["event"].startswith("fault window"):
                first.setdefault(e["event"], e["t_s"])
        shown.append({**s, "unsafe_at": flights[label]["replayed"]["unsafe_at_s"], "about": about,
                      "events": [{"at": t, "label": "First " + e if e.startswith("filter") else e.capitalize()} for e, t in first.items()]})
    chosen = flights[rec["exported_as"]]["replayed"]
    worst = max(chosen[k] for k in ("worst_before_m", "worst_during_m", "worst_after_m"))
    state = axis_summary(chosen)
    body = "<div class='cards'>" + "".join(f"<div class='card'><div class='label'>{esc(a)}</div><b class='{c}'>{esc(b)}</b></div>" for a, b, c in (
        ("Verdict", state, "good" if state == "no sustained breach" else "bad"), ("Worst horizontal error", f"{worst:.1f} m", ""),
        ("Worst vertical error", f"{chosen['max_vertical_m']:.1f} m", ""),
        ("Horizontal overconfidence", "yes" if chosen["misled"] else "no", ""),
        ("Spoof detection", {"none": "not scored"}.get(chosen["detection"], chosen["detection"].replace("_", " ")), ""),
        ("Checks against the campaign", "all agree", "good"))) + "</div>"
    body += f"""<p><strong>This is one synthetic navigation-only flight of a reference filter, not an autopilot or a real aircraft.</strong> It was picked
by hand, so it says nothing about how often this happens. The displayed verdict checks horizontal error above {receipt['campaign']['limit_m']:g} m and vertical error above
{receipt['campaign']['vertical_limit_m']:g} m separately. Each requires one continuous second.
The original unsafe and misled fields below cover only horizontal error. Misled also requires a claimed 95% radius inside the horizontal limit.</p>"""
    body += viewer([f"{label.capitalize()}: {seen['case']}" for label, seen in flown.items()], "Replay the flight",
                   "Amber marks the fault window. Time zero is take-off. Truth is shown here for judging; the filter never received it.")
    show = lambda x: "none" if x is None else f"{x:.6g}" if type(x) in (int, float) else str(x)[:16]
    for label, f in flights.items():
        body += f"<h2>Recorded against replayed: {esc(label)}</h2>" + table(["Value", "Campaign", "This replay"], [
            [k, show(f["recorded"][k]), "not rechecked" if k not in f["replayed"] else show(f["replayed"][k])] for k in f["recorded"]])
        body += f"<details><summary>{len(f['events'])} events</summary>" + table(["Time (s)", "Event"], [[f"{e['t_s']:.1f}", e["event"]] for e in f["events"]]) + "</details>"
    body += "<h2>Evidence files</h2>" + table(["File", "SHA-256"], [[k, x["sha256"]] for k, x in receipt["files"].items()])
    body += "<h2>Settings and versions</h2><pre>" + esc(json.dumps({k: receipt[k] for k in ("campaign", "record", "replayed_with", "tolerance")}, indent=1)) + "</pre>"
    return document(f"Block {rec['block']}, slot {rec['slot']}, index {rec['index']}: {state}", "Campaign record", f"{rec['filter']} on {rec['scenario']}", body,
                    {"shown": shown}, gate.JS + "const shared=replay;replay=i=>({...shared(i),events:kinds[i].events});" + PLAYER).encode()


def evidence(m, row, slot, index):
    """{relative path: bytes} for one record, or ValueError if the replay disagrees with it."""
    campaign._one_thread()
    runs = {"control": index, **({"fault": slot * campaign.SEEDS + index} if slot else {})}
    flown, flights = {}, {}
    for label, r in runs.items():
        seen = flown[label] = observe(m["name"], row, r, m["limit_m"])
        was, now, wrong = compare(row, r, seen)
        if wrong:
            raise ValueError(f"block {row['block']}, run {r} ({label}) does not repeat what the campaign recorded: {', '.join(wrong)}")
        flights[label] = {"run": r, "scenario": seen["case"], "settings": threats.get(seen["case"]).parts, "recorded": was, "replayed": now,
                          "phase_edges_s": seen["edges"].tolist(), "events": events(seen)}
    if slot and not np.array_equal(flown["control"]["truth"].p, flown["fault"]["truth"].p):
        raise ValueError("the control and the fault did not fly the same route")
    files = {k: x for label, seen in flown.items() for k, x in _series(label, seen).items()}
    files["truth/flight.csv"] = _truth(flown["control"])
    entry = lambda x: {"sha256": hashlib.sha256(x).hexdigest(), "bytes": len(x)}
    chosen = "fault" if slot else "control"
    receipt = {
        "format": FORMAT, "kind": "navigation-only", "what": "one synthetic reference-filter campaign record, replayed and checked",
        "campaign": {k: m.get(k) for k in ("name", "format", "limit_m", "vertical_limit_m", "seeds_per_block", "faults_per_seed",
                                           "deadreckon", "sim_version", "code_sha256", "numpy", "python")},
        "record": {"block": row["block"], "slot": slot, "index": index, "exported_as": chosen, "filter": row["filter"],
                   "scenario": row["scenarios"][slot], "seed": flown[chosen]["seed"], "block_sha256": campaign._digest(row)},
        "replayed_with": {"deadreckon": __version__, "sim_version": SIM_VERSION, "code_sha256": campaign.code_hash(), "numpy": np.__version__,
                          "python": platform.python_version(), "platform": f"{platform.system()} {platform.machine()}",
                          "method": "each flight simulated alone; scalar filter in its own process, one measurement at a time"},
        "tolerance": {"nees_floor": 1e-6, "metres": campaign_report.TOLERANCE_M, "relative": RELATIVE, "times_s": 1 / verdict.HZ,
                      "exact": ["replay_sha256", *campaign.FLAGS, "detection", "latency_s"], "not_enforced": list(NOT_RECHECKED)},
        "agrees": True, "flights": flights, "files": {k: entry(files[k]) for k in sorted(files)}}
    files["report.html"] = _page(receipt, flown)
    receipt["files"]["report.html"] = entry(files["report.html"])
    files["receipt.json"] = _json(receipt)
    return files


def _new(save):
    if os.path.lexists(save):
        raise ValueError(f"{save} already exists; choose a new folder")


def write(save, files):
    """All of the files or none of them, and never on top of anything."""
    save = Path(save)
    _new(save)
    save.parent.mkdir(parents=True, exist_ok=True)
    stage = save.with_name(f".{save.name}.{os.getpid()}.partial")
    stage.mkdir()
    try:
        for name, x in files.items():
            (stage / name).parent.mkdir(exist_ok=True)
            (stage / name).write_bytes(x)
        _new(save)
        os.rename(stage, save)  # fails if a folder with anything in it appeared meanwhile
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise


# --- command line

def add_arguments(sub):
    p = sub.add_parser("replay", help="replay one record, check it and save the evidence; refuses if anything disagrees")
    p.add_argument("--out", required=True, metavar="DIR", help="the campaign's folder, which is only read")
    p.add_argument("--block", type=int, required=True, help="block number, from 0")
    p.add_argument("--slot", type=int, required=True, help="0 for the clean control, 1 to 4 for a fault")
    p.add_argument("--index", type=int, required=True, help="which of the block's 25 flights, 0 to 24")
    p.add_argument("--save", required=True, metavar="NEW_DIR", help="where to write the evidence; must not exist yet")


def main(a) -> int:
    _new(a.save)  # before the slow part
    m, row = select(a.out, a.block, a.slot, a.index)
    print(f"Replaying block {a.block}, slot {a.slot}, index {a.index}{' and its control' if a.slot else ''}...", flush=True)
    files = evidence(m, row, a.slot, a.index)
    write(a.save, files)
    print(f"Agrees with the campaign. Open {Path(a.save) / 'report.html'}\n"
          f"receipt.json sha256 {hashlib.sha256(files['receipt.json']).hexdigest()}")
    return 0
