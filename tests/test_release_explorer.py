"""The release explorer may say only what the recordings can support.

Most tests build small recordings by hand. The last group uses the bundled FilterPy pairs.
"""
import copy
import json
import math
import os
import zipfile
import re
from pathlib import Path

import numpy as np
import pytest

from deadreckon.bench import explore, gate, verdict

N = 100  # samples, 20 s
PAIRS = os.environ.get("DEADRECKON_EXPLORER_PAIRS")



def flight(seed="1", across=None, up=None, **kw):
    r = {"case": "c", "seed": seed, "replay_sha256": "h" + seed, "status": "flown", "unsafe": across is not None, "misled": False,
         "false_alarm": False, "unsafe_vertical": up is not None, "misled_vertical": False, "unsafe_at_s": across,
         "unsafe_vertical_at_s": up, "worst_m": 1.0, "worst_vertical_m": 1.0, "latency_s": None, "nees": 1.0,
         "detection": "missed", "unsafe_either": across is not None or up is not None}
    return {**r, **kw}


CRASH = dict(status="crashed", unsafe=True, misled=False, unsafe_vertical=None, misled_vertical=None, unsafe_either=True)


def series(spans=(), bad=30.0, good=1.0):
    y = [good] * N
    for a, b in spans:
        y[a:b] = [bad] * (b - a)
    return y


def put(folder, flights, traces=None, replays=None, **kw):
    folder.mkdir(exist_ok=True)
    rec = {"format": gate.FORMAT, "kind": "navigation-only", "label": folder.name, "estimator": "x:Y", "source_sha256": None,
           "sim_version": "1", "limit_m": 50.0, "limit_vertical_m": 20.0, "cases": ["c"], "seeds": [f["seed"] for f in flights],
           "deadreckon": "0", "python": "3", "numpy": "1", "platform": "p", "flights": flights, **kw}
    (folder / "recording.json").write_text(json.dumps(rec))
    (folder / "replays.json").write_text(json.dumps(replays or {}))
    (folder / "traces.json").unlink(missing_ok=True)
    if traces is not None:
        x = {"format": 1, "kind": "estimator-traces", "hz": 5, "samples": N, "recording_sha256": explore._digest(folder),
             "flights": {k: None if t is None else {"on": 5.0, "off": 10.0, "across": series(), "up": series(), "across_bound": series(good=5.0),
                                   "up_bound": series(good=5.0), **t} for k, t in traces.items()}}
        (folder / "traces.json").write_text(json.dumps(x))
    return folder


def replay(across=0.0, up=0.0):
    n = N // 5
    return {"t": [i + 1.0 for i in range(n)], "p": [[0.0, 0.0, 0.0]] * n, "q": [[across, 0.0, up]] * n, "scale": [5.0] * n, "on": 5.0, "off": 10.0}


def page_data(a, b):
    return explore.explore(explore.load(a), explore.load(b))


def upward(d, side=1, pair=0):
    return d["pairs"][pair]["sides"][side]["events"]["up"]


def traced(tmp_path, up, at):
    """One flight whose candidate has this vertical error."""
    return page_data(put(tmp_path / "a", [flight()], {"c#1": {}}), put(tmp_path / "b", [flight(up=at, misled_vertical=at is not None)], {"c#1": {"up": up}}))


# --- events

@pytest.mark.parametrize("long, breach", [(5, -1), (6, 20), (7, 20)])
def test_a_breach_needs_six_samples_as_the_gate_does(long, breach):
    y = series([(20, 20 + long)])
    found = explore.episodes(y, 20.0)
    assert (found[0][0] if found else -1) == breach == verdict.lasting(np.array(y)[:, None] > 20.0)[0]


def test_at_the_limit_is_within_it():
    assert explore.episodes(series([(20, 40)], bad=20.0), 20.0) == []


@pytest.mark.parametrize("dip, want", [(5, [[20, 60]]), (6, [[20, 40], [46, 60]])])
def test_recovery_needs_a_full_second_too(dip, want):
    assert explore.episodes(series([(20, 40), (40 + dip, 60)]), 20.0) == want


def test_a_missing_sample_hides_only_what_it_could_change():
    y = series([(20, 40)])
    assert explore.episodes(y[:60] + [None] + y[61:], 20.0) == [[20, 40]]          # long after, and alone
    assert explore.episodes(y[:25] + [None] + y[26:], 20.0) == [[None, None]]      # breach may start at 20 or at 26
    assert explore.episodes(y[:42] + [None] + y[43:], 20.0) == [[20, None]]        # recovery may start at 40 or at 43


def test_events_agree_with_the_gate_on_random_errors():
    rng = np.random.default_rng(4)
    for _ in range(300):
        y = np.repeat(rng.uniform(0, 40, 20), rng.integers(1, 12, 20))
        found = explore.episodes(y.tolist(), 20.0)
        assert (found[0][0] if found else -1) == verdict.lasting(y[:, None] > 20.0)[0]


