"""One decision about a release, from the gate, the recovery check and the standalone audit together.

    python -m deadreckon.bench.decision before after --out decision
        [--gate comparison.json] [--recovery recovery.json] [--audit audit.json] [--page explorer.html] [--note why.txt]

It copies the two recordings once and runs all three checks on that copy, the audit as a separate program that
shares no code with this one. Saved results are optional; one that is given must say exactly what a fresh run on
these files says. The first of these that applies is the outcome:

    invalid (1)       a file is missing, damaged or altered, or two sources contradict each other
    regression (3)    a flight newly fails, or no longer recovers as well
    inconclusive (4)  neither is known, but some evidence is missing
    pass (0)          all three checks ran on complete evidence and found nothing worse

A lesser finding is still listed beside a greater one. Exit code 2 is wrong usage. See docs/release-decision.md.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from ..reporting import document, esc
from . import gate, recovery, verdict
from .explore import AXES, load

EXIT = {"pass": 0, "invalid": 1, "regression": 3, "inconclusive": 4}
AUDITOR = Path(__file__).with_name("standalone_audit.py")
FILES = ("recording.json", "replays.json", "traces.json")
SIDES = ("baseline", "candidate")
WORDS = {name: word.lower() for name, word, *_ in AXES}   # across: horizontal, up: vertical
FIELDS = {name: rest for name, _, *rest in AXES}          # its verdict, time and overconfidence fields
SHOWN = 50  # contradictions listed one by one
LIMITS = [
    "It judges the recorded scenarios and seeds only. It is not a failure rate, and it says nothing about scenarios nobody recorded.",
    "These are fast navigation-only simulations, not autopilot or real flights.",
    "A slower recovery is reported and not failed. How much slower is acceptable depends on the aircraft.",
    "The gate and the recovery check share code. The audit shares none, but the same author wrote it to the same definitions.",
    "Files changed consistently everywhere agree with each other. Only an earlier result you trust can show that: give it with --audit."]


class Refused(Exception):
    """An input that stops the comparison. Holds (source, text, evidence) triples."""

    def __init__(self, source, text, evidence=()):
        super().__init__(text)
        self.found = [(source, text, list(evidence))]


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


# --- evidence: a file by its role and hash, a JSON pointer into it, and the value found there

class Evidence:
    def __init__(self, hashes, sides):
        self.hashes, self.sides = hashes, sides
        self.index = [{gate.key(r): i for i, r in enumerate(rec["flights"])} for rec, _, _ in sides]

    def at(self, side, file, *path):
        """What this file holds at this place, or a note that the file is missing."""
        role = f"{SIDES[side]}/{file}"
        value = self.sides[side][FILES.index(file)]
        if value is None:
            return {"file": role, "sha256": None, "pointer": "", "missing": True}
        for k in path:
            value = value[k]
        return {"file": role, "sha256": self.hashes[role], "pointer": "".join("/" + str(k).replace("~", "~0").replace("/", "~1") for k in path), "value": value}

    def row(self, side, flight, field):
        i = self.index[side][flight]
        return self.at(side, "recording.json", "flights", i, field) if field in self.sides[side][0]["flights"][i] else None

    def sample(self, side, flight, series, k):
        if not self.sides[side][2] or not self.sides[side][2]["flights"][flight]:
            return self.at(side, "traces.json") if not self.sides[side][2] else self.at(side, "traces.json", "flights", flight)
        return self.at(side, "traces.json", "flights", flight, series, k)


def _k(seconds):
    return round(seconds * verdict.HZ) - 1


def kept(*items):
    out = []
    for x in items:
        if x is not None and x not in out:
            out.append(x)
    return out


# --- the inputs

def snapshot(folders, where):
    """Copies the bundle once, so that every check reads the same bytes. Returns their hashes by role."""
    hashes = {}
    for side, folder in zip(SIDES, folders):
        (where / side).mkdir()
        for file in FILES:
            role = f"{side}/{file}"
            try:
                raw = (Path(folder) / file).read_bytes()
            except FileNotFoundError:
                if file == "traces.json":
                    continue  # an older recording: allowed, and never a pass
                raise Refused("inputs", f"{role} is missing", [{"file": role, "sha256": None, "pointer": "", "missing": True}]) from None
            except OSError as e:
                raise Refused("inputs", f"{role} cannot be read: {e.strerror}") from None
            (where / side / file).write_bytes(raw)
            hashes[role] = sha(raw)
    return hashes


def run_audit(where, limits, page, auditor=AUDITOR):
    """The audit's own JSON result, from its own process with nothing of ours importable."""
    out = where / "audit.json"
    if not Path(auditor).is_file():
        raise Refused("audit", "the audit program is missing, so nothing checked the evidence independently")
    r = subprocess.run([sys.executable, "-I", "-S", str(auditor), str(where / SIDES[0]), str(where / SIDES[1]), "--limit", repr(limits["across"]),
                        "--limit-vertical", repr(limits["up"]), "--json", str(out), *(["--sample", str(where / "page")] if page else [])], capture_output=True, text=True)
    try:
        x = json.loads(out.read_text(encoding="utf-8"))
        if x["kind"] != "standalone-audit" or x["exit_code"] != r.returncode or x["outcome"] not in ("pass", "invalid", "regression", "unknown", "contradicted"):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        raise Refused("audit", f"the audit did not finish (exit {r.returncode}): {r.stderr.strip()[-300:]}") from None
    return x


