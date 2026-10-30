#!/usr/bin/env python3
"""Compare independent_counts.json and the raw rows with the published tables. Read-only.
    python3 -I -S validation/compare_published.py [CHECKOUT] [COUNTS_JSON]
CHECKOUT is a deadreckon checkout. Without it, the checkout that DEADRECKON_SITL_ARCHIVE belongs to is used, or the
current folder, or a checkout that holds this script. COUNTS_JSON is independent_counts.json beside this script.
Exits 1 when a published value differs, 2 when it has nothing to read.
"""
import json, os, re, statistics, sys, zipfile
from collections import Counter
from pathlib import Path

NAME, VARIABLE = "docs/data/sitl-releases.zip", "DEADRECKON_SITL_ARCHIVE"
NEEDED = (NAME, "docs/sitl-releases.md", "docs/benchmark.md", "docs/data/release-comparisons.txt",
          "docs/data/benchmark-autopilots.json")

def stop(message):
    sys.stderr.write(message + "\n")
    sys.exit(2)

def find_checkout():
    named = os.environ.get(VARIABLE)
    if named:
        archive = Path(named).resolve()
        if archive.as_posix().endswith("/" + NAME):
            return archive.parents[2]
        stop("%s is %r, which is not %s inside a checkout, so the published tables cannot be found beside it. "
             "Name the checkout: compare_published.py CHECKOUT" % (VARIABLE, named, NAME))
    for folder in (Path.cwd(), *Path(__file__).resolve().parents):
        if (folder / NAME).is_file():
            return folder
    stop("No deadreckon checkout found. Name it: compare_published.py CHECKOUT. Or run from its root, or set %s "
         "to its %s." % (VARIABLE, NAME))

if len(sys.argv) > 3 or any(a.startswith("-") for a in sys.argv[1:]):
    stop("usage: compare_published.py [CHECKOUT] [COUNTS_JSON]")
root = str(sys.argv[1] if len(sys.argv) > 1 else find_checkout())
counts_file = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).resolve().parent / "independent_counts.json"
absent = [n for n in NEEDED if not (Path(root) / n).is_file()]
if absent:
    stop("%r is not a complete deadreckon checkout. Missing: %s" % (root, ", ".join(absent)))
if not counts_file.is_file():
    stop("No counts at %r. Make them first: independent_counts.py --out %s" % (str(counts_file), counts_file.name))
counts = json.loads(counts_file.read_text())
z = zipfile.ZipFile(root + "/" + NAME)
recs = {b: json.loads(z.read(b + "/recording.json")) for b in counts["builds"]}
rows = {b: {(f["case"], f["seed"]): f for f in r["flights"]} for b, r in recs.items()}
order = [a + "-" + v for a, vs in (("arducopter", ("4.6.3", "4.7.3")), ("arduplane", ("4.6.3", "4.7.3")),
         ("px4-copter", ("1.16.2", "1.17.0")), ("px4-plane", ("1.16.2", "1.17.0"))) for v in vs]
pairs = [order[i] + "-to-" + order[i + 1] for i in range(0, 8, 2)]
CASES = recs[order[0]]["cases"]
tally = Counter()
bad, notes = [], []

def eq(source, field, published, mine):
    tally[source] += 1
    if published != mine:
        bad.append((source, field, published, mine))

def text(p):
    return open(root + "/" + p).read()

# sitl-releases.md
md = text("docs/sitl-releases.md")
table = [[c.strip() for c in l.strip("|").split("|")] for l in md.splitlines() if l.startswith("|")]
pt = [r for r in table if "→" in r[0]]
bt = [r for r in table if len(r) == 6 and r[1].isdigit()]
assert len(pt) == 4 and len(bt) == 8
for pair, r in zip(pairs, pt):
    p = counts["pairs"][pair]
    for i, k in enumerate(("matched", "new", "resolved", "inconclusive"), 1):
        eq("sitl-releases.md", "%s %s" % (r[0], k), int(r[i]), p[k] if k == "matched" else len(p[k]))
for b, r in zip(order, bt):
    c = counts["builds"][b]
    mine = [str(c["flights"]), "%d/%d" % (c["breaches"], c["flights"]),
            "%d/%d" % (c["majority_failures"], c["combinations"]),
            "%d/%d" % (c["split_votes"], c["combinations"]),
            "%d/%d" % (c["control_breaches"], c["control_flights"])]
    for name, pub, m in zip(("flights", "breaches", "majority", "split", "control"), r[1:], mine):
        eq("sitl-releases.md", "%s %s" % (r[0], name), pub, m)
    eq("sitl-releases.md", b + " row label", r[0].lower().replace(" ", ""), b.replace("-", ""))
eq("sitl-releases.md", "prose total flights", int(re.search(r"recorded (\d+) software", md).group(1)), counts["flights"])

