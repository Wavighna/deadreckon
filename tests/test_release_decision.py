"""The combined decision: no part's good news may hide another part's bad news, or the lack of any.

The last group reads the actual FilterPy pairs: set DEADRECKON_EXPLORER_PAIRS as for tests/test_release_explorer.py.
"""
import ast
import copy
import json
import re
import shutil
from pathlib import Path

import pytest

from deadreckon.bench import decision, explore
from test_release_explorer import N, pair_root, flight, put, series

NEVER, BACK, STUCK = series(), series([(20, 40)]), series([(20, N)])


def holed(y, a, b):
    return y[:a] + [None] * (b - a) + y[b:]


def bundle(path, ups, across=None, **kw):
    """A folder whose recording says exactly what its samples do. None is a crash."""
    rows, traces = [], {}
    for i, up in enumerate(ups):
        same = {"replay_sha256": f"{i:064x}"}
        if up is None:
            rows.append(flight(str(i), **{**same, "status": "crashed", "unsafe": True, "misled": False, "unsafe_vertical": None, "misled_vertical": None}))
            traces[f"c#{i}"] = None
            continue
        flat = [60.0 if v and v > 20 else 1.0 for v in across[i]] if across else [1.0] * N
        at = [round((e[0][0] + 1) / 5, 1) if e and e[0][0] is not None else None for e in (explore.episodes(flat, 50.0), explore.episodes(up, 20.0))]
        rows.append(flight(str(i), at[0], at[1], **same, misled=at[0] is not None, misled_vertical=at[1] is not None, worst_m=max(flat), worst_vertical_m=max(v for v in up if v is not None)))
        traces[f"c#{i}"] = {"across": flat, "up": up, "across_bound": [5.0] * N, "up_bound": [5.0] * N}
    return put(path, rows, traces, **{"source_sha256": "5" * 64, **kw})


def decide(tmp_path, old, new, **kw):
    return decision.decide(bundle(tmp_path / "a", old), bundle(tmp_path / "b", new), **kw)[0]


def rebind(folder):
    x = json.loads((folder / "traces.json").read_text(encoding="utf-8"))
    x["recording_sha256"] = explore._digest(folder)
    (folder / "traces.json").write_text(json.dumps(x))


def follow(r, folders):
    """Opens every piece of evidence in the actual files. Returns how many."""
    n = 0
    for f in r["findings"]:
        for e in f["evidence"]:
            side, file = e["file"].split("/")
            path = Path(folders[decision.SIDES.index(side)]) / file
            if e.get("missing"):
                assert not path.exists()
            else:
                assert decision.sha(path.read_bytes()) == e["sha256"] == r["inputs"][e["file"]]
                x = json.loads(path.read_text(encoding="utf-8"))
                for k in e["pointer"].split("/")[1:]:
                    k = k.replace("~1", "/").replace("~0", "~")
                    x = x[int(k)] if isinstance(x, list) else x[k]
                assert x == e["value"]
            n += 1
    return n


# --- outcomes

@pytest.mark.parametrize("old, new, outcome, parts", [
    ([BACK, NEVER], [BACK, NEVER], "pass", (0, 0, 0)),
    ([STUCK], [BACK], "pass", (0, 0, 0)),
    ([NEVER], [BACK], "regression", (3, 0, 3)),                   # a recovery pass does not hide a new breach
    ([BACK], [STUCK], "regression", (0, 5, 0)),                   # nor do two passes hide a lost recovery
    ([BACK], [holed(BACK, 60, 66)], "inconclusive", (0, 6, 4)),
    ([BACK], [holed(BACK, 60, 61)], "inconclusive", (0, 0, 0)),   # one lost sample changes no answer, and is still a gap
    ([BACK, NEVER], [None, NEVER], "regression", (3, 6, 4)),      # the gate counts a crash as a new horizontal failure
    ([NEVER, NEVER], [None, NEVER], "regression", (3, 6, 4)),
    ([NEVER, BACK], [BACK, holed(BACK, 60, 66)], "regression", (3, 6, 3))])
