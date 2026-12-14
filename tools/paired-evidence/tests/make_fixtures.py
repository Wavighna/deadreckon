#!/usr/bin/env python3
"""Small synthetic archives for the paired-evidence tests. Every value is invented; none comes from a flight.

    make_fixtures.py --out DIR [--check]

Each fixture is one change to a clean pair. Its expected result is typed by hand from RULES.md beside the change.
"""
import argparse
import hashlib
import io
import json
import statistics
import sys
import zipfile
from pathlib import Path

SKY, DRIFT, JUMP = "open_sky", "drift:accel=0.1,speed=3", "jump:size=300"
ON, OFF, END = 10.0, 40.0, 49.8
OLDER, NEWER = 0, 1
IDENT = ("label", "estimator", "source_sha256", "deadreckon", "python", "numpy", "platform")


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def key(row):
    return "%s#%s" % (row["case"], row["seed"])


def track(route, worst, on, off, shift, step, end):
    """Straight at 2 m/s and 20 m up. During the fault the belief slides sideways at 5 m/s, up to `worst`."""
    out = {"t": [], "p": [], "q": [], "scale": [], "on": on, "off": off}
    t, north = 0.8, str(route) not in ("2", "4")
    while t <= end + 1e-9:
        off_by = min(5 * (t - on), worst) if on <= t <= off else 0.0
        x, y = (2 * t, 0.0) if north else (0.0, 2 * t)
        bx, by = (x, y + off_by) if north else (x + off_by, y)
        out["t"].append(round(t, 1))
        out["p"].append([round(a + b, 1) for a, b in zip((x, y, -20.0), shift)])
        out["q"].append([round(a + b, 1) for a, b in zip((bx, by, -20.0), shift)])
        out["scale"].append(0.5)
        t = round(t + step, 1)
    return out


class World:
    """One pair before it is packed: two recordings and their tracks. Index 0 is the older release."""

    def __init__(self, cases=(SKY, DRIFT), seeds=("1", "2"), repeats=3, versions=("1.0.0", "1.1.0"), product="demo-copter"):
        name = product[0].upper() + product[1:].replace("-", " ")
        self.versions, self.folders = list(versions), ["%s-%s" % (product, v) for v in versions]
        self.recs = [{"format": 1, "kind": "autopilot", "label": "%s %s" % (name, v), "estimator": product,
                      "source_sha256": sha("synthetic build " + f), "params": {}, "deadreckon": "0.1.0",
                      "sim_version": "demo-sim 2.0", "python": "3.12.0", "numpy": "2.0.0", "platform": "SYNTHETIC",
                      "limit_m": 50.0, "limit_vertical_m": 20.0, "cases": list(cases), "seeds": list(seeds),
                      "repeats": repeats, "autopilot_flights": 0, "could_not_fly": 0,
                      "speedup": 20.0, "wall_s": 1.0, "flights": []} for v, f in zip(versions, self.folders)]
        self.tracks = [{}, {}]
        for side in (OLDER, NEWER):
            self.refill(side)

    def refill(self, side):
        rec = self.recs[side]
        rec["flights"], self.tracks[side] = [], {}
        rec["autopilot_flights"] = len(rec["cases"]) * len(rec["seeds"]) * rec["repeats"]
        for case in rec["cases"]:
            for seed in rec["seeds"]:
                self.fly(side, case, seed)

    def fly(self, side, case, seed, votes=None, worst=None, noticed=0, lost=None, repeats=None, on=ON, off=OFF,
            shift=(0, 0, 0), step=1.0, end=END):
        """Write one row, and its track if most repeats breached. Whatever is not given keeps its clean value."""
        rec, sky = self.recs[side], case == SKY
        repeats = repeats or rec["repeats"]
        votes = (0 if sky else repeats) if votes is None else votes
        worst = (0.5 if sky else 300.0 if case == JUMP else (100.0, 90.0)[side]) if worst is None else worst
        noticed = (None if sky else (5.0, 4.0)[side]) if noticed == 0 else noticed
        bad = 2 * votes > repeats
        row = {"case": case, "seed": seed, "replay_sha256": sha("synthetic mission %s#%s" % (case, seed)),
               "repeats": repeats, "status": "flown", "unsafe": bad, "misled": bad, "repeats_unsafe": votes,
               "unsafe_at_s": on + 10.0 if bad else None, "worst_m": worst, "worst_vertical_m": 0.3,
               "worst_after_m": 0.4, "end_m": 0.3,
               "worst_m_of_each": [worst if bad else 60.0] * votes + [40.0 if bad else worst] * (repeats - votes),
               "came_down_at_s": None, "detection": None if sky else "missed" if noticed is None else "detected",
               "latency_s": None if sky else noticed, "noticed_after_s": noticed, "position_lost_after_s": lost,
               "false_alarm": False}
        self.put(side, row)
        self.tracks[side].pop(key(row), None)
        if bad:
            self.tracks[side][key(row)] = track(seed, worst, on, off, shift, step, end)

    def put(self, side, row):
        rows = self.recs[side]["flights"]
        at = [i for i, r in enumerate(rows) if key(r) == key(row)]
        rows[at[0] if at else len(rows):at[0] + 1 if at else len(rows)] = [row]

    def row(self, side, name):
        return next(r for r in self.recs[side]["flights"] if key(r) == name)

    @property
    def pair(self):
        return "-to-".join(self.folders)

    def files(self):
        out = {}
        for folder, rec, tracks in zip(self.folders, self.recs, self.tracks):
            out[folder + "/recording.json"], out[folder + "/replays.json"] = rec, tracks
        out[self.pair + "/comparison.json"] = compare(*self.recs)
        return out


