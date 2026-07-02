#!/usr/bin/env python3
"""Damage copies of the saved bundle on purpose, audit each, and write what was caught and what was not.

    python3 altered.py [--pairs DIR] [--page PAGE.html] [--out altered-results.md]

The originals are only read. Each copy lives in a temporary folder that is removed afterwards.
"""
import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

import audit

HERE = Path(__file__).resolve().parent
PAIRS, PAGE = HERE.parent / "release-explorer-pairs", HERE.parent / "release-explorer-sample.html"
SIDES = {"baseline": "Ungated", "candidate": "FilterpyEKF"}
LIMITS = {"across": 50.0, "up": 20.0}
NEW = ("jump:size=300#200001", "jump:size=300#200002", "jump:size=300#200005")


class Copy:
    """A bundle that can be altered. `rebind` updates the traces' record of which recording they belong to, as a careful forger would."""

    def __init__(self, root, pairs=PAIRS, page=PAGE, kind="traced"):
        self.root = Path(root)
        for role, folder in SIDES.items():
            shutil.copytree(Path(pairs) / kind / folder, self.root / role)
        shutil.copy(page, self.root / "page.html")

    def digest(self):
        return [hashlib.sha256(f.read_bytes()).hexdigest() if f.is_file() else "" for f in sorted(self.root.rglob("*"))]

    def edit(self, role, file, change):
        path = self.root / role / (file + ".json")
        x = json.loads(path.read_text())
        change(x)
        path.write_text(json.dumps(x))

    def rebind(self, role):
        digest = hashlib.sha256((self.root / role / "recording.json").read_bytes()).hexdigest()
        self.edit(role, "traces", lambda x: x.update(recording_sha256=digest))

    def flight(self, role, key, **fields):
        def change(x):
            next(r for r in x["flights"] if f"{r['case']}#{r['seed']}" == key).update(fields)
        self.edit(role, "recording", change)

    def trace(self, role, key, change):
        self.edit(role, "traces", lambda x: change(x["flights"][key]))

    def page(self, old, new):
        path = self.root / "page.html"
        text = path.read_text()
        assert old in text
        path.write_text(text.replace(old, new, 1))

    def page_data(self, change):
        path = self.root / "page.html"
        text = path.read_text()
        m = re.search(r'id="evidence">(.*?)</script>', text, re.S)
        x = json.loads(m.group(1))
        change(x)
        path.write_text(text[:m.start(1)] + json.dumps(x, separators=(",", ":")).replace("<", "\\u003c") + text[m.end(1):])

    def audit(self, page=False, same_as=None):
        return audit.audit(self.root / "baseline", self.root / "candidate", LIMITS, self.root / "page.html" if page else None, same_as)


def nothing(c):
    pass


def missing_epochs(*keys):
    def change(c):
        for k in keys:
            c.trace("candidate", k, lambda s: s["up"].__setitem__(slice(1500, 2050), [None] * 550))
    return change


def dropped_sample(c):
    c.trace("candidate", NEW[0], lambda s: s["up"].pop(1700))


def dropped_epoch_everywhere(c):
    def change(x):
        x["samples"] -= 1
        for s in x["flights"].values():
            for y in ("across", "up", "across_bound", "up_bound"):
                s[y].pop(1700)
    for role in SIDES:
        c.edit(role, "traces", change)


def swap(key, i, j):
    def change(s):
        for y in ("across", "up", "across_bound", "up_bound"):
            s[y][i], s[y][j] = s[y][j], s[y][i]
    return lambda c: c.trace("candidate", key, change)


def shuffled_replay(c):
    def change(x):
        t = x[NEW[0]]["t"]
        t[100], t[101] = t[101], t[100]
    c.edit("candidate", "replays", change)


def other_measurements(c):
    c.flight("candidate", NEW[0], replay_sha256="0" * 64)
    c.rebind("candidate")


def exchanged_traces(c):
    def change(x):
        f = x["flights"]
        f[NEW[0]], f[NEW[1]] = f[NEW[1]], f[NEW[0]]
    c.edit("candidate", "traces", change)


def missing_claims(c):
    for role in SIDES:
        c.edit(role, "traces", lambda x: [s.pop("up_bound") for s in x["flights"].values()])


def changed_verdict(rebind):
    def change(c):
        c.flight("candidate", NEW[0], unsafe_vertical=False, unsafe_vertical_at_s=None)
        if rebind:
            c.rebind("candidate")
    return change


def changed_time(c):
    c.flight("candidate", NEW[0], unsafe_vertical_at_s=330.2)
    c.rebind("candidate")


def changed_confidence(c):
    c.flight("candidate", "altitude:speed=0.5#200000", misled_vertical=False)
    c.rebind("candidate")


def not_a_number(c):
    path = c.root / "candidate" / "traces.json"
    path.write_text(re.sub(r'"up":\s*\[[0-9.]+', '"up":[NaN', path.read_text(), count=1))


def no_traces(c):
    for role in SIDES:
        (c.root / role / "traces.json").unlink()


def page_table(c):
    c.page("<span class='tag new'>New failure</span>", "<span class='tag safe'>Safe in both</span>")


def page_events(c):
    c.page_data(lambda d: d["pairs"][13]["sides"][1]["events"]["up"].update(recovery=335.0))