def test_outcomes(tmp_path, old, new, outcome, parts):
    r = decide(tmp_path, old, new)
    assert (r["outcome"], r["exit_code"]) == (outcome, decision.EXIT[outcome])
    assert tuple(r["parts"][k]["exit_code"] for k in ("gate", "recovery", "audit")) == parts
    assert all(c["ok"] for c in r["checks"])
    assert follow(r, (tmp_path / "a", tmp_path / "b")) >= (outcome != "pass")
    assert (outcome == "pass") == (not r["findings"])


def test_evidence_points_at_the_moment_itself(tmp_path):
    r = decide(tmp_path, [NEVER, BACK], [BACK, STUCK])
    fell, stuck = r["findings"]
    assert [e["value"] > 20 for e in fell["evidence"] if "/up/" in e["pointer"]] == [True, True]
    assert fell["evidence"][-2]["pointer"] == "/flights/c#0/up/20" and stuck["evidence"][0]["pointer"] == "/flights/c#1/up/40"
    assert [e["value"] > 20 for e in stuck["evidence"]] == [False, False, True, True]  # recovered, at the end; left, at the end


def test_pointers_escape_names():
    ev = decision.Evidence({"baseline/recording.json": "h"}, [({"flights": [], "a/b~c": [7]}, {}, None)])
    x = ev.at(0, "recording.json", "a/b~c", 0)
    assert x["pointer"] == "/a~1b~0c/0" and x["value"] == 7


def test_a_regression_still_lists_the_gaps(tmp_path):
    r = decide(tmp_path, [NEVER, BACK], [BACK, holed(BACK, 60, 66)])
    assert r["counts"] == {"invalid": 0, "regression": 1, "inconclusive": 2} and "gaps in the evidence as well" in r["headline"]


def test_a_new_horizontal_failure_is_not_paid_for_by_a_vertical_fix(tmp_path):
    a, b = bundle(tmp_path / "a", [BACK], [NEVER]), bundle(tmp_path / "b", [NEVER], [BACK])
    r = decision.decide(a, b)[0]
    assert r["outcome"] == "regression" and [f["axis"] for f in r["findings"]] == ["horizontal"]
    gains, costs = decision.tradeoff(r["directions"][0])
    assert "vertically" in gains[0] and "horizontally" in costs[0]
    assert all(d["regresses"] for d in r["directions"])


def test_the_way_back_mirrors_the_way_there(tmp_path):
    there = decide(tmp_path, [NEVER, BACK, BACK], [BACK, STUCK, BACK])["directions"]
    back = decision.decide(tmp_path / "b", tmp_path / "a")[0]["directions"]
    assert there == back[::-1]


# --- missing, altered and mixed inputs

@pytest.mark.parametrize("side", ["a", "b"])
@pytest.mark.parametrize("file, outcome", [("recording.json", "invalid"), ("replays.json", "invalid"), ("traces.json", "inconclusive")])
def test_a_missing_file_is_never_a_pass(tmp_path, side, file, outcome):
    a, b = bundle(tmp_path / "a", [BACK]), bundle(tmp_path / "b", [BACK])
    (tmp_path / side / file).unlink()
    r, sides = decision.decide(a, b)
    assert r["outcome"] == outcome and f"{'baseline' if side == 'a' else 'candidate'}/{file}" in decision.render(r, sides)
    if outcome == "invalid":
        assert r["findings"][0]["evidence"][0]["missing"]
    follow(r, (a, b))


@pytest.mark.parametrize("linked", [False, True])
def test_a_changed_verdict_is_invalid_and_outranks_everything(tmp_path, linked):
    a, b = bundle(tmp_path / "a", [NEVER, NEVER, BACK]), bundle(tmp_path / "b", [BACK, BACK, STUCK])
    x = json.loads((b / "recording.json").read_text(encoding="utf-8"))
    x["flights"][0].update(unsafe_vertical=False, unsafe_vertical_at_s=None, misled_vertical=False)
    (b / "recording.json").write_text(json.dumps(x))
    if linked:
        rebind(b)
    r, sides = decision.decide(a, b)
    assert r["outcome"] == "invalid" and "no decision" in r["headline"]
    assert any(f["source"] == "audit" for f in r["findings"])
    assert "Timelines" not in decision.render(r, sides)