def compare(a, b):
    """What comparison.json must say about two recordings, over the rows both flew."""
    old, new = ({key(r): r for r in rec["flights"]} for rec in (a, b))
    both = [k for k in old if k in new and old[k]["status"] == new[k]["status"] == "flown"]
    split = {k for k in both if any(r["repeats_unsafe"] not in (0, r["repeats"]) for r in (old[k], new[k]))}

    def side(rows):
        return {"unsafe": {"count": sum(r["unsafe"] for r in rows), "flights": len(rows)},
                "median_worst_m": round(statistics.median([r["worst_m"] for r in rows]), 2)}

    def part(keys):
        return {"flights": len(keys),
                "introduced": [k for k in keys if new[k]["unsafe"] and not old[k]["unsafe"] and k not in split],
                "fixed": [k for k in keys if old[k]["unsafe"] and not new[k]["unsafe"] and k not in split],
                "still_unsafe": sum(old[k]["unsafe"] and new[k]["unsafe"] for k in keys),
                "baseline": side([old[k] for k in keys]), "candidate": side([new[k] for k in keys])}

    cases = dict.fromkeys(old[k]["case"] for k in both)
    return {"format": 1, "kind": "autopilot", "sim_version": a["sim_version"], "limit_m": a["limit_m"],
            "baseline": {k: a[k] for k in IDENT}, "candidate": {k: b[k] for k in IDENT}, "seeds": a["seeds"],
            "overall": part(both), "cases": {c: part([k for k in both if old[k]["case"] == c]) for c in cases},
            "uncertain": [k for k in both if old[k]["unsafe"] != new[k]["unsafe"] and k in split],
            "not_flown": [k for k in old if k in new and k not in both],
            "autopilot_flights": [a["autopilot_flights"], b["autopilot_flights"]],
            "repeats": [a["repeats"], b["repeats"]], "params": [a["params"], b["params"]]}


def encode(files):
    return [(n, v if isinstance(v, bytes) else json.dumps(v, separators=(",", ":")).encode()) for n, v in sorted(files.items())]


