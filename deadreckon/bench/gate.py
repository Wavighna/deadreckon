"""Did this change make navigation safer? Record each version on the same flights, then compare.

    deadreckon gate record --estimator nav.py:Filter --label v1 --out before      (in the old checkout)
    deadreckon gate record --estimator nav.py:Filter --label v2 --out after       (in the new one)
    deadreckon gate compare before after --out change                             (exit 3: new unsafe flight)

Recording and comparing are separate so that each version can run in its own checkout and environment. The
estimator runs sealed, as in `bench`. Two recordings are only compared where their replay hashes agree, which
proves both versions were given the same measurements.

A flight fails if its true horizontal error passes the horizontal limit for a second, or its true vertical error
passes the vertical limit for a second. The two are counted separately and reported separately: `unsafe` stays
horizontal alone, so earlier recordings and scores remain comparable, and `unsafe_either` is what the gate acts on.
A recording made before vertical error was judged says so, and is never read as having passed it.
A navigation-only recording also holds a practice score per scenario, from the same scorer as `bench`. It never
affects the verdict. See docs/team-scores.md.
"""
from __future__ import annotations

import hashlib
import json
import math
import multiprocessing as mp
import os
import platform
from concurrent.futures import ProcessPoolExecutor
from itertools import zip_longest
import time
from pathlib import Path

import numpy as np

from .. import __version__, threats
from ..env import simulate
from ..reporting import PLAYER, document, esc, table, viewer
from ..rng import SIM_VERSION
from ..score import get_backend, make_request
from ..score.metrics import rate
from . import verdict
from .seal import SAMPLE_EVERY, SCORE_EVERY, EstimatorFailed, drive
from .search import HZ

FORMAT = 1
NEW_FAILURE = 3  # exit code: distinct from 1, which means the tool itself failed
# One clean control and one of each kind of trouble. Kept small enough to run on every pull request.
SUITE = ("open_sky", "slow_drift", "gps_loss", "jump:size=300", "drift:accel=0.05,speed=5,cap=300",
         "replay:delay=20", "altitude:speed=0.5", "gyro_bias:size=200+accel_bias:size=20")


def judge(trail, truth_t, truth_p, edges, limit, false_signal, limit_up=verdict.UP) -> dict:
    """One flight's verdict. `truth_p` is (T, 3); `edges` are this seed's phase edges, s."""
    v = verdict.judge(trail.p[:, None], trail.P[:, None], trail.flags[:, None], verdict.truth_at(truth_p)[:, None],
                      np.asarray(edges)[None], limit, [false_signal], limit_up)
    number = lambda k, n=2: None if np.isnan(v[k][0]) else round(float(v[k][0]), n)
    out = {"status": "flown", **{k: bool(v[k][0]) for k in ("unsafe", "misled", "false_alarm", "unsafe_vertical", "misled_vertical")},
           **{k: number(k) for k in ("unsafe_at_s", "unsafe_vertical_at_s", "worst_before_m", "worst_during_m",
                                     "worst_after_m", "worst_m", "worst_vertical_m", "end_m", "latency_s")},
           "nees": number("nees", 4), "detection": (None, *verdict.OUTCOMES[1:])[v["detection"][0]]}
    variance = trail.P[:, 2, 2]
    if not out["misled_vertical"] and not (np.isfinite(variance) & (variance >= 0)).all():
        out["misled_vertical"] = None  # a claim we could not read is unknown, not modest
    return {**out, "unsafe_either": out["unsafe"] or out["unsafe_vertical"]}


def replay(trail, truth_t, truth_p, edges) -> dict:
    """One flight at 1 Hz, for the report's player."""
    s = slice(HZ - 1, None, HZ)
    k = np.rint(np.arange(1, len(trail.t) + 1) * SAMPLE_EVERY).astype(int)[s]
    P = trail.P[s][:, :2, :2]
    return {"t": trail.t[s].round(1).tolist(), "p": truth_p[k].round(1).tolist(), "q": trail.p[s].round(1).tolist(),
            "scale": np.sqrt(5.991 * np.linalg.eigvalsh(P)[:, 1]).round(1).tolist(),
            "on": float(edges[1]), "off": float(edges[2])}


def fly(case, seeds, fly_all, limit, limit_up=verdict.UP):
    """Every seed of one case. `fly_all(logs)` yields a Trail, or an EstimatorFailed, per log."""
    logs, truth = simulate(case, tuple(seeds))
    th = threats.get(case)
    edges = th.phases(tuple(seeds))
    lies = th.spoof(tuple(seeds), np.array([1.0])) is not None or "replay" in getattr(th, "parts", {})
    missing = object()
    for i, (seed, log, trail) in enumerate(zip_longest(seeds, logs, fly_all(logs), fillvalue=missing)):
        if seed is missing or log is missing or trail is missing:
            raise ValueError("a recording needs exactly one result per seed and measurement log")
        row = {"case": case, "seed": seed, "replay_sha256": log.sha256()}
        if isinstance(trail, EstimatorFailed):
            # It never flew, so vertical error was not measured; it fails on the crash alone.
            yield {**row, "status": "crashed", "unsafe": True, "misled": False, "unsafe_vertical": None,
                   "misled_vertical": None, "worst_vertical_m": None, "unsafe_either": True,
                   "reason": str(trail)[-400:]}, None
        else:
            where = (truth.t, truth.p[:, i], edges[i])
            yield {**row, **judge(trail, *where, limit, lies, limit_up)}, replay(trail, *where)


