"""The opt-in recovery comparison: how a flight ended, and never a guess where samples are missing.

The last group reads the actual FilterPy pairs: the same archived fixtures used by the explorer.
"""
import copy
import itertools
import json
import random
import re
from pathlib import Path

import pytest

from deadreckon.bench import explore, gate, recovery
from test_release_explorer import CRASH, N, pair_root, flight, put, series

OUT, IN = 30.0, 1.0


def vertical(tmp_path, old, new):
    """The vertical pair for one flight whose two versions have these errors."""
    return next(p for p in compared(tmp_path, [old], [new])["pairs"] if p["axis"] == "vertical")


def folder(path, ys):
    rows, traces = [], {}
    for i, y in enumerate(ys):
        k = None if y is None else explore.episodes(y, 20.0)
        at = round((k[0][0] + 1) / 5, 1) if k and k[0][0] is not None else None
        rows.append(flight(str(i), **CRASH) if y is None else flight(str(i), up=at))
        traces[f"c#{i}"] = None if y is None else {"up": y, "up_bound": [100.0] * N}
    return put(path, rows, traces)


def compared(tmp_path, old, new):
    return recovery.compare(explore.load(folder(tmp_path / "a", old)), explore.load(folder(tmp_path / "b", new)))


# --- endings

@pytest.mark.parametrize("spans, ending, back", [
    ([], "never left", None), ([(20, 25)], "never left", None), ([(20, 26)], "recovered", 5.4),
    ([(20, 40)], "recovered", 8.2), ([(20, 40), (60, 80)], "relapsed, then recovered", 16.2),
    ([(20, N)], "outside at the end", None), ([(20, 40), (60, N)], "relapsed, and outside at the end", None),
    ([(20, N - 6)], "recovered", 19.0), ([(20, N - 5)], "outside at the end", None),  # inside at the end, but not for a second
    ([(20, 40), (N - 5, N)], "recovered", 8.2), ([(20, 40), (N - 6, N)], "relapsed, and outside at the end", None)])
def test_how_a_flight_ended(spans, ending, back):
    x = recovery.one(series(spans), 20.0, N)
    assert (x["ending"], x["recovered_at_s"]) == (ending, back)


def test_exactly_at_the_limit_is_inside():
    assert recovery.one(series([(20, N)], bad=20.0), 20.0, N)["ending"] == "never left"
    y = series([(20, 40)])
    y[40:] = [20.0] * (N - 40)  # comes back to the limit itself and stays there
    x = recovery.one(y, 20.0, N)
    assert (x["ending"], x["recovered_at_s"], x["outside_s"]) == ("recovered", 8.2, [4.0, 4.0])
    y[40:] = [20.0000001] * (N - 40)
    assert recovery.one(y, 20.0, N)["ending"] == "outside at the end"


@pytest.mark.parametrize("dip, ending, brief", [(1, "outside at the end", 1), (5, "outside at the end", 1), (6, "relapsed, and outside at the end", 0)])
def test_a_brief_return_is_not_a_recovery(dip, ending, brief):
    y = series([(20, 50), (50 + dip, N)])
    x = recovery.one(y, 20.0, N)
    assert (x["ending"], x["brief_returns"]) == (ending, brief)
    assert x["outside_s"] == [(N - 20 - dip) / 5] * 2  # though the time inside is still counted as inside