def pack(members, method=zipfile.ZIP_DEFLATED):
    """A zip whose bytes depend only on its members."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in members:
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.compress_type, info.external_attr, info.create_system = method, 0o644 << 16, 3
            if name in z.NameToInfo:  # the duplicate is the point, so skip zipfile's warning
                del z.NameToInfo[name]
            z.writestr(info, data)
    return out.getvalue()


# Expected results. RULES.md: `because` lists the deciding checks in the order of its table.
def B(*checks):
    return ["blocked", list(checks)]


def L(*checks):
    return ["limited", list(checks)]


S = ["supported", []]
D1, D2, S1, S2, J1, J2 = DRIFT + "#1", DRIFT + "#2", SKY + "#1", SKY + "#2", JUMP + "#1", JUMP + "#2"


def answers(verdict, peak, notice, track):
    return {"verdict": verdict, "peak": peak, "notice": notice, "track": track}


def route(questions=None, **checks):
    return {"checks": checks, "questions": questions or {}}


BOTH_BREACHED = route(answers(S, L("other_flights"), L("other_flights"), S), matched="ok", mission="ok", flown="ok",
                      fault_start="ok", place="ok", window="ok", clock="ok", tracks="ok", position="ok", notice="ok",
                      other_flights="missing", agreement="ok")
NO_BREACH = route(answers(L("window"), L("window", "other_flights"), B("notice"), B("tracks")), matched="ok",
                  mission="ok", flown="ok", fault_start="ok", place="ok", window="missing", clock="missing",
                  tracks="missing", position="ok", notice="missing", other_flights="missing", agreement="ok")
CLEAN_PAIR = dict(recorder="ok", environment="ok", simulator="ok", target="ok", defaults="missing", dates="missing",
                  overrides="ok", limits="ok", repeats="ok", speedup="ok")


def blocked_all(c):
    """A check that blocks all four questions and comes before `tracks` and `notice` in the table."""
    return answers(B(c), B(c), B(c), B(c)), answers(B(c), B(c), B(c, "notice"), B(c, "tracks"))


def limited_all(c):
    """A pair check that limits all four questions."""
    return (answers(L(c), L(c, "other_flights"), L(c, "other_flights"), L(c)),
            answers(L(c, "window"), L(c, "window", "other_flights"), B("notice"), B("tracks")))


def report(pair=None, cause=None, routes=None, against="base"):
    """What differs from the clean fixture named in `against`. Anything not listed must be as it is there."""
    return {"against": against, "pair_checks": pair or {}, "cause": cause, "routes": routes or {}}


def everywhere(check, effect, status="differs", cause=None):
    drift, sky = effect(check)
    return report({check: status}, cause, {k: route(q) for k, q in ((D1, drift), (D2, drift), (S1, sky), (S2, sky))})


def on_route_1(check):
    """A timeline difference in drift#1 also reaches open_sky#1, which borrows drift#1's fault start and place."""
    drift, sky = blocked_all(check)
    return report(routes={D1: route(drift, **{check: "differs"}), S1: route(sky, **{check: "differs"})})


def reject(*codes, why=None):
    return dict({"reject": list(codes)}, **({"why": why} if why else {}))


# Changes.
def header(side, **values):
    return lambda w: w.recs[side].update(values)


def drift1(side=NEWER, **values):
    return lambda w: w.fly(side, DRIFT, "1", **values)


def on_row(side, name, **values):
    return lambda w: w.row(side, name).update(values)


def no_track(w):
    del w.tracks[NEWER][D1]


def both(**values):
    return lambda w: [rec.update(values) for rec in w.recs]


def three():
    return World((SKY, DRIFT, JUMP))


def changed():
    """drift#2 breaches only in the older release. Peaks agree elsewhere, so only the breached sets tell them apart."""
    w = three()
    w.fly(NEWER, DRIFT, "1", worst=100.0)
    w.fly(NEWER, DRIFT, "2", votes=0, worst=30.0)
    return w


def long_tracks(w):
    for side in (OLDER, NEWER):
        w.fly(side, DRIFT, "1", off=160.0, end=179.8, lost=155.0 if side else None)


def not_flown(w):
    r = w.row(NEWER, D1)
    w.put(NEWER, {"case": DRIFT, "seed": "1", "replay_sha256": r["replay_sha256"], "repeats": 1, "status": "not flown",
                  "unsafe": False, "misled": False, "repeats_unsafe": 0})
    del w.tracks[NEWER][D1]
    w.recs[NEWER]["could_not_fly"] = 2


def extend(side, **lists):
    def change(w):
        w.recs[side].update(lists)
        w.refill(side)
    return change


def exchange(*fields):
    """Exchange header fields between the two recordings, after comparison.json was written."""
    def change(f):
        a, b = f[w0.folders[0] + "/recording.json"], f[w0.folders[1] + "/recording.json"]
        for k in fields:
            a[k], b[k] = b[k], a[k]
    return change


def exchange_files(*names):
    def change(f):
        for n in names:
            a, b = ("%s/%s.json" % (x, n) for x in w0.folders)
            f[a], f[b] = f[b], f[a]
    return change


def chain(*changes):
    return lambda x: [c(x) for c in changes]


def flip(d):
    d["baseline"], d["candidate"] = d["candidate"], d["baseline"]


def flip_counts(f):
    c = f[CMP]
    for part in [c["overall"], *c["cases"].values()]:
        flip(part)


w0 = World()
CMP, REC0, REC1 = w0.pair + "/comparison.json", w0.folders[0] + "/recording.json", w0.folders[1] + "/recording.json"
REP1 = w0.folders[1] + "/replays.json"


def rename(old, new):
    """Rename a folder, or part of its name, in every member path."""
    def change(f):
        for n in list(f):
            f[n.replace(old, new)] = f.pop(n)
    return change


def drop(path):
    return lambda f: f.pop(path)