def _gate_job(job):
    # Return the failure from its own worker. Retrying a stochastic estimator could
    # hide the crash, and replaying an already yielded prefix corrupts seed order.
    try:
        return drive(*job)
    except EstimatorFailed as exc:
        return exc


def _sealed(spec, workers):
    def fly_all(logs):
        if not logs or workers is not None and workers < 1:
            raise ValueError("use at least one flight and one worker")
        count = min(len(logs), workers or max(1, (os.cpu_count() or 2) - 1))
        with ProcessPoolExecutor(count, mp_context=mp.get_context("spawn")) as pool:
            yield from pool.map(_gate_job, [(spec, log) for log in logs])
    return fly_all


def practice_score(case, seeds, estimator, rows, samples) -> dict:
    """One scenario's score, exactly as `bench` computes it, or the reason there is none.

    `samples` has (p, P, flags) at 1 Hz per seed, or None for a crash. Scoring only the flights that survived
    would flatter the estimator, so one crash leaves the scenario without a score."""
    crashed = sum(s is None for s in samples)
    if crashed:
        return {"status": "unavailable", "reason": f"{crashed} of {len(samples)} flights crashed"}
    try:
        report = get_backend("local")(make_request(case, seeds, estimator, [
            (row["replay_sha256"], *s) for row, s in zip(rows, samples)]))
        json.dumps(report, allow_nan=False)  # a phase with no samples, for one, has no finite score
    except ValueError as e:  # ScoreError is one too
        return {"status": "unavailable", "reason": f"cannot be scored: {str(e)[:300]}"}
    return {"status": "scored", "report": report}


def recording(label, estimator, source_sha256, cases, seeds, limit, fly_all, say=lambda s: None, limit_up=verdict.UP):
    """(recording, {flight key: replay}). Replays are kept for unsafe flights only."""
    flights, replays, scores, began = [], {}, {}, time.time()
    for case in cases:
        rows, samples = [], []

        def sampled(logs):
            for trail in fly_all(logs):
                # Copies, because a slice would keep the whole 5 Hz trail in memory.
                samples.append(None if isinstance(trail, EstimatorFailed) else tuple(
                    np.array(x) for x in (*trail.scored(), trail.flags[SCORE_EVERY - 1::SCORE_EVERY])))
                yield trail

        for row, shown in fly(case, seeds, sampled, limit, limit_up):
            rows.append(row)
            if row["unsafe_either"] and shown:
                replays[key(row)] = shown
        flights += rows
        scores[case] = practice_score(case, seeds, estimator, rows, samples)
        across, up = sum(r["unsafe"] for r in rows), sum(bool(r["unsafe_vertical"]) for r in rows)
        say(f"  {case}: {sum(r['unsafe_either'] for r in rows)} of {len(rows)} unsafe ({across} across, {up} up or down)")
    return {"format": FORMAT, "kind": "navigation-only", "label": label, "estimator": estimator,
            "source_sha256": source_sha256, "deadreckon": __version__, "sim_version": SIM_VERSION,
            "python": platform.python_version(), "numpy": np.__version__,
            "platform": f"{platform.system()} {platform.machine()}", "limit_m": limit, "limit_vertical_m": limit_up,
            "cases": list(cases), "seeds": list(seeds), "wall_s": round(time.time() - began, 2),
            "practice_scores": scores, "flights": flights}, replays


def key(row):
    return f"{row['case']}#{row['seed']}"


def _write(path, x):
    Path(path).write_text(json.dumps(x, allow_nan=False, indent=1) + "\n", encoding="utf-8")


def save(out, rec, replays):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    _write(out / "recording.json", rec)
    _write(out / "replays.json", replays)


def load(folder):
    folder = Path(folder)
    rec = json.loads((folder / "recording.json").read_text(encoding="utf-8"))
    if rec.get("format") != FORMAT:
        raise ValueError(f"{folder} is not a recording this version can read")
    return rec, json.loads((folder / "replays.json").read_text(encoding="utf-8"))


# --- comparing

def measured_up(row):
    """Was this flight's vertical error measured on its own? A crash and a pre-vertical recording both say no.

    Autopilot flights are the other case: judge.py already folds vertical error into `unsafe`, so there is no
    separate verdict to report and `folded` is used instead of this.
    """
    return row.get("unsafe_vertical") is not None


def failed(row):
    """The combined verdict. An older recording has only the horizontal one, which is then all we know."""
    return bool(row.get("unsafe_either", row["unsafe"]))


def mcnemar(introduced, fixed):
    """Exact two-sided p-value that a change this lopsided is luck: the flips are fair coin tosses."""
    n, k = introduced + fixed, min(introduced, fixed)
    if not n:
        return 1.0
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n)