def read_saved(name, path, kind):
    try:
        raw = Path(path).read_bytes()
        x = json.loads(raw)
    except OSError as e:
        raise Refused("inputs", f"the saved {name} result cannot be read: {e.strerror}") from None
    except (ValueError, RecursionError):
        raise Refused("inputs", f"the saved {name} result is not readable JSON") from None
    if not isinstance(x, dict) or x.get("kind") != kind:
        raise Refused("inputs", f"the saved {name} result is not a {kind} file")
    return raw, x


def first_difference(a, b, path=""):
    """A JSON pointer to the first place two values differ, or None."""
    if type(a) is not type(b) and not (isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool)):
        return path or "/"
    if isinstance(a, dict):
        for k in [*a, *(k for k in b if k not in a)]:
            here = path + "/" + str(k).replace("~", "~0").replace("/", "~1")
            if k not in a or k not in b:
                return here
            d = first_difference(a[k], b[k], here)
            if d:
                return d
        return None
    if isinstance(a, list):
        if len(a) != len(b):
            return path or "/"
        return next((d for i, (x, y) in enumerate(zip(a, b)) for d in [first_difference(x, y, f"{path}/{i}")] if d), None)
    return None if a == b else path or "/"


# --- agreement

def identity(name, x):
    """What each result says it compared, in the same words, so far as it says it."""
    if name == "gate":
        return {"versions": [x["baseline"]["label"], x["candidate"]["label"]], "limits_m": {"across": x["limit_m"], "up": x["limit_vertical_m"]},
                "scenarios": sorted(x["cases"]), "seeds": x["seeds"], "pair count": x["overall"]["flights"]}
    if name == "recovery":
        flights = list(dict.fromkeys(p["flight"] for p in x["pairs"]))
        return {"versions": x["labels"], "limits_m": x["limits_m"], "scenarios": sorted({p["case"] for p in x["pairs"]}), "seeds": x["seeds"], "pair count": len(flights), "pairs": flights}
    return {"versions": x["labels"], "limits_m": x["limits_m"], "scenarios": sorted({p["case"] for p in x["pairs"]}), "seeds": list(dict.fromkeys(p["seed"] for p in x["pairs"])),
            "pair count": len(x["pairs"]), "pairs": [p["flight"] for p in x["pairs"]]}


def agree(results, hashes, checks):
    """Every result must be about the same pairs, versions, limits and bytes, and must tell the same story."""
    told = {n: identity(n, x) for n, x in results.items()}
    for field in ("versions", "limits_m", "scenarios", "seeds", "pair count", "pairs"):
        said = {n: t[field] for n, t in told.items() if field in t}
        first = said["audit"]
        # A recording older than the vertical verdict states no vertical limit. That is missing evidence, counted as such below.
        same = lambda v: all(v[k] in (first[k], None) for k in first) if field == "limits_m" else v == first
        checks.append({"check": f"same {field.replace('_m', '')} in " + ", ".join(said), "ok": all(same(v) for v in said.values()), "found": first if field != "pairs" else f"{len(first)} named pairs"})
    checks.append({"check": "the audit read the same bytes", "ok": results["audit"]["inputs"] == hashes, "found": f"{len(hashes)} files"})
    audited = {p["flight"]: p for p in results["audit"]["pairs"]}
    g, story = results["gate"]["overall"], []
    for axis, new, fixed in (("across", "introduced", "fixed"), ("up", "introduced_vertical", "fixed_vertical")):
        for flight, p in audited.items():
            ours = "new failure" if flight in g[new] else "fixed" if flight in g[fixed] else None
            theirs = p["change"][axis]
            if theirs != "unknown" and (ours or theirs) != theirs or theirs in ("new failure", "fixed") and ours is None:
                story.append(f"{flight} {WORDS[axis]}: the gate says {ours or 'no change'}, the audit {theirs}")
    checks.append({"check": "the gate and the audit agree on every new failure and fix", "ok": not story, "found": story or "yes"})
    story = []
    for p in results["recovery"]["pairs"]:
        axis = next(a for a, w in WORDS.items() if w == p["axis"])
        for side in SIDES:
            a, b = p[side]["episodes"], audited[p["flight"]][side][axis]["intervals"]
            known = lambda v: None if isinstance(v, dict) else v
            a = a if a is None else [(e["breach_s"], e["recovery_s"], e["breach_s"] is None or e["recovery"] == "unknown") for e in a]
            b = b if b is None else [(known(e["breach"]), known(e["recovery"]), any(isinstance(v, dict) for v in e.values())) for e in b]
            if a != b:
                story.append(f"{p['flight']} {p['axis']} {side}: {a} against {b}")
    checks.append({"check": "the recovery check and the audit agree on every breach and recovery", "ok": not story, "found": story or "yes"})


