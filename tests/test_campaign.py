import json

import numpy as np
import pytest

from deadreckon import threats
from deadreckon.bench import campaign, campaign_report as check, mix, verdict
from deadreckon.rng import Stream


@pytest.fixture(scope="module", autouse=True)
def small():
    """Blocks of three seeds, so that a test can fly a few."""
    was = campaign.SEEDS, campaign.RUNS
    campaign.SEEDS, campaign.RUNS = 3, 15
    yield
    campaign.SEEDS, campaign.RUNS = was


def inline(monkeypatch):
    """Runs the workers in this process, where the smaller block size applies."""
    from concurrent.futures import Future

    class Pool:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def submit(self, f, x):
            r = Future()
            r.set_result(f(x))
            return r
        def map(self, f, xs, chunksize=1): return [f(x) for x in xs]
    monkeypatch.setattr(campaign, "ProcessPoolExecutor", Pool)
    monkeypatch.setattr(check, "ProcessPoolExecutor", Pool)


def test_plans_are_fixed_valid_and_cover_every_family():
    seen, texts = set(), set()
    for b in range(300):
        p = campaign.plan("x", b)
        assert p == campaign.plan("x", b) and len(p["scenarios"]) == 5 and len(set(p["seeds"])) == 3
        texts.update(p["scenarios"][1:])
        for i, text in enumerate(p["scenarios"]):
            th = threats.get(text)
            assert threats.spec.canonical(text) == text and th.conditions == threats.get(p["scenarios"][0]).conditions
            seen.update(th.parts)
            assert (set(th.parts) == {"flight"}) == (i == 0)
    assert seen == set(mix.FAULTS) | {"flight"} and len(texts) == 1200


def test_lasting_needs_a_whole_second():
    bad = np.zeros((50, 3), bool)
    bad[10:15, 0] = bad[10:16, 1] = bad[44:, 2] = True
    assert verdict.lasting(bad).tolist() == [-1, 10, 44]


def test_interrupted_campaign_ends_the_same(tmp_path, monkeypatch):
    inline(monkeypatch)
    quiet = lambda *a, **k: None
    campaign.run(tmp_path / "whole", 60, "t", workers=1, say=quiet)
    campaign.run(tmp_path / "parts", 30, "t", workers=1, say=quiet)
    with open(tmp_path / "parts" / "blocks.jsonl", "a") as f:
        f.write('{"block": 2, "filt')  # the machine died here
    m = campaign.run(tmp_path / "parts", 60, "t", workers=1, say=quiet)
    a, b = (check.summarise(json.loads((tmp_path / d / "campaign.json").read_text()), campaign.finished(tmp_path / d))
            for d in ("whole", "parts"))
    assert a["blocks_sha256"] == b["blocks_sha256"] and a["runs"] == b["runs"] == 60 and len(m["sessions"]) == 2
    assert sum(k["unsafe"]["runs"] for f in a["filters"].values() for k in f["kinds"].values()) == 60
    with pytest.raises(ValueError, match="limit_m"):
        campaign.run(tmp_path / "parts", 60, "t", limit=20, workers=1, say=quiet)

    x = check.verify(tmp_path / "parts", 2, 2, say=quiet)
    assert x["agreed"] == len(x["runs"]) >= 3 and x["hashes_checked"] >= 1


def test_a_wrong_result_is_caught(tmp_path, monkeypatch):
    inline(monkeypatch)
    quiet = lambda *a, **k: None
    campaign.run(tmp_path, 15, "t", workers=1, say=quiet)
    row = json.loads((tmp_path / "blocks.jsonl").read_text())
    row["unsafe"] = "".join("10"[int(c)] for c in row["unsafe"])
    row.pop("row_sha256")
    row["row_sha256"] = campaign._digest(row)  # an internally consistent, incorrect result
    (tmp_path / "blocks.jsonl").write_text(json.dumps(row) + "\n")
    assert check.verify(tmp_path, 1, 2, say=quiet)["disagreed"]