def bootstrap(seeds, values, stat, draws=2000):
    """95% interval for stat(values), resampling whole seeds, since one seed's flights share a route."""
    rng = np.random.default_rng(0)
    seeds, values = np.asarray(seeds), np.asarray(values, float)
    groups = [values[seeds == s] for s in dict.fromkeys(seeds.tolist())]
    if len(groups) < 2:
        return None
    x = [stat(np.concatenate([groups[i] for i in rng.integers(0, len(groups), len(groups))])) for _ in range(draws)]
    return [round(float(q), 4) for q in np.percentile(x, [2.5, 97.5])]


def _side(rows, folded=False):
    """`folded` says vertical error is already counted inside `unsafe`, as it is for autopilot flights."""
    lied = [r for r in rows if r.get("detection")]
    caught = [r["latency_s"] for r in lied if r["detection"] == "detected"]
    flown = [r for r in rows if r["status"] == "flown"]
    up = [] if folded else [r for r in rows if measured_up(r)]
    # Counted apart from `up`: recordings made before this measure have a vertical error but no verdict on the claim.
    claims = [r for r in up if r.get("misled_vertical") is not None]
    return {"unsafe": rate(sum(r["unsafe"] for r in rows), len(rows)),
            "unsafe_vertical": rate(sum(r["unsafe_vertical"] for r in up), len(up)),
            "misled_vertical": rate(sum(r["misled_vertical"] for r in claims), len(claims)),
            "misled_vertical_not_measured": 0 if folded else len(rows) - len(claims),
            "unsafe_either": rate(sum(failed(r) for r in rows), len(rows)),
            "vertical_not_measured": 0 if folded else len(rows) - len(up),
            "misled": rate(sum(r["misled"] for r in rows), len(rows)),
            "crashed": sum(r["status"] == "crashed" for r in rows),
            "detected": rate(len(caught), len(lied)),
            "median_latency_of_detected_s": float(np.median(caught)) if caught else None,
            "false_alarms": rate(sum(r["false_alarm"] for r in flown), len(flown)),
            "median_worst_m": float(np.median([r["worst_m"] for r in flown])) if flown else None}