# --- findings

def new_failures(g, ev):
    out = []
    for axis, field in (("across", "introduced"), ("up", "introduced_vertical")):
        bad, at, _ = FIELDS[axis]
        for flight in g["overall"][field]:
            row = ev.sides[1][0]["flights"][ev.index[1][flight]]
            crashed = row["status"] == "crashed"
            proof = [ev.row(0, flight, bad), ev.row(1, flight, "status") if crashed else ev.row(1, flight, bad), ev.row(1, flight, at)]
            if row.get(at) is not None:
                k = _k(row[at])
                proof += [ev.sample(1, flight, axis, k), ev.sample(1, flight, axis, k + verdict.RUN - 1)]
            text = "the candidate crashed" if crashed else f"safe before, unsafe now from {row[at]:.1f} s" if row.get(at) is not None else "safe before, unsafe now"
            out.append(("regression", "gate", flight, axis, text, kept(*proof)))
    return out


def worse_recoveries(r, ev):
    out = []
    for p in r["pairs"]:
        if p["result"] != "worse":
            continue
        axis, flight = next(a for a, w in WORDS.items() if w == p["axis"]), p["flight"]
        last = ev.sides[1][2]["samples"] - 1
        proof = [ev.sample(0, flight, axis, _k(e["recovery_s"])) for e in (p["baseline"]["episodes"] or [])[-1:] if e["recovery_s"]]
        proof.append(ev.sample(0, flight, axis, last))
        proof += [ev.sample(1, flight, axis, _k(e["breach_s"])) for e in (p["candidate"]["episodes"] or [])[-1:] if e["breach_s"]]
        proof.append(ev.sample(1, flight, axis, last))
        out.append(("regression", "recovery", flight, axis, recovery.why({**p, "new_failure": False}), kept(*proof)))
    return out


def gaps(results, ev):
    """Everything any of the three checks could not judge, once for each flight and axis."""
    found = {}
    note = lambda flight, axis, text, *proof: found.setdefault((flight, axis), []).append((text, proof))
    for flight in results["gate"]["overall"]["vertical_not_measured"]:
        note(flight, "up", "the gate has no vertical verdict", *(ev.row(s, flight, "status") for s in (0, 1)))
    for p in results["recovery"]["pairs"]:
        if p["result"] == "unknown":
            note(p["flight"], next(a for a, w in WORDS.items() if w == p["axis"]), "the recovery cannot be judged")
    for p in results["audit"]["pairs"]:
        for axis in WORDS:
            for s, side in enumerate(SIDES):
                x = p[side][axis]
                row = ev.sides[s][0]["flights"][ev.index[s][p["flight"]]]
                unsaid = [field for field in FIELDS[axis] if field not in row or row[field] is None and field != FIELDS[axis][1]]  # a time may be null
                unsaid += [field for field in ("worst_vertical_m", "unsafe_either") if axis == "up" and row.get(field) is None]
                if unsaid and row["status"] == "flown":  # the audit may know better, but the recording never said
                    note(p["flight"], axis, f"the {side} recording has no {' or '.join(unsaid)}", ev.row(s, p["flight"], "status"), *(ev.row(s, p["flight"], u) for u in unsaid))
                trace = ev.sides[s][2]
                if not trace or trace["flights"][p["flight"]] is None:
                    note(p["flight"], axis, f"the {side} {'has no 5 Hz samples' if not trace else 'crashed'}", ev.sample(s, p["flight"], axis, 0), ev.row(s, p["flight"], "status"))
                    continue
                lost = [w for w, bad in (("whether it was unsafe", x["unsafe"] is None), ("a breach or recovery time", not x["timing_known"]),
                                         ("overconfidence", x["overconfident"] is None)) if bad]
                if lost:
                    note(p["flight"], axis, f"the audit cannot work out {', '.join(lost)} for the {side}")
                for series, what in ((axis, "error"), (axis + "_bound", "claimed bound")):
                    y = trace["flights"][p["flight"]][series]
                    if None in y:
                        note(p["flight"], axis, f"{y.count(None)} {what} samples are missing from the {side}", ev.sample(s, p["flight"], series, y.index(None)))
    return [("inconclusive", "coverage", flight, axis, "; ".join(dict.fromkeys(t for t, _ in items)), kept(*(e for _, proof in items for e in proof)))
            for (flight, axis), items in found.items()]


