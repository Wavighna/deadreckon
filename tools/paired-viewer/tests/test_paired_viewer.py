"""What the viewer says about the real archive, checked against an independent recount and the raw rows.

    python3 -I -S -B tests/test_paired_viewer.py

The archive is DEADRECKON_SITL_ARCHIVE, or docs/data/sitl-releases.zip in the current or an enclosing checkout.
Altered archives are in test_edge_cases.py. Temporary files are made inside this folder and removed.
"""
import base64
import hashlib
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")
spec = importlib.util.spec_from_file_location("paired_viewer", str(ROOT / "paired_viewer.py"))
pv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pv)
try:
    ARCHIVE = pv.find_archive()
except FileNotFoundError as e:
    sys.exit(f"These tests need the archived recordings. {e}")

TRACKS = {}
MODEL = pv.load(ARCHIVE, _tracks=TRACKS)
PAGE = pv.render(MODEL, TRACKS)
with zipfile.ZipFile(ARCHIVE) as z:
    RAW = {n: json.loads(z.read(n)) for n in z.namelist()}
SIDES = [(p, r, s, r[s]) for p in MODEL["pairs"] for r in p["rows"] for s in ("older", "newer")]


def raw_row(pair, row, side):
    return next(r for r in RAW[pair[side] + "/recording.json"]["flights"] if f"{r['case']}#{r['seed']}" == row["key"])


class Counts(unittest.TestCase):
    """validation/independent_counts.json was written by a separate worker that never saw this tool."""
    other = json.loads((ROOT / "validation/independent_counts.json").read_text(encoding="utf-8"))

    def test_builds(self):
        self.assertEqual(self.other["archive_sha256"], MODEL["archive"]["sha256"])
        self.assertEqual((960, 960), (self.other["flights"], MODEL["totals"]["flights"]))
        self.assertEqual(set(self.other["builds"]), set(MODEL["builds"]))
        for name, counts in self.other["builds"].items():
            self.assertEqual(counts, {k: MODEL["builds"][name][k] for k in counts}, name)

    def test_split_votes(self):
        mine = [{"build": p[s], "case": r["scenario"], "route": r["route"], "breaches": x["breaches"], "repeats": x["flights"]}
                for p, r, s, x in SIDES if x["outcome"] == "split"]
        order = lambda x: (x["build"], x["case"], x["route"])
        self.assertEqual(sorted(self.other["split_votes"], key=order), sorted(mine, key=order))
        self.assertEqual(6, len(mine))

    def test_pairs(self):
        for p in MODEL["pairs"]:
            theirs = self.other["pairs"][p["folder"]]
            self.assertEqual(theirs, {k: p[k] if k == "matched" else sorted(p[k]) for k in theirs}, p["folder"])

    def test_position_losses(self):
        mine = [{"build": p[s], "case": r["scenario"], "route": r["route"], "after_s": x["representative"]["position"]["first_loss_after_s"]}
                for p, r, s, x in SIDES if x["representative"]["position"]["timing"] != "none"]
        order = lambda x: (x["build"], x["case"], x["route"])
        self.assertEqual(sorted(self.other["position_lost"], key=order), sorted(mine, key=order))

    def test_flights_three_ways(self):
        rows = [r for n, x in RAW.items() if n.endswith("recording.json") for r in x["flights"]]
        self.assertEqual({960}, {sum(r["repeats"] for r in rows), sum(len(r["worst_m_of_each"]) for r in rows),
                                 sum(x["autopilot_flights"] for n, x in RAW.items() if n.endswith("recording.json"))})