def spell(case=DRIFT, seed=None, to=None):
    """Spell one scenario or route another way in the newer release only: header, rows and tracks."""
    def change(w):
        rec, tracks = w.recs[NEWER], w.tracks[NEWER]
        field, old = ("seeds", seed) if seed else ("cases", case)
        rec[field] = [to if x == old else x for x in rec[field]]
        for r in rec["flights"]:
            was, name = key(r), "seed" if seed else "case"
            r[name] = to if r[name] == old else r[name]
            if was in tracks:
                tracks[key(r)] = tracks.pop(was)
    return change


def third_release(paired):
    """Add release 1.2.0, alone or in a second pair that uses 1.1.0 again."""
    def change(f):
        more = World(versions=("1.1.0", "1.2.0"))
        extra = more.files()
        f.update({n: v for n, v in extra.items() if n.startswith(more.folders[1] + "/")})
        if paired:
            name = more.pair + "/comparison.json"
            f[name] = compare(f[REC1], more.recs[1])
    return change


def second_pair_bad(f):
    f.update(World(product="demo-plane").files())
    f[REC1]["label"] = "Demo copter 9.9.9"


def two_products(f):
    f.clear()
    w = World()
    plane = World(product="demo-plane")
    w.folders[1], w.recs[1] = plane.folders[1], plane.recs[1]
    f.update(w.files())


def splits_twice(f):
    f.clear()
    a = World(product="demo", versions=("1", "3"))
    b = World(product="demo", versions=("1", "3"))
    b.folders = ["demo-1-to-demo-2", "demo-2-to-demo-3"]
    for i, name in enumerate(b.folders):
        b.recs[i].update(label=name.replace("-", " "), source_sha256=sha(name))
    f.update({n: v for n, v in b.files().items() if "comparison" not in n})
    f.update(a.files())
    f["demo-1-to-demo-2-to-demo-3/comparison.json"] = f.pop(a.pair + "/comparison.json")


def text(path, old, new):
    """Edit one member's encoded text."""
    def change(members):
        assert any(n == path and old in d for n, d in members), path
        return [(n, d.replace(old, new, 1) if n == path else d) for n, d in members]
    return change


def repeat_track(members):
    """Write newer drift#1 twice under one JSON key."""
    data = dict(members)[REP1]
    name = json.dumps(D1).encode() + b":"
    first = data[data.index(name):data.index(json.dumps(D2).encode())]
    return [(n, b"{" + first + d[1:] if n == REP1 else d) for n, d in members]


def damage(blob):
    """Flip one stored byte, so the member no longer matches its checksum."""
    at = blob.index(b"SYNTHETIC")
    return blob[:at] + b"X" + blob[at + 1:]


def encrypt(blob):
    """Set the encrypted bit in every header. The content is untouched."""
    out = bytearray(blob)
    for mark, at in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        i = blob.find(mark)
        while i >= 0:
            out[i + at] |= 1
            i = blob.find(mark, i + 4)
    return bytes(out)


FIXTURES = []


def fixture(name, group, changed, expect, start=World, before=None, after=None, raw=None, blob=None):
    FIXTURES.append(dict(name=name, group=group, changed=changed, expect=expect, start=start, before=before, after=after,
                         raw=raw, blob=blob))


# --- clean ---
fixture("base", "clean", "Nothing: two releases, two scenarios, two routes, three repeats, all settings equal.",
        report(CLEAN_PAIR, B("defaults"), {D1: BOTH_BREACHED, D2: BOTH_BREACHED, S1: NO_BREACH, S2: NO_BREACH}, None))
fixture("three", "clean", "Nothing, but with a third scenario, so each route has two tracks.",
        report(CLEAN_PAIR, B("defaults"), {D1: BOTH_BREACHED, D2: BOTH_BREACHED, J1: BOTH_BREACHED, J2: BOTH_BREACHED,
                                           S1: NO_BREACH, S2: NO_BREACH}, None), three)

# --- mismatched metadata: reported, never rejected ---
M = "metadata"
fixture("recorder", M, "The newer release was recorded with deadreckon 0.2.0.", everywhere("recorder", blocked_all),
        before=header(NEWER, deadreckon="0.2.0"))
fixture("python", M, "The newer release was recorded with another Python.", everywhere("environment", limited_all),
        before=header(NEWER, python="3.11.9"))
fixture("platform", M, "The newer release was recorded on another platform.", everywhere("environment", limited_all),
        before=header(NEWER, platform="SYNTHETIC-2"))
fixture("simulator-version", M, "The newer release was flown in demo-sim 2.1.",
        everywhere("simulator", blocked_all, cause=B("simulator", "defaults")), before=header(NEWER, sim_version="demo-sim 2.1"))