def direction(g, r, audit, back=False):
    """What moving one way gains and costs. `audit` is always the forward one, so its sides are swapped for the way back."""
    sides = SIDES[::-1] if back else SIDES
    o = g["overall"]
    axes = {}
    for axis, new, fixed in (("across", "introduced", "fixed"), ("up", "introduced_vertical", "fixed_vertical")):
        rows = [p for p in r["pairs"] if p["axis"] == WORDS[axis]]
        axes[axis] = {"new_failures": o[new], "fixed": o[fixed], "recovery_worse": [p["flight"] for p in rows if p["result"] == "worse"],
                      "recovery_better": [p["flight"] for p in rows if p["result"] == "better"], "extra_outside_s": r["summary"][WORDS[axis]]["all"]["extra_outside_s"],
                      "overconfident": [audit["overconfident"][s][axis] for s in sides]}
    return {"from": r["labels"][0], "to": r["labels"][1], "regresses": bool(o["introduced_any"] or r["worse"]), "axes": axes}


# --- the decision

def decide(baseline, candidate, limits=None, saved=None, page=None, note=None, auditor=AUDITOR):
    """(report, the two loaded sides or None). Never raises for bad evidence: that is the outcome "invalid"."""
    limits = {"across": 50.0, "up": 20.0} if limits is None else limits
    r = {"format": 1, "kind": "release-decision", "outcome": None, "exit_code": None, "headline": None, "limits_m": limits, "inputs": {}, "saved_results": {},
         "auditor_sha256": sha(Path(auditor).read_bytes()) if Path(auditor).is_file() else None, "checks": [], "findings": [], "parts": {},
         "directions": None, "same_evidence_twice": False, "note": note, "not_established": LIMITS}
    found, sides = [], None
    try:
        with tempfile.TemporaryDirectory() as t:
            sides = _judge(r, found, (baseline, candidate), limits, saved or {}, page, auditor, Path(t))
    except Refused as e:
        found += [("invalid", source, None, None, text, proof) for source, text, proof in e.found]
    return _conclude(r, found), sides


def _judge(r, found, folders, limits, saved, page, auditor, where):
    hashes = snapshot(folders, where)
    r["inputs"] = dict(hashes)
    if page:
        try:
            raw = Path(page).read_bytes()
        except OSError as e:
            raise Refused("inputs", f"the explorer page cannot be read: {e.strerror}") from None
        (where / "page").write_bytes(raw)
        r["inputs"]["page"] = sha(raw)
    kinds = {"gate": "navigation-only", "recovery": "recovery-comparison", "audit": "standalone-audit"}
    given = {}
    for name, path in saved.items():
        raw, given[name] = read_saved(name, path, kinds[name])
        r["saved_results"][name] = sha(raw)

    audit = run_audit(where, limits, page, auditor)
    r["parts"]["audit"] = {"outcome": audit["outcome"], "exit_code": audit["exit_code"], "result": audit}
    if audit["outcome"] == "invalid":
        raise Refused("audit", audit["reason"])
    wrong = audit["claims"]["contradicted"]
    found += [("invalid", "audit", None, None, x, []) for x in wrong[:SHOWN]]
    if len(wrong) > SHOWN:
        found.append(("invalid", "audit", None, None, f"and {len(wrong) - SHOWN} more contradictions, all in parts.audit", []))
    try:
        old, new = (load(where / s) for s in SIDES)
        results = {"gate": gate.compare(old[0], new[0]), "recovery": recovery.compare(old, new), "audit": audit}
        reverse = gate.compare(new[0], old[0]), recovery.compare(new, old)
    except ValueError as e:
        raise Refused("inputs", str(e).replace(str(where) + "/", "")) from None
    # Through JSON and back, so that a fresh result and a saved one are compared as the same kind of thing.
    results = {k: json.loads(json.dumps(v)) for k, v in results.items()}
    failed = bool(results["gate"]["overall"]["introduced_any"])
    r["parts"]["gate"] = {"outcome": "new failures" if failed else "no new failure", "exit_code": gate.NEW_FAILURE if failed else 0, "result": results["gate"]}
    code = {"pass": 0, "fail": recovery.FAIL, "inconclusive": recovery.INCONCLUSIVE}
    r["parts"]["recovery"] = {"outcome": results["recovery"]["outcome"], "exit_code": code[results["recovery"]["outcome"]], "result": results["recovery"]}

    agree(results, r["inputs"], r["checks"])
    for name, x in given.items():
        where_ = first_difference(x, results[name])
        said = ""
        if where_:
            try:  # name the plainest reason first: other versions, limits or pairs, or other files
                a, b = identity(name, x), identity(name, results[name])
                said = next((f": it is about other {k.replace('_m', '')}" for k in a if a[k] != b[k]), "")
            except (KeyError, TypeError, AttributeError):
                pass
            if not said and name == "audit" and isinstance(x.get("inputs"), dict):
                other = [k for k in sorted({*x["inputs"], *r["inputs"]}) if x["inputs"].get(k) != r["inputs"].get(k)]
                said = f": it read other bytes, or none, for {', '.join(other)}" if other else ""
        r["checks"].append({"check": f"the saved {name} result is what these files give", "ok": not where_, "found": f"differs at {where_}{said}" if where_ else "identical"})
    found += [("invalid", "inputs", None, None, f"Does not hold: {c['check']}. Found: {'; '.join(c['found'][:5]) if isinstance(c['found'], list) else c['found']}", []) for c in r["checks"] if not c["ok"]]

    ev = Evidence(hashes, (old, new))
    found += new_failures(results["gate"], ev) + worse_recoveries(results["recovery"], ev) + gaps(results, ev)
    loose = audit["claims"]["unverifiable"]
    if loose:
        found.append(("inconclusive", "audit", None, None, f"{len(loose)} recorded claims cannot be checked, such as: {loose[0]}", []))
    for s, side in enumerate(SIDES):
        if not (old, new)[s][0].get("source_sha256"):
            found.append(("inconclusive", "coverage", None, None, f"the {side} recording does not say which source it flew", [ev.at(s, "recording.json", "label")]))
    r["not_established"] = LIMITS + [f"The audit did not check: {x[0].lower() + x[1:]}" for x in audit["not_checked"]]
    r["directions"] = [direction(results["gate"], results["recovery"], audit), direction(*reverse, audit, back=True)]
    r["same_evidence_twice"] = all(hashes.get(f"baseline/{f}") == hashes.get(f"candidate/{f}") for f in FILES)
    return old, new