def test_times_are_the_sample_times(tmp_path):
    d = traced(tmp_path, series([(20, 40)]), 4.2)
    assert (upward(d)["breach"], upward(d)["recovery"]) == (4.2, 8.2)
    assert d["pairs"][0]["change"] == {"across": "safe", "up": "new"} and d["pairs"][0]["gate_new"]


def test_no_recovery_by_the_end(tmp_path):
    assert upward(traced(tmp_path, series([(20, N)]), 4.2))["recovery_says"] == "not by the end"
    e = upward(traced(tmp_path, series([(20, N - 3)]), 4.2))
    assert e["recovery"] is None and "under a second" in e["recovery_says"]


def test_a_second_breach_is_shown(tmp_path):
    e = upward(traced(tmp_path, series([(20, 40), (60, 80)]), 4.2))
    assert e["again"] == [[12.2, 16.2]] and "out again at 12.2 s" in e["recovery_says"]


def test_samples_that_contradict_the_recording_are_refused(tmp_path):
    with pytest.raises(ValueError, match="disagree"):
        traced(tmp_path, series([(21, 40)]), 4.2)
    with pytest.raises(ValueError, match="disagree"):
        traced(tmp_path, series([(20, 40)]), None)


# --- unknowns

def test_a_1_hz_replay_never_yields_an_event(tmp_path):
    a = put(tmp_path / "a", [flight()])
    b = put(tmp_path / "b", [flight(up=4.2)], replays={"c#1": replay(up=30.0)})  # beyond the limit at every coarse sample
    e = upward(page_data(a, b))
    assert e["breach"] == 4.2  # the recording's own 5 Hz figure, not 1.0
    assert e["recovery"] is None and "too coarse" in e["recovery_says"]
    b = put(tmp_path / "b", [flight(across=4.2)], replays={"c#1": replay(up=30.0)})
    assert upward(page_data(a, b))["state"] == "safe"  # what the gate judged stands; the replay does not overrule it
    b = put(tmp_path / "b", [flight(across=4.2, unsafe_vertical=None, unsafe_vertical_at_s=None, misled_vertical=None)],
            replays={"c#1": replay(up=30.0)})
    d = page_data(a, b)
    assert (upward(d)["state"], upward(d)["breach"], upward(d)["sure"], d["pairs"][0]["change"]["up"]) == ("unknown", None, None, "unknown")
    assert d["pairs"][0]["sides"][1]["up_bound"] is None


def test_a_flight_without_samples_says_so(tmp_path):
    d = page_data(put(tmp_path / "a", [flight()]), put(tmp_path / "b", [flight(up=4.2)]))
    s = d["pairs"][0]["sides"]
    assert s[0]["rate"] == 0 and "no replay was kept" in s[0]["source"]
    assert "no samples were kept" in upward(d)["recovery_says"]


def test_a_crash_is_unknown_on_both_axes_and_still_fails_the_gate(tmp_path):
    d = page_data(put(tmp_path / "a", [flight()], {"c#1": {}}), put(tmp_path / "b", [flight(**CRASH)], {"c#1": None}))
    p = d["pairs"][0]
    assert set(p["change"].values()) == {"unknown"} and p["crash"] and p["gate_new"]
    assert "crashed" in explore.render(d)


def test_a_recording_older_than_the_vertical_verdict(tmp_path):
    f = flight(across=4.2)
    for k in ("unsafe_vertical", "misled_vertical", "unsafe_vertical_at_s", "unsafe_either"):
        del f[k]
    d = page_data(*(put(tmp_path / x, [f], limit_vertical_m=None) for x in "ab"))
    assert d["pairs"][0]["change"] == {"across": "both", "up": "unknown"}
    assert "no vertical limit was recorded" in explore.render(d)
    with pytest.raises(ValueError, match="vertical"):
        page_data(tmp_path / "a", put(tmp_path / "new", [flight(across=4.2)]))


# --- malformed data

JUNK = (None, True, -1, 1e999, "x", "", [], {}, [None], 10 ** 400)


def test_damaged_recordings_are_refused_or_shown_but_never_crash(tmp_path):
    a = put(tmp_path / "a", [flight(), flight("2", across=4.2)])
    good = json.loads((a / "recording.json").read_text())
    b = put(tmp_path / "b", good["flights"], replays={"c#2": replay(60.0)})
    refused = 0
    for where in [()] + [("flights", 1)]:
        for k in (good if not where else good["flights"][1]):
            for junk in ("drop", *JUNK):
                x = copy.deepcopy(good)
                at = x["flights"][1] if where else x
                if junk == "drop":
                    del at[k]
                else:
                    at[k] = junk
                (b / "recording.json").write_text(json.dumps(x))
                try:
                    explore.render(page_data(a, b))
                except ValueError:
                    refused += 1
    assert refused > 150