class Findings(unittest.TestCase):
    """The statements in the README, so that they can't drift from the evidence."""

    def pair(self, name):
        return next(p for p in MODEL["pairs"] if p["id"] == name)

    def test_changes(self):
        t = MODEL["totals"]
        self.assertEqual((0, 0, 3, 1), (t["new"], t["resolved"], t["inconclusive"], t["split_but_majority_unchanged"]))
        self.assertEqual(["loss#1", "loss#2", "loss#3"], self.pair("px4-plane")["inconclusive"])
        self.assertEqual(["loss#5"], self.pair("px4-plane")["split_but_majority_unchanged"])

    def test_position_reporting_changed_only_on_px4_plane(self):
        p = self.pair("px4-plane")
        self.assertEqual([f"loss#{i}" for i in range(1, 6)], p["position_lost_only_in_newer"])
        self.assertEqual(["replay:delay=20#3", "replay:delay=20#4"], p["position_lost_only_in_older"])
        for other in ("arducopter", "arduplane", "px4-copter"):
            self.assertEqual([], self.pair(other)["position_lost_only_in_newer"] + self.pair(other)["position_lost_only_in_older"])

    def test_short_loss_on_px4_plane(self):
        again = {r["route"]: r["newer"]["representative"]["position"]["reported_again_by_s"] for r in self.pair("px4-plane")["rows"] if r["scenario"] == "loss"}
        self.assertEqual({"1": None, "2": 6.8, "3": None, "4": 6.8, "5": 6.8}, again)

    def test_share_change_interval(self):
        self.assertEqual({"mean": -0.025, "ci95_by_route": [-0.1, 0.05], "p_mcnemar": 1.0}, self.pair("px4-plane")["share_change"])
        none = self.pair("arduplane")["scenarios"][0]["older"]
        self.assertEqual((0, [0.0, 0.4345]), (none["majority_failures"], none["majority_ci95"]))

    def test_flights_that_stopped_early(self):
        ended = {(p["id"], r["scenario"]) for p, r, _, x in SIDES if x["representative"]["position"]["recording_ended_after_s"] is not None}
        self.assertEqual({("arducopter", "replay:delay=20")}, ended)


class GpsLoss(unittest.TestCase):
    def test_no_breach_after_a_loss_is_missing_evidence(self):
        blind = [(r, x) for _, r, _, x in SIDES if x["breaches"] == 0 and x["representative"]["position"]["timing"] == "in_window"]
        self.assertEqual(20, len(blind))
        for r, x in blind:
            self.assertEqual("position_unavailable", x["outcome"])
            self.assertIn("missing evidence, not a pass", r["summary"])

    def test_nothing_is_called_safe(self):
        for p in MODEL["pairs"]:
            for r in p["rows"]:
                self.assertNotRegex(r["summary"], r"(?i)\bsafe|within limits|on course|passed")

    def test_held_end_position_is_withheld(self):
        lost = [(p, r, s, x["representative"]) for p, r, s, x in SIDES if x["representative"]["position"]["timing"] != "none"]
        self.assertEqual(52, len(lost))
        for p, r, s, x in lost:
            self.assertIsNone(x["end_error_m"])
        # The largest trap: a copter that lost its position, with an archived end_m beyond the 50 m limit.
        p, r, s, _ = next(x for x in lost if x[0]["older"] == "arducopter-4.6.3")
        self.assertGreater(raw_row(p, r, s)["end_m"], 50)
        self.assertNotIn('"end_m"', pv.to_json(MODEL))

    def test_other_flights_are_unknown(self):
        self.assertEqual({"not archived"}, {x["representative"]["position"]["other_flights"] for *_, x in SIDES})

    def test_peaks_over_different_stretches_are_not_subtracted(self):
        for p, r, _, _ in SIDES:
            cut = any(r[s]["representative"]["position"]["timing"] == "in_window" or
                      r[s]["representative"]["position"]["recording_ended_after_s"] is not None for s in ("older", "newer"))
            self.assertEqual(cut, r["peak_across_change_m"] is None, r["key"])

    def test_window_is_covered_without_overlap(self):
        for p, r, s, x in SIDES:
            at = 0
            for w in x["representative"]["position"]["window"]:
                self.assertAlmostEqual(at, w["from_s"], 1, (p["id"], r["key"], s))
                self.assertGreater(w["to_s"], w["from_s"])
                at = w["to_s"]
            self.assertLessEqual(at, 150)

    def test_a_standing_position_means_a_loss(self):
        """The rule for later gaps never fires on a track whose flight lost no position."""
        clean = 0
        for name, tracks in RAW.items():
            if not name.endswith("replays.json"):
                continue
            rows = {f"{r['case']}#{r['seed']}": r for r in RAW[name.replace("replays", "recording")]["flights"]}
            for k, t in tracks.items():
                if rows[k]["position_lost_after_s"] is None:
                    clean += 1
                    p, q = t["p"], t["q"]
                    self.assertFalse([i for i in range(1, len(p)) if q[i][:2] == q[i - 1][:2] and math.dist(p[i][:2], p[i - 1][:2]) >= 2], (name, k))
        self.assertEqual(177 - 30, clean)