fixture("simulator-unversioned", M, "Both releases name their simulator without a version.",
        report({"simulator": "missing"}, B("simulator", "defaults")), before=both(sim_version="demo-sim's own"))
fixture("target", M, "The newer release was built for another target.", everywhere("target", blocked_all),
        before=header(NEWER, estimator="demo-quad"))
fixture("target-own-version", M, "The older target name holds the older version, which is not a difference.", report(),
        before=header(OLDER, estimator="demo-1.0.0-copter"))
fixture("overrides", M, "The newer release was flown with one setting overridden.",
        everywhere("overrides", blocked_all, cause=B("defaults", "overrides")), before=header(NEWER, params={"DEMO_GAIN": 2.0}))
fixture("limits", M, "The newer release was judged against a 40 m limit.",
        report({"limits": "differs"}, routes={k: route({"verdict": B("limits")}) for k in (D1, D2, S1, S2)}),
        before=header(NEWER, limit_m=40.0))
fixture("repeats", M, "The newer release flew each row five times.",
        report({"repeats": "differs"}, routes={
            **{k: route({"verdict": B("repeats"), "peak": L("repeats", "other_flights")}) for k in (D1, D2)},
            **{k: route({"verdict": B("repeats"), "peak": L("repeats", "window", "other_flights")}) for k in (S1, S2)}}),
        before=extend(NEWER, repeats=5))
fixture("one-repeat", M, "Both releases flew each row once, so no repeat is left out.",
        report(routes={**{k: route({"peak": S, "notice": S}, other_flights="ok") for k in (D1, D2)},
                       **{k: route({"peak": L("window")}, other_flights="ok") for k in (S1, S2)}}),
        start=lambda: World(repeats=1))
fixture("speedup", M, "The newer release was simulated at half the speed.", everywhere("speedup", limited_all),
        before=header(NEWER, speedup=10.0))
fixture("mission", M, "The newer release flew another mission in drift#1.",
        report(routes={D1: route(blocked_all("mission")[0], mission="differs")}),
        before=on_row(NEWER, D1, replay_sha256=sha("another synthetic mission")))

T = "timeline"
fixture("fault-late", T, "The fault starts and ends 3 s later in newer drift#1.", on_route_1("fault_start"),
        before=drift1(on=13.0, off=43.0))
fixture("place-across", T, "Newer drift#1 is 60 m to the side.", on_route_1("place"), before=drift1(shift=(0, 60, 0)))
fixture("place-height", T, "Newer drift#1 is 25 m higher.", on_route_1("place"), before=drift1(shift=(0, 0, -25)))
fixture("window-short", T, "The fault in newer drift#1 ends 10 s early. Every repeat still breached on both sides.",
        report(routes={D1: route({"peak": B("window"), "track": L("window")}, window="differs")}), before=drift1(off=30.0))
fixture("window-short-split", T, "The fault in newer drift#1 ends 10 s early, and one of its repeats did not breach.",
        report(routes={D1: route({"verdict": B("window", "agreement"), "peak": B("window"), "track": L("window")},
                                 window="differs", agreement="differs")}), before=drift1(off=30.0, votes=2))
fixture("clock-step", T, "Newer drift#1 is sampled every 2 s.",
        report(routes={D1: route({"track": B("clock")}, clock="differs")}), before=drift1(step=2.0))

C = "channels"
NO_TRACK = dict(window="missing", clock="missing", tracks="missing")
fixture("track-missing", C, "Newer drift#1 has no track, but another scenario has one on that route.",
        report(routes={D1: route({"peak": L("window", "other_flights"), "track": B("tracks")}, **NO_TRACK)}, against="three"),
        three, no_track)
fixture("route-without-track", C, "The newer release has no track at all on route 1.",
        report(routes={
            D1: route(answers(L("fault_start", "place"), L("fault_start", "place", "window", "other_flights"),
                              L("fault_start", "place", "other_flights"), B("tracks")),
                      fault_start="missing", place="missing", **NO_TRACK),
            S1: route({"verdict": L("fault_start", "place", "window"),
                       "peak": L("fault_start", "place", "window", "other_flights")}, fault_start="missing", place="missing")}),
        before=no_track)
fixture("lost-in-window", C, "Newer drift#1 lost its position 100 s after the fault started, after the fault had ended.",
        report(routes={D1: route({"peak": B("position"), "track": L("position")}, position="missing")}),
        before=drift1(lost=100.0))