def test_mixed_bundles_are_invalid(tmp_path):
    a, b = bundle(tmp_path / "a", [BACK]), bundle(tmp_path / "b", [NEVER])
    for name, change in {
            "traces of the other version": lambda c: shutil.copy(a / "traces.json", c / "traces.json"),
            "a recording of the other version": lambda c: shutil.copy(a / "recording.json", c / "recording.json"),
            "other measurements": lambda c: (c / "recording.json").write_text((c / "recording.json").read_text(encoding="utf-8").replace("0" * 64, "1" * 64)),
            "another vertical limit": lambda c: (c / "recording.json").write_text((c / "recording.json").read_text(encoding="utf-8").replace('"limit_vertical_m": 20.0', '"limit_vertical_m": 25.0')),
            "another seed": lambda c: bundle(c, [NEVER], seeds=["9"])}.items():
        c = tmp_path / "c"
        shutil.rmtree(c, ignore_errors=True)
        shutil.copytree(b, c)
        change(c)
        assert decision.decide(a, c)[0]["outcome"] == "invalid", name


def test_the_limits_are_the_askers(tmp_path):
    assert decide(tmp_path, [BACK], [BACK], limits={"across": 50.0, "up": 25.0})["outcome"] == "invalid"


def test_junk_never_crashes_and_never_passes_unnoticed(tmp_path, monkeypatch):
    a, b = bundle(tmp_path / "a", [BACK]), bundle(tmp_path / "b", [BACK])
    # The audit runs in this process here, for speed. test_the_audit_is_a_separate_program covers the real thing.
    from deadreckon.bench import standalone_audit
    monkeypatch.setattr(decision, "run_audit", lambda where, limits, page, auditor: json.loads(json.dumps(
        standalone_audit.audit(where / "baseline", where / "candidate", limits))))
    free = {"label", "estimator", "deadreckon", "python", "numpy", "platform", "wall_s", "false_alarm", "latency_s", "nees", "detection"}
    passed = {}
    for file in ("recording.json", "traces.json"):
        good = json.loads((b / file).read_text(encoding="utf-8"))
        for where in [(k,) for k in good] + [("flights", 0 if file == "recording.json" else "c#0", k) for k in (good["flights"][0] if file == "recording.json" else good["flights"]["c#0"])]:
            for junk in ("drop", None, -1, "x", [], {}, [None]):
                x = copy.deepcopy(good)
                at = x
                for k in where[:-1]:
                    at = at[k]
                if junk != "drop" and at[where[-1]] == junk:
                    continue  # it already said that
                if junk == "drop":
                    del at[where[-1]]
                else:
                    at[where[-1]] = junk
                (b / file).write_text(json.dumps(x))
                if file == "recording.json":
                    rebind(b)
                r, sides = decision.decide(a, b)
                decision.render(r, sides)
                if r["outcome"] == "pass":
                    passed.setdefault(where[-1], []).append(junk)
        (b / file).write_text(json.dumps(good))
        rebind(b)
    assert passed.pop("source_sha256") == ["x"]  # another version's hash is not something the files can refute
    assert set(passed) <= free, passed


def test_a_version_nobody_can_identify_is_not_a_pass(tmp_path):
    a, b = bundle(tmp_path / "a", [BACK]), bundle(tmp_path / "b", [BACK], source_sha256=None)
    r = decision.decide(a, b)[0]
    assert r["outcome"] == "inconclusive" and "candidate recording does not say which source" in r["findings"][0]["text"]


# --- saved results

def saved(tmp_path, a, b, page=None):
    r = decision.decide(a, b)[0]
    out = {}
    for k, p in r["parts"].items():
        out[k] = tmp_path / f"{k}.json"
        out[k].write_text(json.dumps(p["result"]))
    return out