class Page(unittest.TestCase):
    def data(self, name):
        return json.loads(re.search(r'<script type="application/json" id="%s">(.*?)</script>' % name, PAGE, re.S).group(1))

    def test_page_and_json_hold_the_same_evidence(self):
        self.assertEqual(json.loads(pv.to_json(MODEL)), self.data("evidence"))

    def test_tracks_survive_packing(self):
        for name, packed in self.data("tracks").items():
            build, key = name.split(" ", 1)
            raw = RAW[build + "/replays.json"][key]
            for part in ("p", "q"):
                for axis in range(3):
                    at = 0
                    for step, sample in zip(packed[part][axis], raw[part]):
                        at += step
                        self.assertEqual(sample[axis], at / 10)

    def test_nothing_can_be_loaded(self):
        self.assertNotRegex(PAGE, r"https?://|//cdn|@import|url\((?!#)|\bfetch\(|XMLHttpRequest|WebSocket|sendBeacon|innerHTML|\beval\(")
        self.assertNotRegex(PAGE, r"<(?:link|img|iframe|object|embed|script[^>]*\bsrc)")
        policy = re.search(r'Content-Security-Policy" content="([^"]+)"', PAGE).group(1)
        self.assertTrue(policy.startswith("default-src 'none'; "))
        style, script = re.search(r"<style>(.*?)</style>", PAGE, re.S).group(1), re.search(r"<script>(.*?)</script>", PAGE, re.S).group(1)
        for text in (style, script):
            self.assertIn("'sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode() + "'", policy)

    def test_placeholders_are_gone(self):
        self.assertNotIn("@@", PAGE)

    def test_saved_files_are_current(self):
        expected = {
            "paired-releases.html": "725d96cb71ca9fe1d6bf5f57cac28396f12e95b5cec34608744caedb88e11ad6",
            "paired-releases.json": "a5ee913ce3f2c16375e7ed14fe7ffe24ca523a338d1d2bdae994b00ea66ceb5b",
        }
        self.assertEqual({name: hashlib.sha256(text.encode()).hexdigest()
                          for name, text in pv.build(ARCHIVE).items()}, expected)

    @unittest.skipUnless(JSC.exists(), "needs macOS JavaScriptCore")
    def test_script_draws_every_route(self):
        """Runs the page's own script against a small stand-in for the browser's document."""
        script = re.search(r"<script>(.*?)</script>", PAGE, re.S).group(1)
        with tempfile.TemporaryDirectory(dir=HERE) as tmp:
            f = Path(tmp) / "run.js"
            f.write_text(DOCUMENT % (json.dumps(json.dumps(self.data("evidence"))), json.dumps(json.dumps(self.data("tracks")))) + script + DRIVE, encoding="utf-8")
            got = subprocess.run([str(JSC), str(f)], capture_output=True, text=True, timeout=120)
        self.assertEqual(0, got.returncode, got.stdout[-2000:] + got.stderr[-2000:])
        self.assertEqual("drew 160 routes, 0 bad", got.stdout.strip().splitlines()[-1])


class Provenance(unittest.TestCase):
    def test_routes_come_from_their_seeds(self):
        for n, x in RAW.items():
            if n.endswith("recording.json"):
                vehicle = "plane" if "plane" in n else "copter"
                for r in x["flights"]:
                    self.assertEqual(r["replay_sha256"], pv.mission_sha256(vehicle, r["case"], r["seed"], pv.mission(vehicle, r["seed"])[0]))

    def test_history_matches_the_source_repository(self):
        repo = ARCHIVE.parent.parent.parent
        git = lambda *a: subprocess.run(["git", "-C", str(repo), *a], capture_output=True, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
        if git("cat-file", "-e", "6586c0a").returncode:
            self.skipTest("needs the archive inside a git checkout of deadreckon that holds 6586c0a")
        for when, commit, _ in pv.HISTORY:
            self.assertEqual(when, git("show", "-s", "--format=%ad", "--date=iso", commit).stdout.decode().strip())
        self.assertEqual(0, git("merge-base", "--is-ancestor", "f842a27", "a02463e").returncode, "recorded before the correction")
        self.assertEqual(pv.ARCHIVE_SHA256, hashlib.sha256(git("cat-file", "blob", "6586c0a:docs/data/sitl-releases.zip").stdout).hexdigest())


DOCUMENT = r"""
const DATA={evidence:%s,tracks:%s};
class N{constructor(tag){this.tag=tag;this.kids=[];this.at={};this.on={};this.style={};this.clientWidth=600;this.value='0';this.checked=false;this.namespaceURI='svg';this._t='';}
 setAttribute(k,v){if(/NaN|undefined|Infinity/.test(String(v)))bad.push(this.tag+' '+k+'='+v);this.at[k]=String(v);if(k==='value')this.value=String(v);}
 append(...k){for(const x of k){if(typeof x==='string'&&/NaN|undefined|Infinity/.test(x))bad.push(x);this.kids.push(x);}}
 replaceChildren(){this.kids=[];}
 addEventListener(e,f){(this.on[e]=this.on[e]||[]).push(f);}
 fire(e,x){for(const f of this.on[e]||[])f(x||{target:this});}
 get firstChild(){return this.kids[0];} get lastChild(){return this.kids[this.kids.length-1];}
 get textContent(){return this._t||this.kids.map(k=>typeof k==='string'?k:k instanceof N?k.textContent:String(k)).join('');}
 all(test,out=[]){for(const k of this.kids)if(k instanceof N){if(test(k))out.push(k);k.all(test,out);}return out;}
 querySelector(){return this.all(n=>n.at['aria-pressed']==='true')[0];}
 getBoundingClientRect(){return {left:0};} focus(){} }
const bad=[],ids={};
globalThis.document={getElementById(id){if(!ids[id]){ids[id]=new N(id);ids[id]._t=DATA[id]||'';}return ids[id];},createElement:t=>new N(t),createElementNS:(_,t)=>new N(t)};
globalThis.getComputedStyle=()=>({gridTemplateColumns:'1px 1px'});globalThis.innerWidth=1280;globalThis.addEventListener=()=>{};
globalThis.history={replaceState(){}};globalThis.location={hash:''};
"""
DRIVE = r"""
let drew=0;
for(let i=0;i<E.pairs.length;i++){choose(i);for(const r of E.pairs[i].rows){
  select(r.key,true);drew++;
  if(document.getElementById('detail').textContent.indexOf(r.summary)<0)bad.push('summary '+r.key);
  const box=document.getElementById('flight'),range=box.all(n=>n.at.type==='range')[0];
  if(range){for(const v of [0,range.at.max/2,range.at.max]){range.value=v;range.fire('input');}
    for(const n of box.all(n=>n.at.type==='radio'||n.at.type==='checkbox')){n.checked=true;n.fire('change');}
    state.claims=false;state.axis='across';}
}for(const c of document.getElementById('filters').kids)c.fire('click');}
for(const b of bad.slice(0,10))print(b);
print('drew '+drew+' routes, '+bad.length+' bad');
if(bad.length)quit(1);
"""

if __name__ == "__main__":
    unittest.main()