fixture("lost-after-window", C, "Newer drift#1 lost its position 155 s after the fault started.", report(), before=long_tracks)
fixture("lost-verdict-changed", C, "drift#2 breaches only in the older release, and the newer one lost its position there.",
        report(routes={D2: route({"verdict": B("position"), "peak": B("position"), "track": B("tracks")},
                                 position="missing", **NO_TRACK)}, against="three"),
        changed, lambda w: w.fly(NEWER, DRIFT, "2", votes=0, worst=30.0, lost=20.0))
fixture("notice-missing", C, "Newer drift#1 never noticed the fault.",
        report(routes={D1: route({"notice": B("notice")}, notice="missing")}), before=drift1(noticed=None))
fixture("split", C, "One of three repeats of newer drift#1 did not breach.",
        report(routes={D1: route({"verdict": B("agreement")}, agreement="differs")}), before=drift1(votes=2))
fixture("split-flips", C, "Only one of three repeats of newer drift#1 breached, so the majority changed.",
        report(routes={D1: route({"verdict": B("agreement"), "peak": L("window", "other_flights"), "track": B("tracks")},
                                 agreement="differs", **NO_TRACK)}, against="three"),
        three, drift1(votes=1, worst=30.0))
fixture("verdict-changed", C, "drift#2 breaches in every older repeat and in no newer one.",
        report(routes={D2: route({"verdict": L("window"), "peak": L("window", "other_flights"), "track": B("tracks")},
                                 **NO_TRACK)}, against="three"), changed)
fixture("not-flown", C, "Newer drift#1 could not be flown, so its row holds only what the recorder writes then.",
        dict(report(routes={D1: route(answers(B("flown"), B("flown"), B("flown", "notice"), B("flown", "tracks")),
                                      flown="missing", notice="missing", **NO_TRACK)}, against="three"),
             at_least=[D1], why="RULES.md does not say what the position check gives for a row that was never flown, so "
                                "for this route only the listed checks and reasons are required."),
        three, not_flown)
fixture("part-flown", C, "Only two of the three repeats of newer drift#1 were flown.",
        report(routes={D1: route(blocked_all("flown")[0], flown="missing")}), before=chain(drift1(repeats=2), header(NEWER, could_not_fly=1)))
ALONE = route(answers(B("matched"), B("matched"), B("matched"), B("matched")), matched="missing")
fixture("extra-scenario", C, "Only the newer release has the jump scenario.", report(routes={J1: ALONE, J2: ALONE}),
        before=extend(NEWER, cases=[SKY, DRIFT, JUMP]))
fixture("extra-route", C, "Only the older release has route 3.", report(routes={SKY + "#3": ALONE, DRIFT + "#3": ALONE}),
        before=extend(OLDER, seeds=["1", "2", "3"]))

# --- swapped releases ---
X, SWAP = "swapped", reject("swapped")
fixture("swapped-pair-folder", X, "The pair folder is named newer-to-older.", SWAP,
        after=rename(w0.pair, "-to-".join(reversed(w0.folders))))
fixture("swapped-recordings", X, "Each folder holds the other release's recording and tracks.", SWAP,
        after=exchange_files("recording", "replays"))
fixture("swapped-labels", X, "Only the two labels are exchanged.", SWAP, after=exchange("label"))
fixture("swapped-hashes", X, "Only the two binary hashes are exchanged.", SWAP, after=exchange("source_sha256"))
fixture("swapped-comparison", X, "comparison.json has its two sides exchanged throughout.", SWAP,
        after=chain(flip_counts, lambda f: flip(f[CMP])))
fixture("swapped-comparison-names", X, "comparison.json names the two builds the wrong way round.", SWAP,
        after=lambda f: flip(f[CMP]))
fixture("swapped-comparison-counts", X, "comparison.json gives each release the other's counts and medians.", SWAP,
        after=flip_counts)
fixture("swapped-rows-and-tracks", X, "Rows and tracks are exchanged under intact headers. Only the medians show it.", SWAP,
        after=chain(exchange("flights"), exchange_files("replays")))
fixture("swapped-rows", X, "Rows are exchanged under intact headers, tracks are not.", SWAP, changed, after=exchange("flights"))
fixture("swapped-tracks", X, "Tracks are exchanged where the two releases breached different rows.", SWAP, changed,
        after=exchange_files("replays"))

# --- ambiguous keys ---
A, KEY = "ambiguous", reject("ambiguous-key")
fixture("duplicate-member", A, "The newer recording is in the zip twice.", KEY,
        raw=lambda m: m + [x for x in m if x[0] == REC1])