@pytest.mark.parametrize("damage", [
    lambda s: s.pop("q"), lambda s: s["t"].pop(), lambda s: s["t"].__setitem__(3, 4.2), lambda s: s["p"].__setitem__(3, [1, 2]),
    lambda s: s["q"].__setitem__(3, [1, 2, None]), lambda s: s["scale"].__setitem__(3, "5"), lambda s: s.pop("on")])
def test_damaged_replays_are_refused(tmp_path, damage):
    s = copy.deepcopy(replay(60.0))
    damage(s)
    with pytest.raises(ValueError):
        explore.load(put(tmp_path / "a", [flight(across=4.2)], replays={"c#1": s}))


@pytest.mark.parametrize("damage, says", [
    (lambda x: x.update(hz=1), "events need 5 Hz"), (lambda x: x.update(recording_sha256="0"), "different recording"),
    (lambda x: x["flights"].clear(), "exactly the recorded flights"), (lambda x: x["flights"]["c#1"]["up"].pop(), "needs 100 samples"),
    (lambda x: x["flights"]["c#1"].pop("up_bound"), "needs 100 samples"), (lambda x: x["flights"].update({"c#1": None}), "crashed"),
    (lambda x: x["flights"]["c#1"]["up"].__setitem__(3, -1), "at least 0"), (lambda x: x.update(samples="many"), "malformed"),
    (lambda x: x["flights"]["c#1"]["across"].__setitem__(4, 70.0), "disagrees with the recorded replay at 1 s")])
def test_damaged_traces_are_refused(tmp_path, damage, says):
    a = put(tmp_path / "a", [flight(across=0.2)], {"c#1": {"across": [60.0] * N, "up": [0.0] * N}}, {"c#1": replay(60.0)})
    explore.load(a)
    x = json.loads((a / "traces.json").read_text())
    damage(x)
    (a / "traces.json").write_text(json.dumps(x))
    with pytest.raises(ValueError, match=says):
        explore.load(a)


def test_a_missing_trace_sample_is_a_gap_not_a_zero(tmp_path):
    y = series([(20, 40)])
    y[42] = None
    d = traced(tmp_path, y, 4.2)
    assert upward(d)["recovery_says"] == "unknown: samples are missing"
    assert d["pairs"][0]["sides"][1]["up"][42] is None


def test_the_command_reports_errors_without_a_traceback(tmp_path, capsys):
    a = put(tmp_path / "a", [flight()])
    for text in ("{", "[]", '{"format": NaN}', "[" * 100000):
        (a / "replays.json").write_text(text)
        assert explore.main(["build", str(a), str(a), "--out", str(tmp_path / "x.html")]) == 1
        assert capsys.readouterr().err.startswith("error: ")
    assert explore.main(["build", str(tmp_path / "none"), str(a), "--out", str(tmp_path / "x.html")]) == 1
    assert not (tmp_path / "x.html").exists()


# --- the page

def test_the_page_is_self_contained_and_escapes_labels(tmp_path):
    bad = "</script><script>alert(1)</script>"
    a, b = (put(tmp_path / x, [flight()], {"c#1": {}}, label=bad) for x in "ab")
    page = explore.render(page_data(a, b))
    assert page.count("<script") == 2 and "alert(1)</script>" not in page
    assert not re.search(r"(src|href)=|https?://(?!www\.w3\.org/2000/svg)", page)
    assert "default-src 'none'" in page


def test_every_control_has_a_name_and_a_key(tmp_path):
    page = explore.render(page_data(*(put(tmp_path / x, [flight()], {"c#1": {}}) for x in "ab")))
    for i in ("f-across", "f-up", "f-case", "f-gate"):
        assert re.search(r"<label[^>]*>[^<]*<(select|input)[^>]*id=\"%s\"" % i, page)
    assert 'label for="tick"' in page
    for key in ("ArrowLeft", "ArrowRight", "Home", "End", "'['", "']'", "e.key===' '"):
        assert key in page


# --- flying again