def _conclude(r, found):
    r["findings"] = [dict(zip(("level", "source", "flight", "axis", "text", "evidence"), (*f[:3], WORDS.get(f[3]), *f[4:])), id=i + 1) for i, f in
                     enumerate(sorted(found, key=lambda f: ("invalid", "regression", "inconclusive").index(f[0])))]
    count = {k: sum(f[0] == k for f in found) for k in ("invalid", "regression", "inconclusive")}
    r["counts"] = count
    r["outcome"] = next((k for k in count if count[k]), "pass")
    if r["outcome"] == "pass" and not (set(r["parts"]) == {"gate", "recovery", "audit"} and r["checks"] and all(p["exit_code"] == 0 for p in r["parts"].values())):
        # Nothing should reach this. A pass has to be earned by all three parts, not by an empty list of findings.
        r["outcome"] = "invalid"
        r["findings"].append({"level": "invalid", "source": "decision", "flight": None, "axis": None, "text": "the three checks did not all pass, yet none gave a reason", "evidence": [], "id": 1})
        count["invalid"] = 1
    r["exit_code"] = EXIT[r["outcome"]]
    many = lambda n, one, more: f"{n} {one if n == 1 else more}"
    fails, stuck = (sum(f[0] == "regression" and f[1] == s for f in found) for s in ("gate", "recovery"))
    also = f" {many(count['inconclusive'], 'gap', 'gaps')} in the evidence as well." if count["inconclusive"] else ""
    r["headline"] = {
        "invalid": f"Invalid: {many(count['invalid'], 'problem', 'problems')} with the evidence, so there is no decision.",
        "regression": f"Regression: {many(fails, 'new failure', 'new failures')} and {many(stuck, 'worse recovery', 'worse recoveries')}." + also,
        "inconclusive": f"Inconclusive: nothing is known to be worse, but {many(count['inconclusive'], 'gap leaves', 'gaps leave')} the answer open.",
        "pass": "Pass: no new failure, no worse recovery, and no gap in the evidence."}[r["outcome"]]
    return r


# --- words and the page

def by_case(flights):
    n = {}
    for f in flights:
        case = f.rpartition("#")[0]
        n[case] = n.get(case, 0) + 1
    return ", ".join(f"{k} ({v})" for k, v in n.items())