def compare(a, b) -> dict:
    """`a` is the baseline recording and `b` the candidate."""
    if (a["kind"], a["sim_version"], a["limit_m"]) != (b["kind"], b["sim_version"], b["limit_m"]):
        raise ValueError("the recordings use different simulators or limits, so they can't be compared")
    if a.get("repeats") != b.get("repeats"):
        raise ValueError("the recordings use different repeat counts, so they can't be compared")
    up_a, up_b = a.get("limit_vertical_m"), b.get("limit_vertical_m")
    if up_a != up_b:
        if up_a is None or up_b is None:
            old, new = ("baseline", "candidate") if up_a is None else ("candidate", "baseline")
            raise ValueError(f"the {old} was recorded before vertical error was judged and the {new} with a "
                             f"{up_b if up_a is None else up_a:g} m vertical limit, so they can't be compared; "
                             f"record both with the same --limit-vertical")
        raise ValueError(f"the recordings use different vertical limits ({up_a:g} m and {up_b:g} m), "
                         f"so they can't be compared")
    old, new = {key(r): r for r in a["flights"]}, {key(r): r for r in b["flights"]}
    for rec, rows in ((a, old), (b, new)):
        if len(rows) != len(rec["flights"]):
            raise ValueError("duplicate flight in recording")
        expected = {(c, str(s)) for c in rec["cases"] for s in rec["seeds"]}
        if {(r["case"], str(r["seed"])) for r in rows.values()} != expected:
            raise ValueError("the recording is missing flights from its declared suite")
    if set(old) != set(new):
        raise ValueError("the recordings hold different flights; record both with the same --suite, --seed and --runs")
    for k in old:
        if old[k]["replay_sha256"] != new[k]["replay_sha256"]:
            raise ValueError(f"{k}: the two versions were given different measurements")
    pairs = [(old[k], new[k]) for k in old]
    # Autopilots only: a simulator that would not fly proves nothing, and nor does a verdict its own repeats dispute.
    lost = [key(o) for o, n in pairs if "not flown" in (o["status"], n["status"])]
    pairs = [p for p in pairs if key(p[0]) not in lost]
    if not pairs:
        raise ValueError("no flight was flown by both versions")
    # An autopilot recording already has vertical error inside `unsafe`, so it gets no separate vertical count.
    folded = a["kind"] == "autopilot"
    sure = lambda r: r.get("repeats_unsafe", 0) in (0, r.get("repeats", 0))
    unclear = [key(o) for o, n in pairs if o["unsafe"] != n["unsafe"] and not (sure(o) and sure(n))]

    def part(pairs):
        intro = [n for o, n in pairs if n["unsafe"] and not o["unsafe"] and key(n) not in unclear]
        fixed = [n for o, n in pairs if o["unsafe"] and not n["unsafe"] and key(n) not in unclear]
        # Vertical is judged only where both sides measured it; elsewhere it is unknown, never a pass.
        up_pairs = [] if folded else [(o, n) for o, n in pairs if measured_up(o) and measured_up(n)]
        blind = [] if folded else [key(o) for o, n in pairs if not (measured_up(o) and measured_up(n))]
        up_intro = [n for o, n in up_pairs if n["unsafe_vertical"] and not o["unsafe_vertical"] and key(n) not in unclear]
        up_fixed = [n for o, n in up_pairs if o["unsafe_vertical"] and not n["unsafe_vertical"] and key(n) not in unclear]
        # The gate must act on a new failure of EITHER kind. Acting on the combined per-flight verdict alone
        # would be weaker than the old horizontal gate: a flight already unsafe up and down that becomes unsafe
        # across as well never changes that verdict, yet a horizontal regression was introduced.
        worse = {key(r) for r in intro} | {key(r) for r in up_intro}
        any_intro = [n for o, n in pairs if key(n) in worse]
        any_fixed = [n for o, n in pairs if failed(o) and not failed(n) and key(n) not in unclear]
        both = [(o, n) for o, n in pairs if o["status"] == n["status"] == "flown"]
        flip = [int(n["unsafe"]) - int(o["unsafe"]) for o, n in pairs]
        worse = [n["worst_m"] - o["worst_m"] for o, n in both]
        return {"flights": len(pairs), "introduced": [key(r) for r in intro], "fixed": [key(r) for r in fixed],
                "introduced_vertical": [key(r) for r in up_intro], "fixed_vertical": [key(r) for r in up_fixed],
                "introduced_any": [key(r) for r in any_intro], "fixed_either": [key(r) for r in any_fixed],
                "vertical_not_measured": blind,
                "still_unsafe": sum(o["unsafe"] and n["unsafe"] for o, n in pairs),
                "still_unsafe_either": sum(failed(o) and failed(n) for o, n in pairs),
                "baseline": _side([o for o, _ in pairs], folded), "candidate": _side([n for _, n in pairs], folded),
                "unsafe_change": {"mean": round(float(np.mean(flip)), 4),
                                  "ci95": bootstrap([o["seed"] for o, _ in pairs], flip, np.mean),
                                  "p_mcnemar": mcnemar(len(intro), len(fixed))},
                "worst_error_change_m": {"median": round(float(np.median(worse)), 2) if both else None,
                                         "ci95": bootstrap([o["seed"] for o, _ in both], worse, np.median) if both else None}}

    cases = {c: part([p for p in pairs if p[0]["case"] == c]) for c in dict.fromkeys(o["case"] for o, _ in pairs)}
    ident = ("label", "estimator", "source_sha256", "deadreckon", "python", "numpy", "platform")
    return {"format": FORMAT, "kind": a["kind"], "sim_version": a["sim_version"], "limit_m": a["limit_m"],
            "limit_vertical_m": up_a,
            "baseline": {k: a[k] for k in ident}, "candidate": {k: b[k] for k in ident},
            "seeds": a["seeds"], "overall": part(pairs), "cases": cases,
            **({"uncertain": unclear, "not_flown": lost, "autopilot_flights": [a["autopilot_flights"], b["autopilot_flights"]],
                "repeats": [a["repeats"], b["repeats"]], "params": [a["params"], b["params"]]} if a["kind"] == "autopilot" else {})}


def headline(c):
    o = c["overall"]
    new, fixed = len(o["introduced_any"]), len(o["fixed_either"])
    if new:
        across, up = len(o["introduced"]), len(o["introduced_vertical"])
        how = f" ({across} across, {up} up or down)" if c["kind"] != "autopilot" else ""
        return f"{new} flight{'s' if new > 1 else ''} with new failures{how}. Fully resolved: {fixed}."
    if fixed:
        return f"No new failures. Fully resolved: {fixed}."
    if o["fixed"] or o["fixed_vertical"]:
        return "Some checks improved, but the affected flights still fail."
    if c.get("uncertain") or c.get("not_flown"):
        return "No confirmed regression among comparable flights. Some results are inconclusive."
    return "No flight changed verdict."


def _pct(r):
    return "n/a" if r["rate"] is None else f"{100 * r['rate']:.0f}% ({r['count']}/{r['flights']})"


def _range(ci, scale=1, digits=1):
    return "one seed, no interval" if ci is None else f"{scale * ci[0]:+.{digits}f} to {scale * ci[1]:+.{digits}f}"


