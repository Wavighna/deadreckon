"""Turns the files one replay command saved into the values a receipt keeps.

Everything here works from the saved bytes. It shares no code with deadreckon: the input hash is taken over the
measurement file, and the errors and verdicts are worked out again from the filter's answers and the true path.
The SHA-256 of this file is part of what every receipt is bound to, so changing it makes the receipts stale.
"""
import csv
import hashlib
import json
import math
import re

HZ, HELD = 5, 6              # samples a second; samples in a row that make "for a second"
CHI95 = 5.991464547          # 95% point of chi-squared with 2 degrees of freedom
FALSE_GPS = {"jump", "drift", "altitude", "replay"}
FLAGS = ("unsafe", "misled", "false_alarm")
OUTCOMES = ("none", "detected", "missed", "alarmed_before_onset")
NUMBERS = ("unsafe_at_s", "worst_before_m", "worst_during_m", "worst_after_m", "end_m", "nees", "latency_s", "at_start_m",
           "at_release_m", "mean_nis", "nis_epochs", "bound_out_s", "error_out_s", "radius_start_m", "radius_release_m",
           "radius_end_m", "max_vertical_m", "vertical_at_s")
FIELDS = ("replay_sha256", *FLAGS, "detection", *NUMBERS)
UNSEEN = ("mean_nis", "nis_epochs")  # the filter never reports its innovations, so no replay can show these


class Unusable(ValueError):
    """The saved evidence is incomplete, damaged or about something else."""


def recorded(row, run):
    """What the campaign's ledger says about one run."""
    out = {"replay_sha256": row["replay_sha256"][run], **{k: row[k][run] == "1" for k in FLAGS},
           "detection": OUTCOMES[int(row["detection"][run])]}
    return {**out, **{k: row[k][run] for k in NUMBERS}}


def window(scenario, seconds):
    """[0, fault start, fault end, end of flight] from the scenario's own text."""
    parts = dict(x.split("=") for x in scenario.split("+")[-1].partition(":")[2].split(","))
    if "start" not in parts or "length" not in parts:
        raise Unusable("the scenario does not give its fault window")
    start = float(round(float(parts["start"])))
    return [0.0, start, min(start + round(float(parts["length"])), seconds - 30.0), float(seconds)]


def lasting(bad):
    """Index at which the first full second of True begins, or None."""
    held = 0
    for k, x in enumerate(bad):
        held = held + 1 if x else 0
        if held == HELD:
            return k - HELD + 1
    return None


def solve(P, e):
    """e' P^-1 e for a symmetric 3x3 matrix given as (nn, ne, nd, ee, ed, dd)."""
    a, b, c, d, f, g = P
    A, B, C = d * g - f * f, c * f - b * g, b * f - c * d
    D, E, F = a * g - c * c, b * c - a * f, a * d - b * b
    det = a * A + b * B + c * C
    x, y, z = e
    return (x * (A * x + B * y + C * z) + y * (B * x + D * y + E * z) + z * (C * x + E * y + F * z)) / det