# release-comparisons.txt
txt = text("docs/data/release-comparisons.txt")
blocks = re.split(r"^## ", txt, flags=re.M)[1:]
assert len(blocks) == 4
S = "release-comparisons.txt"
for pair, blk in zip(pairs, blocks):
    a, b = pair.split("-to-")
    eq(S, "heading", blk.splitlines()[0].replace(" ", "-"), pair)
    p = counts["pairs"][pair]
    seen = []
    for m in re.finditer(r"^(\S+)\s+(\d+)% \((\d+)/(\d+)\)\s+(\d+)% \((\d+)/(\d+)\)\s+(\d+)\s+(\d+)\s", blk, re.M):
        case = m.group(1); seen.append(case)
        sel = [k for k in rows[a] if case == "all" or k[0] == case]
        ua = sum(rows[a][k]["unsafe"] for k in sel); ub = sum(rows[b][k]["unsafe"] for k in sel)
        n = len(sel)
        inc = lambda key: sum(1 for x in p[key] if case == "all" or x.split("#")[0] == case)
        got = [int(x) for x in m.groups()[1:]]
        mine = [ua, n, ub, n, inc("new"), inc("resolved")]
        eq(S, "%s %s (n,N,n,N,new,fixed)" % (pair, case), got[1:3] + got[4:], mine)
        for shown, k in ((got[0], ua), (got[3], ub)):  # a whole percent may be half a point away
            eq(S, "%s %s percent" % (pair, case), abs(shown - 100 * k / n) <= 0.5, True)
            if shown != int(100 * k / n + 0.5):
                notes.append("%s, %s %s: prints %d%% for %d/%d, which is %.1f%%" % (S, pair, case, shown, k, n, 100 * k / n))
    eq(S, pair + " case rows", seen, CASES + ["all"])
    listed = re.findall(r"^  (\S+#\d)$", blk, re.M)
    eq(S, pair + " repeats-disagree list", listed, p["inconclusive"])
    eq(S, pair + " says no flight changed verdict", "No flight changed verdict." in blk, not (p["new"] or p["resolved"]))
    pts = float(re.search(r"changed by ([+-][\d.]+) points", blk).group(1))
    eq(S, pair + " change in majority-unsafe share (points)", pts,
       round(100 * sum(rows[b][k]["unsafe"] - rows[a][k]["unsafe"] for k in rows[a]) / 40, 1))

# benchmark.md autopilot table
S = "benchmark.md"
sec = text("docs/benchmark.md").split("## Full autopilot")[1].split("## Navigation only")[0]
tab = [[c.strip() for c in l.strip("|").split("|")] for l in sec.splitlines() if l.startswith("|")]
head = tab[0][1:]
eq(S, "column order", [h.lower().replace(" ", "") for h in head], [b.replace("-", "") for b in order])
labels = ["Nothing wrong", "GPS lost", "GPS drifts", "GPS jumps", "GPS from", "GPS height", "Barometer", "Compass"]
for lab, case in zip(labels, CASES):
    line = [r for r in tab if r[0].startswith(lab)][0]
    for b, cell in zip(order, line[1:]):
        rs = [f for (c, s), f in rows[b].items() if c == case]
        unsafe = sum(f["unsafe"] for f in rs)
        split = sum(0 < f["repeats_unsafe"] < f["repeats"] for f in rs)
        lost = [f["position_lost_after_s"] for f in rs if f["position_lost_after_s"] is not None]
        inw = [v for v in lost if v <= 150]; out = len(lost) - len(inw)
        w = "%s %s" % (b, case)
        eq(S, w + " unsafe", re.search(r"(\d)/5 unsafe", cell).group(0), "%d/5 unsafe" % unsafe)
        m = re.search(r"repeats disagree on (\d)", cell)
        eq(S, w + " disagree", int(m.group(1)) if m else 0, split)
        m = re.search(r"position lost on (\d)/5 after (\d+) s", cell)
        eq(S, w + " lost in window", int(m.group(1)) if m else 0, len(inw))
        if m and inw:
            eq(S + " (extra: medians)", w + " lost median s", int(m.group(2)), int("%.0f" % statistics.median(inw)))
        m2 = re.search(r"lost after the window on (\d)/5", cell)
        eq(S, w + " lost after window", int(m2.group(1)) if m2 else 0, out)
        m = re.search(r"(\d+) m off", cell)
        un = [max(f["worst_m"], f["worst_vertical_m"]) for f in rs if f["unsafe"]]
        eq(S + " (extra: medians)", w + " m off", int(m.group(1)) if m else None,
           int("%.0f" % statistics.median(un)) if un else None)
fl = [r for r in tab if r[0] == "Flights"][0]
for b, cell in zip(order, fl[1:]):
    eq(S, b + " flights", int(cell), counts["builds"][b]["flights"])