def test_the_report_comes_from_the_runs_and_its_cases_can_be_flown_again(tmp_path, monkeypatch):
    from deadreckon.bench import cases, cli
    inline(monkeypatch)
    campaign.run(tmp_path, 60, "report-test", workers=1, say=lambda *a, **k: None)
    assert cli.main(["campaign", "report", "--out", str(tmp_path)]) == 0
    page, s = ((tmp_path / name).read_text(encoding="utf-8") for name in ("report.html", "summary.json"))
    s = json.loads(s)
    assert f"{s['runs']:,} runs" in page and "None is an autopilot flight" in page and s["blocks_sha256"] in page
    files = sorted((tmp_path / "cases").glob("*.json"))
    assert files and cases.reproduce(files[0], say=lambda *a: None) == 0


def test_no_failures_is_not_a_certainty():
    x = np.zeros((10, 25), bool)
    r = check._share(x, ~x)
    assert r["rate"] == 0 and r["ci95"][0] == 0 and 0.2 < r["ci95"][1] < 0.35


def test_read_only_and_partial_recovery(tmp_path, monkeypatch):
    inline(monkeypatch)
    quiet = lambda *a, **k: None
    campaign.run(tmp_path, 30, "commit", workers=1, say=quiet)
    path = tmp_path / "blocks.jsonl"
    first, second = path.read_bytes().splitlines(keepends=True)
    for damaged in (first + b"not-json\n" + second, first, first + second[:-10],
                    first + second.replace(b'"block":1', b'"block":2')):
        path.write_bytes(damaged)
        with pytest.raises(ValueError):
            campaign.run(tmp_path, 30, "commit", workers=1, say=quiet)
        assert path.read_bytes() == damaged
    path.write_bytes(first + second + b'{"unfinished":')
    before = path.read_bytes()
    assert len(campaign.finished(tmp_path)) == 2
    assert path.read_bytes() == before
    campaign.run(tmp_path, 30, "commit", workers=1, say=quiet)
    assert path.read_bytes() == first + second


def test_lock_and_unknown_records_are_refused(tmp_path):
    with campaign._writer(tmp_path):
        with pytest.raises(ValueError, match="already running"):
            campaign.run(tmp_path, 30, workers=1)
    (tmp_path / "blocks.jsonl").write_bytes(b"{}\n")
    with pytest.raises(ValueError, match="without their original manifest"):
        campaign.run(tmp_path, 30)


def test_atomic_save(tmp_path):
    p = tmp_path / "campaign.json"
    campaign.write_json(p, {"ok": 1})
    with pytest.raises(ValueError):
        campaign.write_json(p, {"ok": np.nan})
    assert json.loads(p.read_text()) == {"ok": 1}


def test_replay_sample_is_stable_and_without_replacement():
    rows = [{"block": k, "unsafe": "011" * (campaign.RUNS // 3)} for k in range(4)]
    subset = check.sample(rows, "test", 13, 7)
    assert subset == check.sample(rows[::-1], "test", 13, 7)
    assert len({(r["block"], i) for r, i in subset}) == 20
    assert sum(r["unsafe"][i] == "1" for r, i in subset) == 13
    with pytest.raises(ValueError):
        check.sample(rows, "test", 0, 0)


def test_a_failed_block_does_not_hide_completed_results(tmp_path, monkeypatch):
    inline(monkeypatch)
    from concurrent.futures import Future
    pool = campaign.ProcessPoolExecutor
    submit = pool.submit

    def error(self, f, args):
        if args[1] != 0:
            return submit(self, f, args)
        x = Future()
        x.set_exception(ArithmeticError("bad covariance"))
        return x

    monkeypatch.setattr(pool, "submit", error)
    with pytest.raises(ValueError, match="failed blocks"):
        campaign.run(tmp_path, 30, workers=1)
    assert [r["block"] for r in campaign.finished(tmp_path)] == [1]
    m = json.loads((tmp_path / "campaign.json").read_text())
    assert m["state"] == "incomplete" and m["sessions"][0]["errors"][0]["block"] == 0
    monkeypatch.setattr(pool, "submit", submit)
    m = campaign.run(tmp_path, 30, workers=1)
    assert m["state"] == "complete" and m["committed_blocks"] == 2
    assert m["sessions"][1]["blocks"] == 1