fixture("member-case", A, "A second member differs from the newer recording only in case.", KEY,
        after=lambda f: f.update({REC1.replace("recording", "Recording"): f[REC1]}))
fixture("repeated-json-key", A, "The newer recording states its repeats twice.", KEY,
        raw=text(REC1, b'"repeats":3,', b'"repeats":3,"repeats":3,'))
fixture("repeated-track-key", A, "The newer tracks hold drift#1 twice.", KEY, raw=repeat_track)
fixture("duplicate-row", A, "The newer release has the row drift#1 twice.", KEY,
        after=lambda f: f[REC1]["flights"].append(dict(f[REC1]["flights"][2])))
fixture("repeated-route", A, "The newer header lists route 2 twice.", KEY, after=lambda f: f[REC1].update(seeds=["1", "2", "2"]))
fixture("repeated-scenario", A, "The newer header lists the drift scenario twice.", KEY,
        after=lambda f: f[REC1].update(cases=[SKY, DRIFT, DRIFT]))
for name, how, to in (("route-leading-zero", "01", "01"), ("route-space", "' 1'", " 1"), ("route-number", "a number", 1)):
    fixture(name, A, "The newer release writes route 1 as %s." % how, KEY, before=spell(seed="1", to=to))
for name, how in (("scenario-order", "drift:speed=3,accel=0.1"), ("scenario-trailing-zero", "drift:accel=0.10,speed=3"),
                  ("scenario-capital", "Drift:accel=0.1,speed=3"), ("scenario-space", "drift:accel=0.1, speed=3")):
    fixture(name, A, "The newer release writes the drift scenario as '%s'." % how, KEY, before=spell(to=how))
fixture("shared-recording", A, "Release 1.1.0 is in two pairs.", KEY, after=third_release(True))
fixture("pair-splits-twice", A, "The folder demo-1-to-demo-2-to-demo-3 splits into two recorded releases in two ways.",
        reject("ambiguous-key", "identity", "archive",
               why="It needs versions without a dot. RULES.md does not say whether '1' is a dotted number, nor which code a "
                   "folder that is not in plain form gets."), after=splits_twice)

# --- identity ---
I, WHO = "identity", reject("identity")
fixture("label-elsewhere", I, "The newer label names a release that is not in the archive.", WHO,
        after=lambda f: f[REC1].update(label="Demo copter 9.9.9"))
fixture("two-products", I, "The pair joins a copter and a plane.", WHO, after=two_products)
fixture("release-not-recorded", I, "The pair names release 1.2.0, which has no recording.", WHO,
        after=rename(w0.pair, w0.folders[0] + "-to-demo-copter-1.2.0"))
fixture("unpaired-recording", I, "Release 1.2.0 is recorded but in no pair.", WHO, after=third_release(False))
fixture("one-binary", I, "Both releases have the same binary hash.", WHO, before=both(source_sha256=sha("one build")))
fixture("comparison-other-build", I, "comparison.json gives the newer release a hash that neither recording has.", WHO,
        after=lambda f: f[CMP]["candidate"].update(source_sha256=sha("a third build")))
fixture("no-recording-file", I, "The newer folder has no recording.json.", WHO, after=drop(REC1))
fixture("no-replays-file", I, "The newer folder has no replays.json.", WHO, after=drop(REP1))
fixture("no-comparison-file", I, "The pair has no comparison.json.", WHO, after=drop(CMP))
fixture("one-bad-pair", I, "One of two pairs has a wrong label, and the other is clean.", WHO, after=second_pair_bad)

# --- inconsistent ---
N, ODD = "inconsistent", reject("inconsistent")
fixture("row-missing", N, "The newer release lacks the row open_sky#2 that its header promises.", ODD,
        before=lambda w: w.recs[NEWER]["flights"].pop(1))
fixture("majority-wrong", N, "Newer drift#1 is marked breached with one breach in three repeats.", ODD,
        after=lambda f: f[REC1]["flights"][2].update(repeats_unsafe=1))
fixture("comparison-count", N, "comparison.json counts one breached newer row where there are two.", ODD,
        after=lambda f: f[CMP]["overall"]["candidate"]["unsafe"].update(count=1))
fixture("comparison-still-unsafe", N, "comparison.json counts one row still breached where there are two.", ODD,
        after=lambda f: f[CMP]["overall"].update(still_unsafe=1))
fixture("comparison-uncertain", N, "comparison.json lists drift#1 as uncertain though its majority did not change.", ODD,
        after=lambda f: f[CMP].update(uncertain=[D1]))