def text(c) -> str:
    o, lines = c["overall"], [headline(c), ""]
    lines.append(f"{'case':38}{'unsafe across':>26}{'unsafe up/down':>26}{'new':>5}{'fixed':>7}")
    lines.append(f"{'':38}{'baseline  candidate':>26}{'baseline  candidate':>26}")
    for name, p in [*c["cases"].items(), ("all", o)]:
        b, n = p["baseline"], p["candidate"]
        lines.append(f"{name[:37]:38}{_pct(b['unsafe']) + '  ' + _pct(n['unsafe']):>26}"
                     f"{_pct(b['unsafe_vertical']) + '  ' + _pct(n['unsafe_vertical']):>26}"
                     f"{len(p['introduced_any']):>5}{len(p['fixed_either']):>7}")
    for who, side in (("baseline", o["baseline"]), ("candidate", o["candidate"])):
        if side["misled_vertical"]["count"]:
            lines += [f"The {who} was unsafe up or down while its own 95% vertical bound said otherwise "
                      f"on {_pct(side['misled_vertical'])} of flights."]
        if side["misled_vertical_not_measured"]:
            lines += [f"Vertical overconfidence was not measured on {side['misled_vertical_not_measured']} {who} flight(s)."]
    clean = [(name, p) for name, p in c["cases"].items() if not p["baseline"]["unsafe_either"]["count"]
             and not p["candidate"]["unsafe_either"]["count"]]
    if clean:
        lines += ["", "Scenarios without failures in either version: " + ", ".join(n for n, _ in clean)]
    u = o["unsafe_change"]
    lines += ["", f"Share of flights unsafe across changed by {100 * u['mean']:+.1f} points "
                  f"(95% interval {_range(u['ci95'], 100)}; exact McNemar p = {u['p_mcnemar']:.3g}).",
              KIND[c["kind"]]]
    if c.get("limit_vertical_m") is None:
        lines += ["", "Vertical error was not judged: both recordings were made before that was measured."]
    elif o["vertical_not_measured"]:
        lines += ["", f"Vertical error could not be compared on {len(o['vertical_not_measured'])} flight(s); "
                      f"they are not counted as having passed it:"] + [f"  {x}" for x in o["vertical_not_measured"][:20]]
    for k in ("uncertain", "not_flown"):
        if c.get(k):
            lines += ["", {"uncertain": "Changed, but the repeats disagree:", "not_flown": "Could not be flown:"}[k]] + [f"  {x}" for x in c[k]]
    if o["introduced_any"]:
        across, up = set(o["introduced"]), set(o["introduced_vertical"])
        how = lambda k: " and ".join([x for x in ("across" if k in across else "", "up or down" if k in up else "") if x]) or "crashed"
        lines += ["", "New failures:"] + [f"  {k} ({how(k)})" for k in o["introduced_any"][:20]]
    return "\n".join(lines)


KIND = {"navigation-only": "These are fast navigation-only simulations, not autopilot flights.",
        "autopilot": "These are complete autopilot flights in the autopilot's own simulator, not navigation-only runs or real flights."}
JS = """
const kinds=data.shown;
function replay(i){const s=kinds[i];return {t:s.t,p:s.p,q:s.q,scale:s.scale,label:'95% radius claimed by the filter (m)',
 on:s.on,off:s.off,events:[{at:s.unsafe_at,label:'Unsafe'}],about:s.about};}
"""


def _practice(*recs) -> str:
    """The practice scores of one or two recordings. Autopilots and older releases have none."""
    if not any("practice_scores" in r for r in recs):
        return ""
    rows, weights = [], set()
    for case in recs[0]["cases"]:
        for rec in recs:
            got = rec.get("practice_scores", {}).get(case, {"reason": "not recorded"})
            if "report" not in got:
                rows.append([case, rec["label"], "n/a", "", "", got["reason"]])
                continue
            r = got["report"]
            weights.add(r["weights_version"])
            rows.append([case, rec["label"], f"{r['score']:.1f}", " / ".join(f"{p['cep90']:.1f}" for p in r["phases"].values()),
                         " / ".join(f"{p['anees'] / 3:.3g}x" for p in r["phases"].values()), ""])
    return "<h2>Practice scores</h2>" + table(
        ["Scenario", "Version", "Practice score (of 100)", "CEP90 before / during / after (m)", "NEES before / during / after",
         "Why no score"], rows) + f"""
<p class="small">Practice only: the seeds are public, so these are not ranked results, and they do not affect the verdict.
They come from the same scorer as <code>deadreckon bench</code>, weights {esc(', '.join(sorted(weights)) or 'n/a')}{
    '; scores with different weights are not comparable' if len(weights) > 1 else ''}. NEES of 1x is honest and more is overconfident.
With one seed, CEP90 is a single miss distance. A scenario with a crash has no score.</p>"""