def tradeoff(d):
    """(gains, costs) of one direction, in sentences."""
    gains, costs = [], []
    for axis, x in d["axes"].items():
        w = WORDS[axis]
        for flights, into, words in ((x["fixed"], gains, "no longer goes unsafe|no longer go unsafe"), (x["new_failures"], costs, "newly goes unsafe|newly go unsafe"),
                                     (x["recovery_better"], gains, "ends better|end better"), (x["recovery_worse"], costs, "ends worse|end worse")):
            if flights:
                into.append(f"{len(flights)} {'flight' if len(flights) == 1 else 'flights'} {words.split('|')[len(flights) > 1]} {w}ly: {by_case(flights)}.")
        t = x["extra_outside_s"]
        if t and t["mean"][0] == t["mean"][1] and t["mean"][0]:
            (costs if t["mean"][0] > 0 else gains).append(f"Time outside the {w} limit {'rises' if t['mean'][0] > 0 else 'falls'} by {abs(t['mean'][0]):.1f} s a flight (95% interval for the change {recovery._interval(t, 1)} s).")
        a, b = x["overconfident"]
        if not a["unknown"] and not b["unknown"] and a["yes"] != b["yes"]:
            (gains if b["yes"] < a["yes"] else costs).append(f"Flights unsafe {w}ly while the estimator claimed to be inside the limit: {a['yes']} before, {b['yes']} after.")
    return gains, costs


def text(r):
    lines = [r["headline"], ""]
    if r["same_evidence_twice"]:
        lines += ["Both inputs are the same recording, so this says nothing about a change.", ""]
    for name in ("gate", "recovery", "audit"):
        p = r["parts"].get(name)
        lines.append(f"  {name}: {p['outcome']} (its own exit code {p['exit_code']})" if p else f"  {name}: did not finish")
    for level in ("invalid", "regression", "inconclusive"):
        rows = [f for f in r["findings"] if f["level"] == level]
        if rows:
            lines += ["", f"{level.capitalize()}:"] + [f"  [{f['id']}] {f['source']}: " + (f"{f['flight']} {f['axis']}: " if f["flight"] else "") + f["text"] for f in rows[:20]]
            if len(rows) > 20:
                lines.append(f"  and {len(rows) - 20} more, all in decision.json")
    if r["directions"] and r["outcome"] != "invalid" and not r["same_evidence_twice"]:
        for d in r["directions"]:
            gains, costs = tradeoff(d)
            lines += ["", f"From {d['from']} to {d['to']}:"] + ["  + " + x for x in gains] + ["  - " + x for x in costs] + ([] if gains or costs else ["  nothing known to change"])
    return "\n".join("".join(c if c.isprintable() else " " for c in x) for x in lines)


STYLE = recovery.STYLE + """
.verdict{border:2px solid var(--ink);border-left-width:14px;border-radius:10px;background:#fff;padding:16px 22px;margin:20px 0}.verdict b{font-size:24px}
.verdict.regression,.verdict.invalid{border-color:var(--red)}.verdict.pass{border-color:var(--green)}.verdict.inconclusive{border-style:dashed}
.two{display:grid;grid-template-columns:1fr 1fr;gap:14px}.two>div{background:#fff;border:1px solid var(--line);border-radius:10px;padding:14px 18px}.two h3{margin-top:0}
.finding{background:#fff;border:1px solid var(--line);border-radius:8px;padding:10px 14px;margin:8px 0}.finding p{margin:0;max-width:none}.finding td{white-space:normal;overflow-wrap:anywhere}
.finding details{margin:6px 0 0}.checks td{white-space:normal}@media(max-width:760px){.two{grid-template-columns:1fr}}
"""
MEANING = {"invalid": "The evidence is damaged, altered, incomplete or contradicts itself. Whatever else is listed below is not a decision.",
           "regression": "At least one flight is worse with the candidate. Gains elsewhere do not cancel this.",
           "inconclusive": "This is not a pass. The gaps listed below could hide something worse.",
           "pass": "All three checks ran on complete evidence."}


def _table(heads, rows, cls=""):
    return f"<div class='scroll {cls}' tabindex='0' role='region' aria-label='Table'><table><thead><tr>" + "".join(f"<th scope='col'>{esc(h)}</th>" for h in heads) + \
        "</tr></thead><tbody>" + "".join("<tr>" + "".join(f"<td>{esc(c)}</td>" for c in row) + "</tr>" for row in rows) + "</tbody></table></div>"


def _finding(f):
    what = f"<strong>{esc(f['flight'])}, {f['axis']}</strong>: " if f["flight"] else ""
    rows = [[e["file"], "the file is missing" if e.get("missing") else e["pointer"], "" if e.get("missing") else json.dumps(e["value"]), (e["sha256"] or "")[:12]] for e in f["evidence"]]
    proof = f"<details><summary>Evidence</summary>{_table(('File', 'Place in the file', 'Value there', 'File SHA-256 begins'), rows)}</details>" if rows else ""
    return f"<div class='finding' id='f{f['id']}'><p>{f['id']}. {what}{esc(f['text'])} <span class='small'>({esc(f['source'])})</span></p>{proof}</div>"