fixture("track-without-breach", N, "The newer release has a track for open_sky#1, which did not breach.", ODD,
        after=lambda f: f[REP1].update({S1: f[REP1][D1]}))
fixture("track-too-large", N, "The newer drift#1 track strays 10 m further than its row says.", ODD,
        before=on_row(NEWER, D1, worst_m=80.0, worst_m_of_each=[80.0] * 3))

# --- format ---
F, FORM = "format", reject("format")
fixture("format-2", F, "The newer recording says format 2.", FORM, after=lambda f: f[REC1].update(format=2))
fixture("other-kind", F, "The newer recording is not of an autopilot.", FORM, after=lambda f: f[REC1].update(kind="filter"))
fixture("no-position-field", F, "The newer rows do not say whether the position was lost, as in older recordings.", FORM,
        after=lambda f: [r.pop("position_lost_after_s") for r in f[REC1]["flights"]])
fixture("number-as-text", F, "The newer drift#1 peak is text.", FORM,
        after=lambda f: f[REC1]["flights"][2].update(worst_m="90.0"))

# --- archive ---
Z, BAD = "archive", reject("archive")
fixture("not-a-zip", Z, "The file is plain text.", BAD, blob=lambda b: b"This is not a zip.\n")
fixture("damaged", Z, "One byte of a member is changed, so its checksum is wrong.", BAD, blob=damage)
fixture("encrypted", Z, "Every member is marked as encrypted.", BAD, blob=encrypt)
fixture("unexpected-member", Z, "The zip also holds a text file.", BAD, after=lambda f: f.update({"notes.txt": b"synthetic\n"}))
fixture("not-a-number", Z, "The newer wall time is NaN.", BAD, raw=text(REC1, b'"wall_s":1.0', b'"wall_s":NaN'))
fixture("too-large-a-number", Z, "The newer wall time is 1e999, which reads as infinity.", BAD,
        raw=text(REC1, b'"wall_s":1.0', b'"wall_s":1e999'))
fixture("not-utf8", Z, "The newer platform holds a byte that is not UTF-8.", BAD, raw=text(REC1, b"SYNTHETIC", b"SYNTH\xffTIC"))


def world(f):
    w = f["start"]()
    if f["before"]:
        f["before"](w)
    return w


def build(f):
    files = json.loads(json.dumps(world(f).files()))  # a copy, so that no two members share an object
    if f["after"]:
        f["after"](files)
    members = encode(files)
    if f["raw"]:
        members = f["raw"](members)
    if f["blob"]:  # stored, so the edited bytes do not depend on the zlib build
        return f["blob"](pack(members, zipfile.ZIP_STORED))
    return pack(members)


def outputs():
    rows = [json.dumps(dict(file=f["name"] + ".zip", name=f["name"], group=f["group"], changed=f["changed"],
                            expect=f["expect"])) for f in FIXTURES]
    note = "Synthetic. A reported fixture lists only what differs from the fixture named in 'against'."
    out = {f["name"] + ".zip": build(f) for f in FIXTURES}
    assert len(out) == len(FIXTURES), "two fixtures share a name"
    out["index.json"] = ('{"format": 1, "note": %s, "fixtures": [\n%s\n]}\n' % (json.dumps(note), ",\n".join(rows))).encode()
    return out


def same(a, b):
    """Equal bytes, or equal members where another zlib build compressed them differently."""
    if a == b:
        return True
    try:
        x, y = (zipfile.ZipFile(io.BytesIO(d)) for d in (a, b))
        return [(i.filename, i.date_time, x.read(i)) for i in x.infolist()] == \
               [(i.filename, i.date_time, y.read(i)) for i in y.infolist()]
    except Exception:
        return False


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build the synthetic fixtures, or check the ones on disk.")
    ap.add_argument("--check", action="store_true", help="compare with the files on disk and write nothing")
    ap.add_argument("--out", required=True, type=Path, help="dedicated fixture directory")
    args = ap.parse_args(argv)
    want = outputs()
    if args.check:
        wrong = [n for n, data in want.items() if not (args.out / n).is_file()
                 or not same(data, (args.out / n).read_bytes())]
        print(f"{len(want)} files, {len(wrong)} differ", *wrong)
        return int(bool(wrong))
    args.out.mkdir(parents=True, exist_ok=True)
    if any(args.out.iterdir()):
        ap.error("--out must be empty to generate fixtures")
    for name, data in want.items():
        with (args.out / name).open("xb") as stream:
            stream.write(data)
    print(f"{len(want)} files written")
    return 0


if __name__ == "__main__":
    sys.exit(main())