def test_missing_samples_against_every_way_of_filling_them():
    rng, known = random.Random(5), 0
    for _ in range(400):
        m = [k // 7 % 2 == 1 if rng.random() < 0.93 else rng.random() < 0.5 for k in range(40)]
        at = rng.randrange(0, 34)
        holes = sorted(rng.sample(range(at, at + 6), 4))
        want = set()
        for fill in itertools.product((False, True), repeat=4):
            for k, v in zip(holes, fill):
                m[k] = v
            want |= recovery.endings(m)
            assert len(recovery.endings(m)) == 1
            e = explore.episodes([OUT if v else IN for v in m], 20.0)  # the explorer's own events tell the same story
            assert recovery.endings(m) == {(bool(e) and e[-1][1] == -1, min(2, len(e)))}
        for k in holes:
            m[k] = None
        assert recovery.endings(m) == want
        known += len(want) == 1
    assert 50 < known < 350


# --- pairs

NEVER, BACK, RELAPSE, STUCK = series(), series([(20, 40)]), series([(20, 40), (60, 80)]), series([(20, N)])


@pytest.mark.parametrize("old, new, result", [
    (BACK, STUCK, "worse"), (STUCK, BACK, "better"), (BACK, RELAPSE, "worse"), (RELAPSE, BACK, "better"), (RELAPSE, STUCK, "worse"),
    (NEVER, STUCK, "worse"), (NEVER, BACK, "same"), (STUCK, STUCK, "same"), (BACK, BACK, "same"), (STUCK, RELAPSE, "better")])
def test_which_change_counts(tmp_path, old, new, result):
    assert vertical(tmp_path, old, new)["result"] == result


def test_a_slower_recovery_is_reported_and_not_a_failure(tmp_path):
    p = vertical(tmp_path, BACK, series([(20, 60)]))
    assert (p["result"], p["later_s"], p["extra_outside_s"]) == ("same", [4.0, "exactly"], [4.0, 4.0])


def test_a_flight_cut_off_by_the_end_gives_only_a_lower_bound(tmp_path):
    p = vertical(tmp_path, BACK, STUCK)
    assert (p["later_s"], p["watched_after_fault_s"]) == ([11.8, "at least"], 10.0)
    assert vertical(tmp_path, STUCK, STUCK)["later_s"] is None
    r = compared(tmp_path, [STUCK], [STUCK])
    assert r["outcome"] == "pass" and r["summary"]["vertical"]["all"]["both_outside_at_end"] == 1


def holed(y, a, b):
    return y[:a] + [None] * (b - a) + y[b:]


def test_a_gap_matters_only_if_it_could_change_the_answer(tmp_path):
    p = vertical(tmp_path, BACK, holed(BACK, 60, 65))  # five missing samples cannot hide a second
    assert (p["result"], p["extra_outside_s"]) == ("same", [0.0, 1.0])
    assert vertical(tmp_path, BACK, holed(BACK, 60, 66))["result"] == "unknown"      # six can
    assert vertical(tmp_path, BACK, holed(STUCK, 40, 60))["result"] == "worse"       # out at the end whatever they held
    p = vertical(tmp_path, BACK, holed(STUCK, 40, 60))
    assert p["candidate"]["ending"] is None and p["later_s"] == [11.8, "at least"]
    assert "outside at the end, after a gap now" in recovery.why(p)
    assert vertical(tmp_path, BACK, holed(STUCK, 90, N))["result"] == "unknown"      # the end itself is missing
    assert vertical(tmp_path, holed(BACK, 60, 66), BACK)["result"] == "unknown"      # a gap in the baseline counts too
    assert vertical(tmp_path, RELAPSE, holed(BACK, 60, 66))["result"] == "unknown"   # better, or the same
    assert vertical(tmp_path, STUCK, holed(BACK, 60, 66))["result"] == "better"      # whichever it was


def test_a_crash_or_a_missing_trace_is_never_a_pass(tmp_path):
    r = compared(tmp_path, [BACK, BACK], [BACK, None])
    assert (r["outcome"], len(r["unknown"])) == ("inconclusive", 2)
    (tmp_path / "b" / "traces.json").unlink()
    r = recovery.compare(explore.load(tmp_path / "a"), explore.load(tmp_path / "b"))
    assert r["outcome"] == "inconclusive" and {p["result"] for p in r["pairs"]} == {"unknown"}


def test_whole_seed_intervals_and_unknowns(tmp_path):
    s = compared(tmp_path, [BACK] * 4, [BACK, BACK, STUCK, STUCK])["summary"]["vertical"]["all"]
    assert s["ended_outside_change"]["mean"] == [0.5, 0.5] and s["ended_outside_change"]["ci95"] == [0.0, 1.0]
    assert s["extra_outside_s"]["mean"] == [6.0, 6.0]
    wide = compared(tmp_path, [BACK] * 4, [BACK, holed(STUCK, 90, N), STUCK, STUCK])["summary"]["vertical"]["all"]
    assert wide["ended_outside_change"]["mean"] == [0.5, 0.75] and wide["unknown"] == 1
    alike = compared(tmp_path, [BACK] * 4, [STUCK] * 4)
    assert alike["summary"]["vertical"]["all"]["ended_outside_change"]["seeds_all_alike"]
    assert "every seed changed alike" in recovery.text(alike)


# --- the command

def run(capsys, *args):
    code = recovery.main([str(a) for a in args])
    return code, capsys.readouterr()


@pytest.mark.parametrize("old, new, ci", [([BACK], [BACK], 0), ([BACK], [STUCK], 5), ([BACK], [holed(BACK, 60, 66)], 6),
                                          ([BACK, BACK], [STUCK, holed(BACK, 60, 66)], 5)])
def test_exit_codes(tmp_path, capsys, old, new, ci):
    a, b, out = folder(tmp_path / "a", old), folder(tmp_path / "b", new), tmp_path / "out"
    assert run(capsys, a, b, "--out", out)[0] == 0  # without --ci it only reports
    code, said = run(capsys, a, b, "--out", out, "--ci")
    assert code == ci and f"(exit {ci})" in said.out
    r = json.loads((out / "recovery.json").read_text(encoding="utf-8"))
    assert r["outcome"] == {0: "pass", 5: "fail", 6: "inconclusive"}[ci]


def test_errors_are_exit_1_and_write_nothing(tmp_path, capsys):
    a, b = folder(tmp_path / "a", [BACK]), folder(tmp_path / "b", [STUCK])
    good = json.loads((b / "traces.json").read_text(encoding="utf-8"))
    x = copy.deepcopy(good)
    x["flights"]["c#0"]["up"].pop()
    (b / "traces.json").write_text(json.dumps(x))
    code, said = run(capsys, a, b, "--out", tmp_path / "out", "--ci")
    assert code == 1 and said.err.startswith("error: ") and not (tmp_path / "out").exists()


def test_the_release_gate_keeps_its_answers(tmp_path, capsys):
    """A flight unsafe in both versions that stops recovering passes `gate compare`, before and after this module."""
    a, b = folder(tmp_path / "a", [BACK]), folder(tmp_path / "b", [STUCK])
    c = gate.compare(gate.load(a)[0], gate.load(b)[0])
    assert c["overall"]["introduced_any"] == [] and c["overall"]["still_unsafe_either"] == 1
    assert "recovery" not in Path(gate.__file__).read_text(encoding="utf-8")


def test_the_page_is_offline_and_tells_every_drawn_flight_in_words(tmp_path):
    bad = "</script><b>x"
    a, b = (put(tmp_path / x, [flight(up=4.2)], {"c#1": {"up": y, "up_bound": [100.0] * N}}, label=bad) for x, y in (("a", BACK), ("b", holed(STUCK, 40, 50))))
    old, new = explore.load(a), explore.load(b)
    page = recovery.render(recovery.compare(old, new), old, new)
    assert not re.search(r"(src|href)=|https?://", page) and "default-src 'none'" in page and "<b>x" not in page
    assert "aria-label='c#1, vertical." in page and "still out" in page and "url(#gap)" in page


# --- the actual pairs

@pytest.fixture(scope="module")
def pair(pair_root):
    return [explore.load(pair_root / "traced" / x) for x in ("Ungated", "FilterpyEKF")]


SIX = [[f"altitude:speed=0.5#{s}", "vertical"] for s in range(200000, 200006)]


def test_the_six_flights(pair):
    r = recovery.compare(*pair)
    assert r["outcome"] == "fail" and r["worse"] == SIX and r["unknown"] == []
    for p in (p for p in r["pairs"] if p["result"] == "worse"):
        old, new = (t["flights"][p["flight"]]["up"] for _, _, t in pair)  # from here on, the samples alone
        off = int(5 * p["fault_s"][1])
        assert min(new[off:]) > 90 and new[-1] == max(new)                # never nearer than 90 m again, and farthest at the end
        assert all(b > a for a, b in zip(new[off + 5::50], new[off + 55::50]))  # still growing, every 10 s
        assert max(old[-20:]) < 20                                        # the old version was inside for the last 4 s at least
        assert p["watched_after_fault_s"] >= 47


def test_the_reverse_and_the_same_version_twice(pair):
    old, new = pair
    r = recovery.compare(new, old)
    assert r["outcome"] == "pass" and [[p["flight"], p["axis"]] for p in r["pairs"] if p["result"] == "better"] == SIX
    forward = recovery.compare(old, new)["summary"]["vertical"]["all"]["extra_outside_s"]["mean"]
    assert r["summary"]["vertical"]["all"]["extra_outside_s"]["mean"] == [-forward[0], -forward[1]]
    for x in pair:
        same = recovery.compare(x, x)
        assert same["outcome"] == "pass" and {p["result"] for p in same["pairs"]} == {"same"}
        assert all(p["extra_outside_s"] == [0.0, 0.0] for p in same["pairs"])


def test_the_older_pair_is_inconclusive(pair_root):
    r = recovery.compare(*(explore.load(pair_root / "legacy" / x) for x in ("Ungated", "FilterpyEKF")))
    assert r["outcome"] == "inconclusive" and len(r["unknown"]) == 36