def test_saved_results_must_be_what_the_files_give(tmp_path):
    a, b = bundle(tmp_path / "a", [NEVER, BACK]), bundle(tmp_path / "b", [NEVER, BACK])
    s = saved(tmp_path, a, b)
    r = decision.decide(a, b, saved=s)[0]
    assert r["outcome"] == "pass" and len(r["saved_results"]) == 3
    for name, change in (("gate", lambda x: x["overall"]["introduced"].append("c#0")), ("gate", lambda x: x.update(limit_m=60.0)),
                         ("recovery", lambda x: x["pairs"][0].update(result="better")), ("recovery", lambda x: x["labels"].reverse()),
                         ("audit", lambda x: x.update(outcome="pass", exit_code=0, unknown=["c#1"])), ("audit", lambda x: x["inputs"].update({"baseline/traces.json": "0" * 64}))):
        x = json.loads(s[name].read_text(encoding="utf-8"))
        change(x)
        bad = tmp_path / "bad.json"
        bad.write_text(json.dumps(x))
        r = decision.decide(a, b, saved={**s, name: bad})[0]
        assert r["outcome"] == "invalid" and f"the saved {name} result" in r["findings"][0]["text"]
    # Results of the other direction, of the same data in other bytes, of another kind, unreadable, and absent.
    assert decision.decide(b, a, saved=s)[0]["outcome"] == "invalid"
    assert decision.decide(a, b, saved={"gate": s["audit"]})[0]["outcome"] == "invalid"
    (tmp_path / "bad.json").write_text("{")
    assert decision.decide(a, b, saved={"gate": tmp_path / "bad.json"})[0]["outcome"] == "invalid"
    assert decision.decide(a, b, saved={"gate": tmp_path / "absent.json"})[0]["outcome"] == "invalid"
    (b / "replays.json").write_text("{ }")
    r = decision.decide(a, b, saved=s)[0]
    assert r["outcome"] == "invalid" and "other bytes, or none, for candidate/replays.json" in r["findings"][0]["text"]


# --- the audit

def test_the_audit_is_a_separate_program(tmp_path):
    names = {n.module or "" if isinstance(n, ast.ImportFrom) else n.names[0].name for n in ast.walk(ast.parse(decision.AUDITOR.read_text(encoding="utf-8"))) if isinstance(n, (ast.Import, ast.ImportFrom))}
    assert not any("deadreckon" in n or n in ("numpy", "") for n in names)
    a, b = bundle(tmp_path / "a", [BACK]), bundle(tmp_path / "b", [BACK])
    assert decision.decide(a, b, auditor=tmp_path / "absent.py")[0]["outcome"] == "invalid"
    real = decision.AUDITOR.read_text(encoding="utf-8")
    for name, program in {
            "crashes": "raise SystemExit(70)", "says nothing": "", "exits 0 whatever it found": real.replace("sys.exit(main())", "main(); sys.exit(0)"),
            "sees no recovery": real.replace("back = span(within, early)", "back = (None, None)"),
            "never sees a failure": real.replace('return "unknown"\n    return "new failure"', 'return "unknown"\n    return "safe in both" if new else "new failure"'),
            "forgets a file": real.replace("inputs[role] = hashlib", "inputs['x' if 'replays' in role else role] = hashlib")}.items():
        fake = tmp_path / "fake.py"
        fake.write_text(program, encoding="utf-8")
        assert program != real
        new = bundle(tmp_path / "b", [BACK, STUCK])
        old = bundle(tmp_path / "a", [NEVER, BACK])
        r = decision.decide(old, new, auditor=fake)[0]
        assert r["outcome"] == "invalid", name


def test_a_pass_needs_all_three_parts():
    r = {"parts": {"gate": {"exit_code": 0}, "recovery": {"exit_code": 0}}, "checks": [{"ok": True}]}
    assert decision._conclude(r, [])["outcome"] == "invalid"
    r = {"parts": {k: {"exit_code": 0} for k in ("gate", "recovery", "audit")}, "checks": []}
    assert decision._conclude(r, [])["outcome"] == "invalid"


# --- the command and the page

def run(capsys, *args):
    try:
        code = decision.main([str(a) for a in args])
    except SystemExit as e:
        code = e.code
    return code, capsys.readouterr()