def render(c, old, new, replays_old, replays_new) -> str:
    """One self-contained page: new failures first, then fixed ones, then examples that fail in both."""
    o, shown, names = c["overall"], [], []

    def add(keys, title, rec, replays, cap):
        rows = {key(r): r for r in rec["flights"]}
        for k in [k for k in keys if k in replays][:cap]:
            r = rows[k]
            up = r.get("worst_vertical_m")
            shown.append({**replays[k], "unsafe_at": r["unsafe_at_s"] if r["unsafe"] else r.get("unsafe_vertical_at_s"),
                          "about": f"{rec['label']}, worst error {r['worst_m']} m across"
                                   + (f", {up} m up or down" if up is not None else "")
                                   + f", replay {r['replay_sha256'][:16]}"})
            names.append(f"{title}: {k}")

    add(o["introduced_any"], "New failure", new, replays_new, 12)
    add(o["fixed_either"], "Fixed (as it failed before)", old, replays_old, 6)
    still = [key(r) for r in new["flights"] if failed(r) and key(r) not in o["introduced_any"]]
    add(still, "Still fails", new, replays_new, 6)

    A, B = c["baseline"]["label"], c["candidate"]["label"]
    u = o["unsafe_change"]
    body = "<div class='cards'>" + "".join(
        f"<div class='card'><div class='label'>{esc(a)}</div><b class='{cls}'>{esc(v)}</b></div>" for a, v, cls in (
            ("New failures", len(o["introduced_any"]), "bad" if o["introduced_any"] else "good"),
            ("New, across", len(o["introduced"]), "bad" if o["introduced"] else "good"),
            ("New, up or down", len(o["introduced_vertical"]), "bad" if o["introduced_vertical"] else "good"),
            ("Fixed", len(o["fixed_either"]), "good"),
            ("Still unsafe", o["still_unsafe_either"], ""), ("Flights compared", o["flights"], ""))) + "</div>"
    body += f"""<p>The share of flights unsafe <em>across</em> changed by <strong>{100 * u['mean']:+.1f} points</strong>, 95% interval
{esc(_range(u['ci95'], 100))}, exact McNemar p = {u['p_mcnemar']:.3g}. That figure and the error changes below are
horizontal, as they have always been; vertical failures are counted in their own columns. The interval covers
variation between these seeds, not between the simulator and a real aircraft. Error changes are medians with
95% intervals.</p>"""
    head = ["Scenario", f"Across, {A}", f"Across, {B}", f"Up/down, {A}", f"Up/down, {B}", "New", "Fixed",
            "Change in worst error (m)"]
    body += "<h2>By scenario</h2>" + table(head, [
        [n, _pct(p["baseline"]["unsafe"]), _pct(p["candidate"]["unsafe"]),
         _pct(p["baseline"]["unsafe_vertical"]), _pct(p["candidate"]["unsafe_vertical"]),
         len(p["introduced_any"]), len(p["fixed_either"]),
         "n/a" if p["worst_error_change_m"]["median"] is None else
         f"{p['worst_error_change_m']['median']:+.1f} ({_range(p['worst_error_change_m']['ci95'])})"] for n, p in c["cases"].items()])
    clean = [n for n, p in c["cases"].items() if not p["baseline"]["unsafe_either"]["count"] and not p["candidate"]["unsafe_either"]["count"]]
    body += f"<p>Scenarios without failures in either version: <strong>{esc(', '.join(clean)) if clean else 'none'}</strong>.</p>"
    if o["vertical_not_measured"]:
        body += (f"<p class='note'>Vertical error could not be compared on {len(o['vertical_not_measured'])} flight(s), "
                 f"so they are not counted as having passed it: {esc(', '.join(o['vertical_not_measured'][:20]))}.</p>")
    body += "<h2>Does it notice?</h2>" + table(
        ["", "Wrong and sure of it, across", "Wrong and sure of it, up or down", "Lies detected",
         "Median delay of those (s)", "False alarms", "Crashed"],
        [[n, _pct(s["misled"]), _pct(s["misled_vertical"]), _pct(s["detected"]),
          s["median_latency_of_detected_s"] if s["median_latency_of_detected_s"] is not None else "n/a",
          _pct(s["false_alarms"]), s["crashed"]] for n, s in ((A, o["baseline"]), (B, o["candidate"]))])
    body += _practice(old, new)
    if shown:
        body += viewer(names, "Replay a failure", "Amber marks the fault. Time zero is take-off.")
    if o["introduced_any"]:
        rows = {key(r): r for r in new["flights"]}
        body += "<h2>Every new failure</h2>" + table(
            ["Scenario and seed", "Across, unsafe at (s)", "Worst across (m)", "Up/down, unsafe at (s)",
             "Worst up/down (m)", "Replay hash"],
            [[k, rows[k].get("unsafe_at_s") if rows[k]["unsafe"] else "no",
              rows[k].get("worst_m", "crashed"),
              rows[k].get("unsafe_vertical_at_s") if rows[k].get("unsafe_vertical") else
              ("not measured" if not measured_up(rows[k]) else "no"),
              rows[k].get("worst_vertical_m") if measured_up(rows[k]) else "not measured",
              rows[k]["replay_sha256"][:16]] for k in o["introduced_any"]])
    if c["kind"] == "autopilot":
        if c["uncertain"]:
            body += "<h2>Changed, but uncertain</h2><p>The repeats of these flights disagreed with each other, so they count neither as new failures nor as fixed.</p>" + table(["Scenario and route"], [[k] for k in c["uncertain"]])
        how, what = f"""<p>Both builds flew the same {len(c['seeds'])} routes through each scenario, {c['repeats'][0]} and {c['repeats'][1]} times each:
{c['autopilot_flights'][0]} and {c['autopilot_flights'][1]} flights, of which {len(c['not_flown'])} routes could not be flown. A flight is unsafe when the true error passes
{c['limit_m']:g} m across or 20 m up or down for one second during the fault. A verdict is the majority of its repeats. A change counts only if all repeats agree on both sides.""", \
            "--autopilot ardupilot-copter@/path/to/arducopter"
    else:
        up_rule = (f"{c['limit_vertical_m']:g} m up or down for one second" if c.get("limit_vertical_m")
                   else "vertical error was not judged in these recordings")
        how, what = f"""<p>Both versions flew the same {len(c['seeds'])} seeds through each scenario. Matching replay hashes show they were given
identical measurements. A flight is unsafe when the true horizontal error passes {c['limit_m']:g} m for one second at any time,
or when the true vertical error passes {up_rule}. The two are counted separately above.
Each version ran in its own process and was sent one measurement at a time, never the truth, seed or scenario.""", "--estimator YOUR_FILE.py:Class"
    how += f""" <strong>{KIND[c['kind']]}</strong></p>
<h2>Reproduce one flight</h2>
<pre>pip install git+https://github.com/Wavighna/deadreckon.git
deadreckon gate record {what} --suite 'SCENARIO' --seed SEED --runs 1 --out again</pre>"""
    body += f"""<h2>How it was measured</h2>
{how}
<details><summary>Versions</summary><pre>{esc(json.dumps({k: c[k] for k in ('baseline', 'candidate', 'sim_version', 'seeds')}, indent=1))}</pre></details>"""
    return document(headline(c), "Release comparison", f"{A} against {B}", body, {"shown": shown},
                    JS + (PLAYER if shown else ""))