# benchmark-autopilots.json
S = "benchmark-autopilots.json"
j = json.load(open(root + "/docs/data/benchmark-autopilots.json"))
byl = {r["label"]: r for r in j["recordings"]}
eq(S, "recording labels", sorted(byl), sorted(r["label"] for r in recs.values()))
eq(S, "number of recordings", len(j["recordings"]), 8)
extra_keys = Counter()
for b, r in recs.items():
    c = byl[r["label"]]
    for k, v in c.items():
        if k != "flights":
            eq(S, b + " header " + k, v, r.get(k))
    cf = {(f["case"], f["seed"]): f for f in c["flights"]}
    eq(S, b + " row keys", (len(c["flights"]), sorted(cf)), (40, sorted(rows[b])))
    for k in rows[b]:
        for field in set(cf[k]) | set(rows[b][k]):
            eq(S, "%s %s#%s %s" % (b, k[0], k[1], field), cf[k].get(field, "<absent>"), rows[b][k].get(field, "<absent>"))
print("top-level keys of compact copy:", list(j), "; header keys omitted vs recording:",
      sorted(set(recs[order[0]]) - set(j["recordings"][0])))

# comparison.json
for pair in pairs:
    S = pair + "/comparison.json"
    c = json.loads(z.read(S)); a, b = pair.split("-to-"); p = counts["pairs"][pair]
    eq(S, "uncertain", sorted(c["uncertain"]), p["inconclusive"])
    both = sum(rows[a][k]["unsafe"] and rows[b][k]["unsafe"] for k in rows[a])
    eq(S, "overall.flights", c["overall"]["flights"], p["matched"])
    eq(S, "overall.introduced", c["overall"]["introduced"], p["new"])
    eq(S, "overall.fixed", c["overall"]["fixed"], p["resolved"])
    eq(S, "overall.still_unsafe (both majority unsafe)", c["overall"]["still_unsafe"], both)
    for side, bn in (("baseline", a), ("candidate", b)):
        eq(S, side + ".unsafe.count", c["overall"][side]["unsafe"]["count"], counts["builds"][bn]["majority_failures"])
        eq(S, side + ".source_sha256", c[side]["source_sha256"], recs[bn]["source_sha256"])
    eq(S, "autopilot_flights", c["autopilot_flights"], [120, 120])

print("checks per file:")
for k, n in tally.items():
    miss = [x for x in bad if x[0] == k]
    print("  %-55s %5d checks, %d mismatches" % (k, n, len(miss)))
for x in bad:
    print("MISMATCH", x)
for x in notes:
    print("ROUNDED DOWN", x)
print("--- rows worth a look")
for b in order:
    for k, f in sorted(rows[b].items()):
        split = 0 < f["repeats_unsafe"] < 3
        if split or (b.startswith("px4-plane") and k[0] == "loss"):
            print(b, k, f["repeats_unsafe"], f["unsafe"], f["worst_m_of_each"], "worst", f["worst_m"], f["worst_vertical_m"], "lost", f["position_lost_after_s"], "after", f["worst_after_m"], "came_down", f["came_down_at_s"])
for name, fn in (
  ("safe majority but position lost", lambda f: not f["unsafe"] and f["position_lost_after_s"] is not None),
  ("unsafe votes>0 but all worst_m_of_each<=50", lambda f: f["repeats_unsafe"] > 0 and max(f["worst_m_of_each"]) <= 50),
  ("safe votes but some worst_m_of_each>50", lambda f: sum(x > 50 for x in f["worst_m_of_each"]) > f["repeats_unsafe"]),
  ("safe majority but representative worst_m>50 or vert>20", lambda f: not f["unsafe"] and (f["worst_m"] > 50 or f["worst_vertical_m"] > 20)),
  ("unsafe flag vs representative unsafe_at_s disagree", lambda f: f["unsafe"] != (f["unsafe_at_s"] is not None)),
  ("came_down", lambda f: f["came_down_at_s"] is not None),
  ("misled != unsafe", lambda f: f["misled"] != f["unsafe"])):
    g = Counter((b, k[0]) for b in order for k, f in rows[b].items() if fn(f))
    print(name, sum(g.values()), dict(g))
print("--- mission hashes")
for fam in (("arducopter", "px4-copter"), ("arduplane", "px4-plane")):
    bs = [b for b in order if b.startswith(fam)]
    maps = [{k: f["replay_sha256"] for k, f in rows[b].items()} for b in bs]
    print(fam, bs, "identical:", all(m == maps[0] for m in maps), "distinct:", len(set(maps[0].values())))
h = [set(f["replay_sha256"] for f in rows[b].values()) for b in (order[0], order[2])]
print("copter/plane hash overlap", len(h[0] & h[1]))
sys.exit(1 if bad else 0)