def test_the_command(tmp_path, capsys):
    a, b, out = bundle(tmp_path / "a", [BACK]), bundle(tmp_path / "b", [BACK]), tmp_path / "out"
    assert run(capsys, a, b, "--out", out)[0] == 0
    first = [(out / f).read_bytes() for f in ("decision.json", "decision.html")]
    assert run(capsys, a, b, "--out", out)[0] == 0 and first == [(out / f).read_bytes() for f in ("decision.json", "decision.html")]
    (b / "recording.json").unlink()
    code, said = run(capsys, a, b, "--out", out)
    assert code == 1 and "candidate/recording.json is missing" in said.out
    assert json.loads((out / "decision.json").read_text(encoding="utf-8"))["outcome"] == "invalid"  # the old pass is gone
    assert "Invalid" in (out / "decision.html").read_text(encoding="utf-8")
    assert run(capsys, a, b, "--out", a)[0] == 2
    assert run(capsys, a, b, "--out", out, "--audit", out / "decision.json")[0] == 2
    assert run(capsys, a, b, "--out", out, "--limit", "-1")[0] == 2
    assert run(capsys, a, b)[0] == 2


def test_a_crash_leaves_no_old_pass_behind(tmp_path, capsys, monkeypatch):
    a, b, out = bundle(tmp_path / "a", [BACK]), bundle(tmp_path / "b", [BACK]), tmp_path / "out"
    assert run(capsys, a, b, "--out", out)[0] == 0
    monkeypatch.setattr(decision, "decide", lambda *a, **k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        decision.main([str(a), str(b), "--out", str(out)])
    assert not list(out.iterdir())


def test_the_page_is_offline_safe_and_links_findings_to_evidence(tmp_path):
    bad = "</script><b>x"
    a, b = bundle(tmp_path / "a", [NEVER, BACK], label=bad), bundle(tmp_path / "b", [BACK, STUCK], label=bad)
    r, sides = decision.decide(a, b, note="Why.\n\n<i>Because</i>")
    page = decision.render(r, sides)
    assert not re.search(r"src=|https?://", page) and "<b>x" not in page and "<i>B" not in page and "default-src 'none'" in page
    assert set(re.findall(r"href='#f(\d+)'", page)) == {str(f["id"]) for f in r["findings"]} == set(re.findall(r"id='f(\d+)'", page))
    assert "Nothing here checked it" in page and page.count("Evidence</summary>") == 2
    assert decision.decide(a, b)[0]["findings"] == r["findings"]  # a note changes nothing


def test_installed_audit_matches_standalone():
    standalone = Path(__file__).resolve().parents[1] / "tools/standalone-audit/audit.py"
    assert Path(decision.__file__).with_name("standalone_audit.py").read_bytes() == standalone.read_bytes()


# --- the actual pairs

def ends(r):
    return r["outcome"], r["counts"]["regression"], [r["parts"][k]["exit_code"] for k in ("gate", "recovery", "audit")]


def test_the_actual_pairs(pair_root):
    old, new = (pair_root / "traced" / x for x in ("Ungated", "FilterpyEKF"))
    r = decision.decide(old, new)[0]
    assert ends(r) == ("regression", 9, [3, 5, 3]) and r["counts"]["inconclusive"] == 0 and follow(r, (old, new)) > 30
    back = decision.decide(new, old)[0]
    assert ends(back) == ("regression", 2, [3, 0, 3])  # recovery alone would have passed this
    assert back["directions"] == r["directions"][::-1]
    for x in (old, new):
        same = decision.decide(x, x)[0]
        assert ends(same) == ("pass", 0, [0, 0, 0]) and same["same_evidence_twice"]


def test_the_older_and_the_mixed_pairs(pair_root):
    of = lambda kind, x: pair_root / kind / x
    r = decision.decide(of("legacy", "Ungated"), of("legacy", "FilterpyEKF"))[0]
    assert ends(r) == ("inconclusive", 0, [0, 6, 4]) and follow(r, (of("legacy", "Ungated"), of("legacy", "FilterpyEKF"))) > 36
    r = decision.decide(of("legacy", "FilterpyEKF"), of("legacy", "Ungated"))[0]
    assert ends(r) == ("regression", 2, [3, 6, 4]) and r["counts"]["inconclusive"] > 0
    for a, b in (("legacy", "traced"), ("traced", "legacy")):
        assert decision.decide(of(a, "Ungated"), of(b, "FilterpyEKF"))[0]["outcome"] == "invalid"