def render_one(rec, replays) -> str:
    """The page for one version on its own."""
    rows, shown, names = rec["flights"], [], []
    for r in rows:
        k = key(r)
        if k in replays and len(shown) < 20 and sum(n.startswith(r["case"] + "#") for n in names) < 3:
            names.append(k)
            up = r.get("worst_vertical_m")
            shown.append({**replays[k], "unsafe_at": r["unsafe_at_s"] if r["unsafe"] else r.get("unsafe_vertical_at_s"),
                          "about": f"worst error {r['worst_m']} m across"
                                   + (f", {up} m up or down" if up is not None else "")
                                   + f", replay {r['replay_sha256'][:16]}"})
    folded = rec["kind"] == "autopilot"
    a = _side(rows, folded)
    body = "<div class='cards'>" + "".join(f"<div class='card'><div class='label'>{esc(x)}</div><b>{esc(y)}</b></div>" for x, y in (
        ("Unsafe", _pct(a["unsafe_either"])), ("Unsafe across", _pct(a["unsafe"])), ("Unsafe up or down", _pct(a["unsafe_vertical"])),
        ("Wrong and sure of it, across", _pct(a["misled"])), ("Wrong and sure of it, up or down", _pct(a["misled_vertical"])),
        ("Lies detected", _pct(a["detected"])),
        ("False alarms", _pct(a["false_alarms"])))) + "</div><h2>By scenario</h2>"
    body += table(["Scenario", "Unsafe", "Across", "Up or down", "95% interval, across", "Sure of it, across", "Sure of it, up/down", "Lies detected", "False alarms", "Median worst error (m)", "Crashed"], [
        [n, _pct(s["unsafe_either"]), _pct(s["unsafe"]), _pct(s["unsafe_vertical"]),
         " to ".join(f"{100 * x:.0f}%" for x in s["unsafe"]["ci95"]), _pct(s["misled"]), _pct(s["misled_vertical"]), _pct(s["detected"]), _pct(s["false_alarms"]),
         "n/a" if s["median_worst_m"] is None else f"{s['median_worst_m']:.1f}", s["crashed"]]
        for n, s in ((c, _side([r for r in rows if r["case"] == c], folded)) for c in rec["cases"])])
    clean = [c for c in rec["cases"] if not _side([r for r in rows if r["case"] == c], folded)["unsafe_either"]["count"]]
    body += f"<p>Scenarios without failures: <strong>{esc(', '.join(clean)) if clean else 'none'}</strong>.</p>"
    body += _practice(rec)
    if shown:
        body += viewer(names, "Replay a failure", "Amber marks the fault. Time zero is take-off.")
    crashed = [r for r in rows if r["status"] == "crashed"]
    if crashed:
        body += "<h2>Crashes</h2>" + table(["Flight", "What it said"], [[key(r), r["reason"][-200:]] for r in crashed[:20]])
    how = "The estimator ran in its own process and was sent one measurement at a time, never the truth, seed or scenario." if rec["kind"] != "autopilot" else \
        f"Each was flown {rec['repeats']} times, {rec['autopilot_flights']} flights in all, and the verdict is the majority. Vertical errors over 20 m also count."
    up_rule = (f", or the true vertical error passes {rec['limit_vertical_m']:g} m for one second"
               if rec.get("limit_vertical_m") else " (vertical error was not judged in this recording)")
    body += f"""<h2>How it was measured</h2><p>{len(rec['seeds'])} seeds through each scenario. A flight is unsafe when the true horizontal
error passes {rec['limit_m']:g} m for one second{up_rule}. {how} <strong>{KIND[rec['kind']]}</strong></p>
<details><summary>Versions</summary><pre>{esc(json.dumps({k: v for k, v in rec.items() if k not in ('flights', 'practice_scores')}, indent=1))}</pre></details>"""
    n = sum(failed(r) for r in rows)
    return document(f"{n} of {len(rows)} flights became unsafe", "Test", rec["label"], body, {"shown": shown}, JS + (PLAYER if shown else ""))


