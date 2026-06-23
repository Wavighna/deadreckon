import argparse
import copy
import csv
import hashlib
import json
import shutil
import subprocess

import numpy as np
import pytest

from deadreckon.bench import campaign, campaign_export as export, verdict

SLOT, INDEX = 1, 1


@pytest.fixture(scope="module", autouse=True)
def folder(tmp_path_factory):
    """One real block of two seeds, flown in this process."""
    was = campaign.SEEDS, campaign.RUNS
    campaign.SEEDS, campaign.RUNS = 2, 10
    out = tmp_path_factory.mktemp("campaign")
    row = campaign.fly_block(("export-test", 0, 50.0))
    m = {**campaign._manifest("export-test", 50.0), "sessions": [], "target_blocks": 1, "committed_blocks": 1}
    campaign.write_json(out / "campaign.json", m)
    save_row(out, row)
    yield out
    campaign.SEEDS, campaign.RUNS = was


def save_row(out, row):
    row = {k: v for k, v in row.items() if k != "row_sha256"}
    (out / "blocks.jsonl").write_text(json.dumps({**row, "row_sha256": campaign._digest(row)}) + "\n", encoding="utf-8")


@pytest.fixture
def copied(folder, tmp_path):
    out = tmp_path / "campaign"
    out.mkdir()
    for name in ("campaign.json", "blocks.jsonl"):
        (out / name).write_bytes((folder / name).read_bytes())
    return out


def command(out, save, slot=SLOT, index=INDEX, block=0):
    ap = argparse.ArgumentParser()
    export.add_arguments(ap.add_subparsers(dest="step", required=True))
    a = ap.parse_args(["replay", "--out", str(out), "--block", str(block), "--slot", str(slot), "--index", str(index), "--save", str(save)])
    assert a.step == "replay"
    return export.main(a)


@pytest.fixture(scope="module")
def saved(folder, tmp_path_factory):
    save = tmp_path_factory.mktemp("saved") / "evidence"
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    assert command(folder, save) == 0
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before  # the campaign is only read
    return save


def columns(path):
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    return {k: np.array([float(r[k]) for r in rows]) for k in rows[0]}


def test_the_files_alone_prove_the_verdict(saved, folder):
    receipt = json.loads((saved / "receipt.json").read_text(encoding="utf-8"))
    row = json.loads((folder / "blocks.jsonl").read_text(encoding="utf-8"))
    on_disk = {p.relative_to(saved).as_posix() for p in saved.rglob("*") if p.is_file()}
    assert on_disk == {*receipt["files"], "receipt.json"}
    for name, x in receipt["files"].items():
        body = (saved / name).read_bytes()
        assert (hashlib.sha256(body).hexdigest(), len(body)) == (x["sha256"], x["bytes"])
    assert receipt["record"]["block_sha256"] == row["row_sha256"] and receipt["record"]["filter"] == row["filter"]

    truth = columns(saved / "truth/flight.csv")
    actual = np.stack([truth[f"p{a}_m"] for a in "ned"], -1)
    for label, r in (("control", INDEX), ("fault", SLOT * campaign.SEEDS + INDEX)):
        f = receipt["flights"][label]
        # The raw measurements: hash them, then decode them from their layout alone.
        raw, layout = (saved / f"inputs/{label}.bin").read_bytes(), json.loads((saved / f"inputs/{label}.json").read_text())
        assert hashlib.sha256(raw).hexdigest() == row["replay_sha256"][r] == f["recorded"]["replay_sha256"]
        assert json.loads(raw[:layout["header_bytes"]])["gnss_every"] == 50
        x = np.frombuffer(raw, "<i8", offset=layout["header_bytes"])
        used = np.prod(layout["align"]["shape"]) + np.prod(layout["imu"]["shape"])
        assert len(x) - used == 9 * sum(layout["gnss"]["satellites_per_epoch"])
        assert "truth" not in "".join(layout) and "seed" not in layout and "scenario" not in layout

        e = columns(saved / f"estimates/{label}.csv")
        p = np.stack([e[f"p{a}_m"] for a in "ned"], -1)
        P = np.array([[e[f"P_{min(a, b, key='ned'.index)}{max(a, b, key='ned'.index)}_m2"] for a in "ned"] for b in "ned"]).transpose(2, 0, 1)
        v = verdict.judge(p[:, None], P[:, None], e["flags"].astype(int)[:, None], actual[:, None], np.array([f["phase_edges_s"]]), 50.0,
                          [f["recorded"]["detection"] != "none"])
        for k in campaign.FLAGS:
            assert bool(v[k][0]) == f["replayed"][k] == f["recorded"][k] == (row[k][r] == "1")
        assert v["end_m"][0] == f["replayed"]["end_m"] == pytest.approx(row["end_m"][r], abs=0.5)
        assert f["replayed"]["nees"] == pytest.approx(row["nees"][r], rel=1e-3)
        assert np.sqrt(5.991464547 * np.linalg.eigvalsh(P[:, :2, :2])[:, 1]) == pytest.approx(e["radius95_m"])
        times = [x["t_s"] for x in f["events"]]
        assert times == sorted(times)
        assert ("fault window starts" in [x["event"] for x in f["events"]]) == (label == "fault")
    assert not {"truth", "error"} & set("_".join(columns(saved / "estimates/fault.csv")).split("_"))