def test_trace_reproduces_a_real_recording_and_refuses_any_other(tmp_path):
    spec = "dead_reckoning"
    cases, seeds = ("slow_drift",), ("200000",)
    rec, replays = gate.recording("x", spec, gate.source_hash(spec), cases, seeds, 50.0, lambda logs: (explore.drive(spec, l) for l in logs))
    out = tmp_path / "r"
    gate.save(out, rec, replays)
    before = (out / "recording.json").read_bytes()
    x = explore.trace(out, spec, say=lambda s: None)
    row, s = rec["flights"][0], x["flights"]["slow_drift#200000"]
    assert (out / "recording.json").read_bytes() == before
    assert abs(max(s["across"]) - row["worst_m"]) < 0.006 and x["samples"] == 2250
    explore.render(page_data(out, out))
    with pytest.raises(ValueError, match="already exists"):
        explore.trace(out, spec)
    (out / "traces.json").unlink()
    with pytest.raises(ValueError, match="recorded with"):
        explore.trace(out, "other")
    rec["flights"][0]["worst_m"] += 0.01
    gate.save(out, rec, replays)
    with pytest.raises(ValueError, match="different worst_m"):
        explore.trace(out, spec, say=lambda s: None)
    assert not (out / "traces.json").exists()


# --- the actual pairs

@pytest.fixture(scope="module")
def pair_root(tmp_path_factory):
    if PAIRS:
        return Path(PAIRS)
    root = tmp_path_factory.mktemp("pairs")
    with zipfile.ZipFile(Path(__file__).resolve().parents[1] / "docs/data/explorer-pairs.zip") as archive:
        archive.extractall(root)
    return root


@pytest.fixture(scope="module")
def pair(pair_root):
    return [explore.load(pair_root / "traced" / x) for x in ("Ungated", "FilterpyEKF")]


def test_actual_events_match_the_recorded_verdicts(pair):
    d = explore.explore(*pair)
    assert len(d["pairs"]) == 18
    assert [p["key"] for p in d["pairs"] if p["change"]["up"] == "new"] == ["jump:size=300#200001", "jump:size=300#200002", "jump:size=300#200005"]
    assert [p["key"] for p in d["pairs"] if p["change"]["up"] == "new"] == [p["key"] for p in d["pairs"] if p["gate_new"]]
    for side, (rec, _, traces) in enumerate(pair):
        for p, row in zip(d["pairs"], rec["flights"]):
            s = traces["flights"][p["key"]]
            for axis, limit, at in (("across", 50.0, "unsafe_at_s"), ("up", 20.0, "unsafe_vertical_at_s")):
                bad = np.array(s[axis]) > limit  # worked out again here, without explore's own code
                runs = lambda m: [k for k in range(len(m) - 5) if m[k:k + 6].all()]
                first = runs(bad)
                assert (round((first[0] + 1) / 5, 1) if first else None) == row[at] == p["sides"][side]["events"][axis]["breach"]
                back = [k for k in runs(~bad) if first and k > first[0]]
                assert p["sides"][side]["events"][axis]["recovery"] == (round((back[0] + 1) / 5, 1) if back else None)
                sure = bad & (np.array(s[axis + "_bound"]) < limit)
                assert bool(runs(sure)) == row["misled" if axis == "across" else "misled_vertical"]
            assert math.isclose(max(s["across"]), row["worst_m"], abs_tol=0.0051)


def test_actual_pairs_without_traces_admit_what_they_cannot_say(pair):
    d = explore.explore(*[(a, b, None) for a, b, _ in pair])
    full = explore.explore(*pair)
    for p, q in zip(d["pairs"], full["pairs"]):
        assert p["change"] == q["change"]
        for s, t in zip(p["sides"], q["sides"]):
            assert s["up_bound"] is None and s["rate"] in (0, 1)
            for axis in ("across", "up"):
                assert s["events"][axis]["breach"] == t["events"][axis]["breach"] and s["events"][axis]["recovery"] is None


def test_actual_legacy_pair_is_unknown_up_and_down(pair_root):
    d = page_data(*(pair_root / "legacy" / x for x in ("Ungated", "FilterpyEKF")))
    assert len(d["pairs"]) == 18 and {p["change"]["up"] for p in d["pairs"]} == {"unknown"}
    assert sum(p["change"]["across"] == "fixed" for p in d["pairs"]) == 2


def test_actual_page_is_reproducible(pair, pair_root):
    again = [explore.load(pair_root / "traced" / x) for x in ("Ungated", "FilterpyEKF")]
    assert explore.render(explore.explore(*pair)) == explore.render(explore.explore(*again))


def test_contradictory_confidence_is_rejected(tmp_path):
    a = put(tmp_path / "a", [flight(up=4.2)], {"c#1": {"up": series([(20, 40)])}})
    with pytest.raises(ValueError, match="contradicts misled_vertical"):
        page_data(a, a)


def test_cli_preserves_input_and_builds_standalone_page(tmp_path):
    from deadreckon.bench.cli import main
    a = put(tmp_path / "a", [flight()])
    source = a / "recording.json"
    original = source.read_bytes()
    args = ["explore", "build", str(a), str(a), "--out"]
    assert main(args + [str(source)]) == 1
    assert source.read_bytes() == original
    page = tmp_path / "new.html"
    assert main(args + [str(page)]) == 0
    assert "Release regression explorer" in page.read_text(encoding="utf-8")