# --- command line

def source_hash(spec):
    file = spec.rpartition(":")[0]
    return hashlib.sha256(Path(file).read_bytes()).hexdigest() if file.endswith(".py") else None


def add_arguments(p):
    sub = p.add_subparsers(dest="step", required=True)
    r = sub.add_parser("record", help="fly one version through the suite")
    what = r.add_mutually_exclusive_group(required=True)
    what.add_argument("--estimator", help="a reference name, package.module:Class or file.py:Class")
    what.add_argument("--autopilot", metavar="NAME", help="ardupilot-copter, px4-plane, or your own build as ardupilot-copter@/path/to/arducopter")
    r.add_argument("--param", action="append", default=[], metavar="NAME=VALUE", help="an autopilot setting; repeatable")
    r.add_argument("--repeats", type=int, default=3, help="flights per route and scenario, autopilots only (default 3)")
    r.add_argument("--label", help="what to call this version (default: the estimator)")
    r.add_argument("--suite", action="append", metavar="CASE", type=threats.known,
                   help=f"a scenario; repeatable (default: {len(SUITE)} covering each kind of fault)")
    r.add_argument("--seed", type=int, default=200000, help="first seed (default 200000)")
    r.add_argument("--runs", type=int, default=10, help="seeds per scenario (default 10)")
    r.add_argument("--limit", type=float, default=50.0, help="horizontal error that counts as unsafe, m (default 50)")
    r.add_argument("--limit-vertical", type=float, default=verdict.UP, metavar="METRES",
                   help=f"vertical error that counts as unsafe, m (default {verdict.UP:g})")
    r.add_argument("--workers", type=int)
    r.add_argument("--out", required=True, metavar="DIR")
    c = sub.add_parser("compare", help="baseline against candidate; exits 3 if a safe flight became unsafe")
    c.add_argument("baseline", metavar="BASELINE_DIR")
    c.add_argument("candidate", metavar="CANDIDATE_DIR")
    c.add_argument("--out", required=True, metavar="DIR", help="comparison.json, report.html and the failing replays")
    c.add_argument("--allow-new-failures", action="store_true", help="report them but exit 0")


def main(a) -> int:
    if a.step == "record":
        if a.runs < 1 or not (math.isfinite(a.limit) and a.limit > 0):
            raise ValueError("--runs and --limit must be positive")
        if not (math.isfinite(a.limit_vertical) and a.limit_vertical > 0):
            raise ValueError("--limit-vertical must be a positive number of metres")
        if a.autopilot:
            from . import gate_autopilot
            cases, seeds = tuple(dict.fromkeys(a.suite or gate_autopilot.SUITE)), tuple(str(a.seed + i) for i in range(a.runs))
            print(f"Flying {a.autopilot} through {len(cases)} scenarios, {a.runs} routes, {a.repeats} times each...", flush=True)
            params = {k: float(v) for k, _, v in (x.partition("=") for x in a.param)}
            rec, replays = gate_autopilot.record(a.autopilot, a.label or a.autopilot, cases, seeds, a.limit, max(1, a.repeats), a.workers or 2, params,
                                                 lambda s: print(s, flush=True))
            save(a.out, rec, replays)
            (Path(a.out) / "report.html").write_text(render_one(rec, replays), encoding="utf-8")
            print(f"Wrote {a.out}/recording.json ({rec['autopilot_flights']} autopilot flights, {rec['wall_s']} s, {rec['could_not_fly']} could not be flown)")
            return 0
        cases = tuple(dict.fromkeys(a.suite or SUITE))
        seeds = tuple(str(a.seed + i) for i in range(a.runs))
        print(f"Flying {a.estimator} through {len(cases)} scenarios, {a.runs} seeds each...", flush=True)
        rec, replays = recording(a.label or a.estimator, a.estimator.replace("\\", "/").rsplit("/", 1)[-1],
                                 source_hash(a.estimator), cases, seeds, a.limit, _sealed(a.estimator, a.workers),
                                 lambda s: print(s, flush=True), a.limit_vertical)
        save(a.out, rec, replays)
        (Path(a.out) / "report.html").write_text(render_one(rec, replays), encoding="utf-8")
        print(f"Wrote {a.out}/recording.json ({len(rec['flights'])} navigation-only flights, {rec['wall_s']} s)")
        return 0
    (old, old_replays), (new, new_replays) = load(a.baseline), load(a.candidate)
    c = compare(old, new)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    _write(out / "comparison.json", c)
    _write(out / "new-failures.json", {k: new_replays.get(k) for k in c["overall"]["introduced_any"]})
    (out / "report.html").write_text(render(c, old, new, old_replays, new_replays), encoding="utf-8")
    print(text(c))
    print(f"\nReport: {out / 'report.html'}")
    return NEW_FAILURE if c["overall"]["introduced_any"] and not a.allow_new_failures else 0
