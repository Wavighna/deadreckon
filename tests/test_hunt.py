import json
import math

import pytest

from deadreckon.bench import hunt, mix
from deadreckon.rng import Stream
from deadreckon.threats import spec


class Toy:
    """A system whose weakness is known: it fails when a jump is above 40 m, on flights numbered below 90."""
    kind, repeats, frame = "toy", 1, "flight"
    families, faults, grid, flights = spec.FAMILIES, mix.FAULTS, 21, 20
    fails = staticmethod(lambda parts, i: parts.get("jump", {}).get("size", 0) > 40 * (1 + i / 100))

    def draw(self, s): return {**mix.faults(s), "flight": mix.conditions(s)}
    def seeds(self, name, n): return [f"{name}/{i}" for i in range(n)]

    def fly(self, jobs):
        out = []
        for text, seed in jobs:
            bad = bool(self.fails(spec.parse(text), int(seed.split("/")[1])))
            out.append({"unsafe": bad, "misled": bad, "stuck": bad, "worst_m": 100.0 * bad, "end_m": 0.0})
        return out


def test_finds_the_cause_and_drops_everything_else():
    toy = Toy()
    failures, log = hunt.search(toy, "unsafe", 300, say=lambda *a, **k: None)
    assert failures and log["tried"] == 300 and all("jump" in f["kinds"] for f in failures)
    case = max(failures, key=lambda f: len(f["kinds"]))
    parts, steps = hunt.minimise(toy, "unsafe", case["parts"], case["seed"])
    assert hunt.kinds(toy, parts) == ("jump",) and 40 < parts["jump"]["size"] < 75 and parts["jump"]["heading"] == 90
    assert spec.write(parts).endswith("+flight") and steps
    assert hunt.search(toy, "unsafe", 300, say=lambda *a, **k: None)[0][0]["text"] == failures[0]["text"]


def test_edge_is_found_where_there_is_one():
    e = hunt.edge(Toy(), "unsafe", {"jump": {"size": 60.0, "heading": 90.0}, "flight": {}})
    assert e["justified"] and e["ci95"][0] < 44 < e["ci95"][1] and not e["flights_with_no_single_edge"]


def test_no_edge_is_claimed_where_failures_come_and_go():
    class Patchy(Toy):
        fails = staticmethod(lambda p, i: math.sin(8 * math.log(max(p.get("jump", {}).get("size", 1), 1))) > 0 and "jump" in p)
    e = hunt.edge(Patchy(), "unsafe", {"jump": {"size": 60.0, "heading": 90.0}, "flight": {}})
    assert not e["justified"] and "back and forth" in e["why"] and "No single edge" in hunt.sweep_text(e)


def test_noise_is_counted():
    class Coin(Toy):
        repeats, n = 3, 0
        def fly(self, jobs):
            out = super().fly(jobs)
            for r, (text, _) in zip(out, jobs):
                if "jump" in text:
                    self.n += 1
                    r["unsafe"] = self.n % 2 == 0
            return out
    e = hunt.edge(Coin(), "unsafe", {"jump": {"size": 60.0, "heading": 90.0}, "flight": {}})
    assert e["settings_with_mixed_repeats"] > 100 and not e["justified"]
    assert hunt.minimise(Coin(), "unsafe", {"jump": {"size": 60.0, "heading": 90.0}, "flight": {}}, "x/1")[0] is None


def test_flights_that_fail_on_their_own_prove_nothing():
    class Sick(Toy):
        fails = staticmethod(lambda p, i: True)
    failures, log = hunt.search(Sick(), "unsafe", 64, say=lambda *a, **k: None)
    assert not failures and log["discarded_because_control_failed"] == 64


def test_changes_stay_within_what_is_accepted():
    s, toy = Stream("a", "b"), Toy()
    for _ in range(300):
        parts = hunt.change(toy, toy.draw(s), s)
        assert hunt.parse(toy, hunt.write(toy, parts)) and hunt.kinds(toy, parts)


def test_a_real_case_is_saved_and_repeats(tmp_path):
    with hunt.Navigation("loose_ekf", workers=2) as t:
        parts = spec.parse("jump:size=300+flight:start=60,length=60")
        # Same answer flown together or alone.
        text = hunt.write(t, parts)
        a, b = t.fly([(text, "h/0"), ("flight", "h/1")])
        alone = t.fly([(text, "h/0")])[0]
        assert alone == pytest.approx(a) and not b["unsafe"]
        x = hunt.save(tmp_path / "c", t, "unsafe", {"parts": parts, "seed": "h/0"}, [], None, text)
        assert abs(x["result"]["worst_m"] - a["worst_m"]) < 0.1 and x["control"]["worst_m"] < 10
        assert hunt.repeat(tmp_path / "c", t)[0]
        saved = json.loads((tmp_path / "c" / "case.json").read_text())
        saved["result"]["worst_m"] += 30
        (tmp_path / "c" / "case.json").write_text(json.dumps(saved))
        ok, rows = hunt.repeat(tmp_path / "c", t)
        assert not ok and [r[0] for r in rows if not r[3]] == ["faulted worst_m"]


@pytest.mark.parametrize("name", ["ardupilot-plane", "px4-copter"])
def test_autopilot_scenarios_translate(name, monkeypatch, tmp_path):
    from deadreckon.ardupilot import install as a, sitl
    from deadreckon.bench.hunt_autopilot import Autopilot, mission
    from deadreckon.px4 import install as p
    for i in (a, p):
        monkeypatch.setattr(i, "binary", lambda *_, **__: tmp_path)
    t = Autopilot(name, workers=1)
    s = Stream(name, "x")
    for i in range(200):
        parts = t.draw(s)
        text = hunt.write(t, parts)
        scenario, test = t.test(text, f"route/{i % 4}")
        assert isinstance(scenario, sitl.Scenario) and scenario.duration >= 10
        assert abs(sum(x * x for x in scenario.dir) - 1) < 1e-4
        assert set(dict(scenario.faults)) <= set(t.sitl.FAULTS)
        t.sitl.prepare(tmp_path / "w", t.vehicle, scenario, test["mission"], test["params"])
    assert mission("plane", "route/0") == sitl.default_mission("plane") != mission("plane", "route/1")
    scenario, test = t.test("lie:jump=20,speed=0,heading=0,climb=90+wind:speed=5,from=90+when:start=60", "route/0")
    assert scenario.dir == (0, 0, 1) and scenario.jump == 20 and len(test["params"]) == 2