def _timelines(r, sides):
    """Horizontal, then vertical: every flight that left a limit in either version, those with findings first."""
    rec, end = r["parts"]["recovery"]["result"], r["parts"]["recovery"]["result"]["recording_ends_s"]
    if end is None:
        return "<h2>Timelines</h2><p>Neither recording has 5 Hz samples, so there is nothing to draw. A 1 Hz replay is too coarse to place these events.</p>"
    A, B = rec["labels"]
    blue, rust = recovery.BLUE, recovery.RUST
    out = f"""<h2>Timelines</h2><svg width="0" height="0" aria-hidden="true" style="position:absolute;width:0;margin:0"><defs><pattern id="gap" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="6" height="6" fill="#fff"/><line x1="0" y1="0" x2="0" y2="6" stroke="#5d7472" stroke-width="3"/></pattern></defs></svg>
<div class="key small"><span><i style="background:{blue}"></i>{esc(A)} outside the limit</span><span><i style="background:{rust}"></i>{esc(B)} outside the limit</span><span><i style="background:#c7dbec;border:1px solid {blue}"></i>pale: counted as outside, because no return lasted a second</span><span><i style="background:#fff0dc"></i>fault active</span><span><i style="background:repeating-linear-gradient(45deg,#5d7472 0 3px,#fff 3px 6px);border:1px solid #5d7472"></i>no evidence</span></div>"""
    for axis, word in WORDS.items():
        limit = r["limits_m"][axis]
        loud, quiet, still = "", "", 0
        for p in (p for p in rec["pairs"] if p["axis"] == word):
            mine = [f for f in r["findings"] if f["flight"] == p["flight"] and f["axis"] == word]
            if not mine and p["baseline"]["ending"] == p["candidate"]["ending"] == "never left":
                still += 1
                continue
            t = [s[2]["flights"][p["flight"]] if s[2] else None for s in sides]
            level = mine[0]["level"] if mine else ""
            drawn = recovery._timeline({**p, "labels": rec["labels"], "result": "worse" if level == "regression" else p["result"]}, [s and s[axis] for s in t], limit, end)
            links = " ".join(f"<a href='#f{f['id']}'>Finding {f['id']}</a>" for f in mine)
            card = f"""<div class="flight {'worse' if level == 'regression' else 'unknown' if level else ''}"><h4>{esc(p['flight'])}</h4>{drawn}
<p class="small">{esc(A)}: {recovery.told(p['baseline'])}. {esc(B)}: {recovery.told(p['candidate'])}. Extra time outside {recovery._seconds(p['extra_outside_s'])}. {links}</p></div>"""
            if mine:
                loud += card
            else:
                quiet += card
        out += f"<h3>{word.capitalize()}, limit {limit:g} m</h3>" + (loud or "<p>No finding on this axis.</p>")
        out += f"<details><summary>Flights that left the limit, with no finding</summary>{quiet}</details>" if quiet else ""
        out += f"<p class='small'>{still} {'flight' if still == 1 else 'flights'} never left the limit in either version, and are not drawn.</p>" if still else ""
    return out