def test_the_page_is_self_contained(saved):
    page = (saved / "report.html").read_text(encoding="utf-8")
    data = json.loads(page.split('id="evidence">')[1].split("</script>")[0])
    assert len(data["shown"]) == 2 and "src=" not in page and "href=" not in page and "not an autopilot" in page
    control, fault = data["shown"]
    assert control["on"] == control["off"] == 0 and fault["off"] > fault["on"] > 0
    assert len(fault["t"]) == len(fault["scale"]) == 450


PLAY = r"""
const html=require('fs').readFileSync(0,'utf8'), ids={};
const node=()=>({clientWidth:800,value:'0',setAttribute(){},appendChild(){},replaceChildren(){}});
const get=id=>ids[id]??=node();
get('evidence').textContent=html.split('id="evidence">')[1].split('</script>')[0];
globalThis.document={getElementById:get,createElementNS:node};
globalThis.window={addEventListener(){}};
(0,eval)(html.split('<script>')[1].split('</script>')[0]);
const said=[];
for(const i of ['0','1']){
  get('flight').value=i; get('flight').onchange();
  get('tick').value=String(get('tick').max); get('tick').oninput();
  said.push([get('event').textContent,get('uncertainty').textContent]);
}
console.log(JSON.stringify(said));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node to run the page's script")
def test_the_player_shows_flags_and_uncertainty_for_both_flights(saved):
    page = (saved / "report.html").read_text(encoding="utf-8")
    ran = subprocess.run(["node", "-e", PLAY], input=page, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert ran.returncode == 0, ran.stderr
    shown = json.loads(page.split('id="evidence">')[1].split("</script>")[0])["shown"]
    for flight, (event, uncertainty) in zip(shown, json.loads(ran.stdout)):
        assert all(e["label"] in event for e in flight["events"]) and "95% radius claimed" in uncertainty
        assert "unavailable" not in uncertainty and "Fault active" not in event


def test_a_second_export_is_identical_and_nothing_is_overwritten(saved, folder, tmp_path):
    assert command(folder, tmp_path / "again") == 0
    names = sorted(p.relative_to(saved) for p in saved.rglob("*") if p.is_file())
    assert names == sorted(p.relative_to(tmp_path / "again") for p in (tmp_path / "again").rglob("*") if p.is_file())
    assert all((saved / n).read_bytes() == (tmp_path / "again" / n).read_bytes() for n in names)
    before = (saved / "receipt.json").read_bytes()
    with pytest.raises(ValueError, match="already exists"):
        command(folder, saved)
    with pytest.raises(ValueError, match="already exists"):
        export.write(saved, {"receipt.json": b"new"})
    assert (saved / "receipt.json").read_bytes() == before


def test_a_failed_write_leaves_nothing(tmp_path):
    with pytest.raises(TypeError):
        export.write(tmp_path / "x", {"a": b"fine", "b": None})
    assert not list(tmp_path.iterdir())


def test_the_control_can_be_exported_alone(folder, tmp_path):
    assert command(folder, tmp_path / "control", slot=0) == 0
    receipt = json.loads((tmp_path / "control" / "receipt.json").read_text(encoding="utf-8"))
    assert list(receipt["flights"]) == ["control"] and receipt["record"]["exported_as"] == "control"


@pytest.mark.parametrize("ids", [{"slot": 5}, {"slot": -1}, {"index": 2}, {"index": -1}, {"block": 1}, {"block": -1}])
def test_ids_outside_the_campaign_are_refused(folder, tmp_path, ids):
    with pytest.raises(ValueError, match="must be from 0|not among"):
        command(folder, tmp_path / "x", **ids)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("key, value", [("code_sha256", "0" * 64), ("sim_version", "0.0.0"), ("format", 1), ("limit_m", None),
                                        ("name", None), ("vertical_limit_m", 30)])
def test_a_stale_or_invalid_manifest_is_refused(copied, tmp_path, key, value):
    m = json.loads((copied / "campaign.json").read_text())
    m[key] = value
    (copied / "campaign.json").write_text(json.dumps(m))
    with pytest.raises(ValueError):
        command(copied, tmp_path / "x")
    assert not (tmp_path / "x").exists()


def test_a_damaged_record_is_refused_before_flying(copied, tmp_path, monkeypatch):
    monkeypatch.setattr(export, "drive", lambda *a: pytest.fail("flew a damaged record"))
    path = copied / "blocks.jsonl"
    good = path.read_text()
    for bad in (good.replace('"block": 0', '"block": 7'), good.replace('"end_m": [', '"end_m": [1'), good[:-20]):
        path.write_text(bad)
        with pytest.raises(ValueError):
            command(copied, tmp_path / "x")
    assert not (tmp_path / "x").exists()


def test_every_kind_of_disagreement_is_named(folder):
    m, row = export.select(folder, 0, SLOT, INDEX)
    r = SLOT * campaign.SEEDS + INDEX
    seen = export.observe(m["name"], row, r, m["limit_m"])
    assert export.compare(row, r, seen)[2] == []

    def broken(key, change):
        x = copy.deepcopy(row)
        values = list(x[key])
        values[r] = change(values[r])
        x[key] = "".join(values) if isinstance(x[key], str) else values
        return export.compare(x, r, seen)[2]

    for key in campaign.FLAGS:
        assert broken(key, lambda c: "10"[int(c)]) == [key]
    assert broken("detection", lambda c: "3" if c != "3" else "2") == ["detection"]
    assert broken("replay_sha256", lambda s: s[::-1]) == ["replay_sha256"]
    assert broken("nees", lambda x: x * 2 + 1) == ["nees"]
    for key in ("worst_during_m", "end_m", "max_vertical_m", "radius_end_m"):
        assert broken(key, lambda x: x + 0.4) == []
        assert broken(key, lambda x: 1.01 * x + 0.6) == [key]
        assert broken(key, lambda x: None) == broken(key, lambda x: "1") == broken(key, lambda x: float("nan")) == [key]
    for key in ("latency_s", "unsafe_at_s"):
        assert broken(key, lambda x: 1.0 if x is None else x + 1) == [key]


def test_a_consistent_but_wrong_record_writes_nothing(copied, tmp_path):
    row = json.loads((copied / "blocks.jsonl").read_text())
    row["end_m"][INDEX] += 5  # in the control, with the checksum made to match
    save_row(copied, row)
    with pytest.raises(ValueError, match=r"\(control\) does not repeat.*end_m"):
        command(copied, tmp_path / "x")
    assert [p.name for p in tmp_path.iterdir()] == ["campaign"]


@pytest.mark.parametrize("horizontal,vertical_at,expected", [
    (False, None, "no sustained breach"),
    (False, 158.4, "vertical limit exceeded"),
    (True, None, "horizontal limit exceeded"),
    (True, 0.0, "both limits exceeded"),
])
def test_axis_summary(horizontal, vertical_at, expected):
    assert export.axis_summary({"unsafe": horizontal, "vertical_at_s": vertical_at}) == expected