def consistent_forgery(c):
    """Hides one new failure in every file of the bundle at once, page aside. Nothing in the bundle can show this."""
    tame = lambda v: min(v, 19.9)

    def replay(x):
        s = x[NEW[2]]
        for p, q in zip(s["p"], s["q"]):
            q[2] = round(p[2] + max(-19.9, min(19.9, q[2] - p[2])), 1)
    c.trace("candidate", NEW[2], lambda s: s.update(up=[tame(v) for v in s["up"]]))
    c.edit("candidate", "replays", replay)
    c.flight("candidate", NEW[2], unsafe_vertical=False, unsafe_vertical_at_s=None, worst_vertical_m=19.9, unsafe_either=False)
    c.rebind("candidate")


# What was altered, how, and the outcomes expected: the bundle alone, with the page, and the bundle with --same-as an audit of the original.
CASES = [
    ("Nothing", nothing, "regression", "regression", "regression"),
    ("Missing epochs across one new failure", missing_epochs(NEW[0]), "regression", "contradicted", "contradicted"),
    ("Missing epochs across all three new failures", missing_epochs(*NEW), "unknown", "contradicted", "contradicted"),
    ("One sample dropped from one series", dropped_sample, "invalid", "invalid", "invalid"),
    ("One epoch dropped everywhere and the count adjusted", dropped_epoch_everywhere, "invalid", "invalid", "invalid"),
    ("Two samples swapped, in a flight that has a replay", swap(NEW[0], 1604, 1704), "contradicted", "contradicted", "contradicted"),
    ("Two samples swapped, in a flight that has no replay", swap("open_sky#200000", 101, 901), "regression", "contradicted", "contradicted"),
    ("Two replay times swapped", shuffled_replay, "invalid", "invalid", "invalid"),
    ("A pair whose versions had different measurements", other_measurements, "invalid", "invalid", "invalid"),
    ("The traces of two seeds exchanged", exchanged_traces, "invalid", "invalid", "invalid"),
    ("The claimed vertical bounds removed", missing_claims, "regression", "contradicted", "contradicted"),
    ("A recorded verdict changed from unsafe to safe", changed_verdict(False), "contradicted", "contradicted", "contradicted"),
    ("The same, with the trace file's link repaired", changed_verdict(True), "contradicted", "contradicted", "contradicted"),
    ("A recorded breach moved by one sample", changed_time, "contradicted", "contradicted", "contradicted"),
    ("A recorded overconfidence verdict changed", changed_confidence, "contradicted", "contradicted", "contradicted"),
    ("A sample that is not a number", not_a_number, "invalid", "invalid", "invalid"),
    ("Both trace files removed", no_traces, "unknown", "contradicted", "contradicted"),
    ("A verdict changed in the page's visible table only", page_table, "regression", "contradicted", "regression"),
    ("A recovery time changed in the page's data only", page_events, "regression", "contradicted", "regression"),
    ("One new failure hidden consistently in every bundle file", consistent_forgery, "regression", "contradicted", "contradicted"),
]


def run(change, pairs=PAIRS, page=PAGE, original=None):
    """The three results for one alteration: bundle alone, with the page, and bundle with --same-as."""
    with tempfile.TemporaryDirectory() as t:
        c = Copy(Path(t) / "c", pairs, page)
        before = c.digest()
        change(c)
        assert (c.digest() == before) == (change is nothing), "the alteration did not change anything"
        return c.audit(), c.audit(page=True), c.audit(same_as=original)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--pairs", default=PAIRS)
    p.add_argument("--page", default=PAGE)
    p.add_argument("--out", default=HERE / "altered-results.md")
    a = p.parse_args()
    lines = ["# Deliberately altered copies", "", "Written by `altered.py`. Each row alters a fresh copy of the saved bundle and audits it three ways.",
             "\"regression\" is the true answer for the untouched bundle, so on an altered copy it means the change was not flagged.", "",
             "| Altered | Bundle alone | With the page | Bundle with `--same-as` | First thing reported |", "|---|---|---|---|---|"]
    bad = 0
    with tempfile.TemporaryDirectory() as t:
        c = Copy(Path(t) / "c", a.pairs, a.page)
        original = Path(t) / "original.json"
        original.write_text(json.dumps(c.audit()))
        for title, change, *want in CASES:
            got = run(change, a.pairs, a.page, original)
            outcomes = [r["outcome"] for r in got]
            bad += outcomes != want
            first = next((r.get("reason") or (r["claims"]["contradicted"] or [""])[0] for r in got if r["outcome"] in ("invalid", "contradicted")), "")
            if not first and got[0]["unknown"]:
                first = got[0]["unknown"][0]
            lines.append(f"| {title} | " + " | ".join(f"{o} ({audit.EXIT[o]})" for o in outcomes) + f" | {audit.safe(first)} |")
            print(("as expected " if outcomes == want else f"EXPECTED {want} ") + title + ": " + ", ".join(outcomes))
    lines += ["", "What the bundle alone does not flag:", "",
              "- Missing epochs or claims are not an error. The affected flight is reported as unknown, never as safe; the outcome stays \"regression\" while another new failure is certain.",
              "- Samples swapped in a flight that passed. That flight has no replay, so nothing in the bundle covers it a second time.",
              "- Changes to the page, unless the page is given.",
              "- One new failure hidden consistently in every file. The count falls from three to two. Only the page or `--same-as` shows it."]
    Path(a.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