def judge(answers, truth, scenario, limit, vertical):
    """Every value the ledger keeps about a run that the evidence can show, worked out from the 5 Hz samples.

    answers: (pn, pe, pd, Pnn, Pne, Pnd, Pee, Ped, Pdd, flags) for each sample; truth: (pn, pe, pd).
    """
    if len(answers) != len(truth) or len(answers) % HZ:
        raise Unusable(f"{len(answers)} answers for {len(truth)} true positions")
    edges = window(scenario, len(answers) // HZ)
    _, start, stop, _ = edges
    t = [(k + 1) / HZ for k in range(len(answers))]
    err = [[a[i] - b[i] for i in range(3)] for a, b in zip(answers, truth)]
    miss, high = [math.hypot(e[0], e[1]) for e in err], [abs(e[2]) for e in err]
    radius = [math.sqrt(CHI95 * ((a[3] + a[6]) / 2 + math.hypot((a[3] - a[6]) / 2, a[4]))) for a in answers]
    at = lambda s: round(s * HZ) - 1
    since = lambda bad: (lambda k: None if k is None else t[k])(lasting(bad))
    first = lambda bad: next((x for x, b in zip(t, bad) if b), None)
    worst = lambda keep: max((m for m, x in zip(miss, t) if keep(x)), default=0.0)
    each = [min(solve(a[3:9], e), 1e9) for a, e in list(zip(answers, err))[HZ - 1::HZ]]
    alarm = [bool(int(a[9]) & 2) for a in answers[HZ - 1::HZ]]  # the spoofing flag at the end of each second
    raised = [s for s, x in enumerate(alarm, 1) if x and (s == 1 or not alarm[s - 2]) and start < s <= stop]
    lies = bool({x.partition(":")[0] for x in scenario.split("+")} & FALSE_GPS)
    seen = "none" if not lies else "detected" if raised else "alarmed_before_onset" if start > 0 and alarm[max(0, int(start) - 1)] else "missed"
    unsafe, misled = since([m > limit for m in miss]), since([m > limit > r for m, r in zip(miss, radius)])
    return {"unsafe": unsafe is not None, "misled": misled is not None, "detection": seen,
            "false_alarm": any(x for s, x in enumerate(alarm, 1) if not lies or s <= start),
            "unsafe_at_s": unsafe, "worst_before_m": worst(lambda x: x <= start), "worst_during_m": worst(lambda x: start < x <= stop),
            "worst_after_m": worst(lambda x: x > stop), "end_m": miss[-1], "nees": sum(each) / len(each) / 3,
            "latency_s": raised[0] - start if seen == "detected" else None, "at_start_m": miss[at(start)], "at_release_m": miss[at(stop)],
            "bound_out_s": first([r > 500 for r in radius]), "error_out_s": first([m > 500 for m in miss]),
            "radius_start_m": radius[at(start)], "radius_release_m": radius[at(stop)], "radius_end_m": radius[-1],
            "max_vertical_m": max(high), "vertical_at_s": since([h > vertical for h in high])}, edges


def _columns(raw, names, where):
    rows = csv.reader(raw.decode("ascii").splitlines())
    head = next(rows, [])
    if any(n not in head for n in names):
        raise Unusable(f"{where} lacks a column")
    pick = [head.index(n) for n in names]
    out = [[float(r[i]) for i in pick] for r in rows]
    if not all(math.isfinite(x) for r in out for x in r):
        raise Unusable(f"{where} holds a value that is not a number")
    if any(abs(r[0] - (k + 1) / HZ) > 1e-9 for k, r in enumerate(out)):
        raise Unusable(f"{where} is not at {HZ} Hz")
    return [r[1:] for r in out]


def read(folder, case, limit, vertical):
    """What one evidence folder shows: {flights, evidence}. Raises Unusable when it cannot be relied on."""
    try:
        text = (folder / "receipt.json").read_bytes()
        said = json.loads(text)
        listed, files = said["files"], {}
        there = {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()} - {"receipt.json"}
        if there != set(listed):
            raise Unusable("the evidence folder does not hold the files its receipt lists")
        for name, x in listed.items():
            files[name] = (folder / name).read_bytes()
            if hashlib.sha256(files[name]).hexdigest() != x["sha256"]:
                raise Unusable(f"{name} does not match its own receipt")
        rec = said["record"]
        for k in ("block", "slot", "index", "scenario", "seed"):
            if rec[k] != case[k]:
                raise Unusable(f"the evidence is for another {k}: {rec[k]!r}")
        if rec["filter"] != case["estimator"]:
            raise Unusable(f"the evidence is for another estimator: {rec['filter']!r}")
        wanted = {"control": 0, **({"fault": case["slot"]} if case["slot"] else {})}
        if set(said["flights"]) != set(wanted):
            raise Unusable("the evidence does not hold the expected flights")
        truth = _columns(files["truth/flight.csv"], ("t_s", "pn_m", "pe_m", "pd_m"), "truth/flight.csv")
        flights = {}
        for label, slot in wanted.items():
            f, name = said["flights"][label], f"estimates/{label}.csv"
            if f["run"] != slot * case["seeds"] + case["index"] or f["scenario"] != case["scenarios"][label]:
                raise Unusable(f"the {label} flight is another run")
            answers = _columns(files[name], ("t_s", "pn_m", "pe_m", "pd_m", "P_nn_m2", "P_ne_m2", "P_nd_m2", "P_ee_m2", "P_ed_m2", "P_dd_m2", "flags"), name)
            values, edges = judge(answers, truth, f["scenario"], limit, vertical)
            values["replay_sha256"] = hashlib.sha256(files[f"inputs/{label}.bin"]).hexdigest()
            flights[label] = {"run": f["run"], "samples": len(answers), "window_s": edges[1:3], "window_agrees": f["phase_edges_s"] == edges,
                              "recorded": {k: f["recorded"].get(k) for k in FIELDS},
                              "command": {k: f["replayed"][k] for k in FIELDS if k in f["replayed"]},
                              "recomputed": {k: values[k] for k in FIELDS if k in values}}
    except (OSError, KeyError, TypeError, AttributeError, IndexError, ZeroDivisionError, RecursionError) as e:
        raise Unusable(f"the evidence is malformed: {type(e).__name__}: {e}") from None
    except ValueError as e:
        raise e if isinstance(e, Unusable) else Unusable(f"the evidence is malformed: {type(e).__name__}: {e}") from None
    return {"flights": flights, "evidence": {"receipt_sha256": hashlib.sha256(text).hexdigest(), "files": len(files), "bytes": sum(map(len, files.values())) + len(text)},
            "said": {"tolerance": said.get("tolerance"), "code_sha256": said.get("replayed_with", {}).get("code_sha256"),
                     "numpy": said.get("replayed_with", {}).get("numpy"), "python": said.get("replayed_with", {}).get("python")}}


def scrub(text, names, most=1500):
    """The end of a program's output, without this computer's paths."""
    for path, name in sorted(names.items(), key=lambda x: -len(x[0])):
        text = text.replace(path, name)
    return re.sub(r"/(?:Users|home|private|var)/[^\s\"']*", "[path]", text)[-most:]