def render(r, sides) -> str:
    body = f"<div class='verdict {r['outcome']}' role='status'><b>{esc(r['outcome'].capitalize())}</b> <span class='small'>exit code {r['exit_code']}</span><p>{MEANING[r['outcome']]}</p></div>"
    if r["same_evidence_twice"]:
        body += "<p><strong>Both inputs are the same recording, so this says nothing about a change.</strong></p>"
    names = {"gate": "Release gate: newly unsafe?", "recovery": "Recovery check: ends worse?", "audit": "Standalone audit: do the samples bear it out?"}
    body += _table(("Check", "Its own answer", "Its own exit code"), [[names[n], *((r["parts"][n]["outcome"], r["parts"][n]["exit_code"]) if n in r["parts"] else ("did not finish", ""))] for n in names])
    body += "<h2>Findings</h2>" if r["findings"] else ""
    for level, title in (("invalid", "Problems with the evidence"), ("regression", "Worse with the candidate"), ("inconclusive", "Gaps in the evidence")):
        rows = [f for f in r["findings"] if f["level"] == level]
        if rows:
            cards = "".join(map(_finding, rows))
            body += f"<h3>{title}</h3>" + (cards if len(rows) <= 12 else f"<details><summary>All {len(rows)}</summary>{cards}</details>")
    if r["outcome"] != "invalid" and r["directions"] and not r["same_evidence_twice"]:
        body += "<h2>What each direction gains and costs</h2><div class='two'>"
        for d in r["directions"]:
            gains, costs = tradeoff(d)
            items = lambda xs: "<ul>" + "".join(f"<li>{esc(x)}</li>" for x in xs) + "</ul>" if xs else "<p>Nothing known.</p>"
            body += f"<div><h3>From {esc(d['from'])} to {esc(d['to'])}</h3><strong>Gains</strong>{items(gains)}<strong>Costs</strong>{items(costs)}</div>"
        both = all(d["regresses"] for d in r["directions"])
        body += "</div>" + ("<p>Both directions make some flight worse, so neither version is simply better. Which cost is acceptable is a decision for people, and this report does not make it.</p>" if both else "")
        n = len(r["parts"]["gate"]["result"]["seeds"])
        body += f"<p class='small'>Intervals resample whole seeds ({n} here){', so they are coarse and probably too narrow' if n < 20 else ''}. A cost that is a new failure or a worse recovery is a regression however large the gains.</p>"
    if r["note"]:
        body += "<h2>Note from whoever ran this</h2><p class='small'>Supplied as text. Nothing here checked it, and it did not affect the outcome.</p><div class='finding'>" + \
            "".join(f"<p style='margin:0 0 10px'>{esc(x)}</p>" for x in r["note"].split("\n\n")) + "</div>"
    if r["outcome"] != "invalid" and sides:
        body += _timelines(r, sides)
    if r["checks"]:
        found = lambda c: c["found"] if isinstance(c["found"], str) else "; ".join(c["found"]) if isinstance(c["found"], list) and all(isinstance(x, str) for x in c["found"]) else json.dumps(c["found"])
        body += "<h2>Do the sources agree?</h2>" + _table(("Check", "Holds", "Found"), [[c["check"], "yes" if c["ok"] else "NO", found(c)] for c in r["checks"]], "checks")
    missing = [f"{s}/traces.json" for s in SIDES if r["inputs"] and f"{s}/traces.json" not in r["inputs"]]
    body += "<h2>Files behind this decision</h2>" + _table(("File", "SHA-256"), [*r["inputs"].items(), *((m, "missing") for m in missing), *((f"saved {k} result", v) for k, v in r["saved_results"].items()),
                                                                                 ("audit program", r["auditor_sha256"] or "missing")])
    body += "<h2>What this does not establish</h2><ul>" + "".join(f"<li>{esc(x)}</li>" for x in r["not_established"]) + "</ul>"
    return document(r["headline"], "Release decision", "The release gate, the recovery check and the standalone audit, on the same files", f"<style>{STYLE}</style>" + body, r)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m deadreckon.bench.decision", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_arguments(p)
    return run(p.parse_args(argv))


def add_arguments(p):
    p.set_defaults(decision_parser=p)
    p.add_argument("baseline", metavar="BASELINE_DIR")
    p.add_argument("candidate", metavar="CANDIDATE_DIR")
    p.add_argument("--out", required=True, metavar="DIR", help="decision.json and decision.html go here")
    p.add_argument("--gate", metavar="FILE", help="a saved comparison.json that must match")
    p.add_argument("--recovery", metavar="FILE", help="a saved recovery.json that must match")
    p.add_argument("--audit", metavar="FILE", help="a saved audit result that must match, down to the hash of every file")
    p.add_argument("--page", metavar="FILE", help="an explorer page for the audit to check as well")
    p.add_argument("--note", metavar="FILE", help="text to show in the report, marked as unchecked")
    p.add_argument("--limit", type=float, default=50.0, help="horizontal limit the evidence must have been judged with, m (default 50)")
    p.add_argument("--limit-vertical", type=float, default=20.0, help="vertical limit, m (default 20)")


def run(a):
    p = a.decision_parser
    if not all(0 < x < 1e9 for x in (a.limit, a.limit_vertical)):
        p.error("a limit must be a positive number of metres")
    out = Path(a.out)
    if out.resolve() in (Path(a.baseline).resolve(), Path(a.candidate).resolve()):
        p.error("--out must not be one of the recordings")
    saved = {k: v for k, v in (("gate", a.gate), ("recovery", a.recovery), ("audit", a.audit)) if v}
    outputs = {(out / f) for f in ("decision.json", "decision.html")}
    if any(f.is_symlink() for f in outputs) or {f.resolve() for f in outputs} & {Path(f).resolve() for f in (*saved.values(), a.page, a.note) if f}:
        p.error("a result would overwrite an input")
    try:
        note = Path(a.note).read_text(encoding="utf-8").strip() if a.note else None
    except (OSError, UnicodeDecodeError) as e:
        p.error(f"cannot read the note: {e}")
    try:
        out.mkdir(parents=True, exist_ok=True)
        for f in outputs:  # an old pass must not outlive a run that fails
            f.unlink(missing_ok=True)
        r, sides = decide(a.baseline, a.candidate, {"across": a.limit, "up": a.limit_vertical}, saved, a.page, note)
        (out / "decision.json").write_text(json.dumps(r, allow_nan=False, indent=1) + "\n", encoding="utf-8")
        (out / "decision.html").write_text(render(r, sides), encoding="utf-8")
    except OSError as e:
        p.error(f"cannot write the report: {e}")
    print(text(r) + f"\n\nReport: {out / 'decision.html'}\nDecision: {r['outcome']} (exit {r['exit_code']})")
    return r["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
