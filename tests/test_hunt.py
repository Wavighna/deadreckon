"""The hunter's judgement, on made-up systems whose true boundary is known, and one short real hunt."""
import json
import math
import os

import numpy as np
import pytest

from deadreckon.ardupilot import sitl
from deadreckon.bench import autopilot, cases, engine, hunt
from deadreckon.bench.judge import Limits, judge
from deadreckon.rng import Stream
from deadreckon.threats import spec


class Pretend:
    """A tester whose flights fail by a rule, so the right answer is known."""
    kind, digits, families, settings, name, limits = "navigation-only", 3, hunt.FAST, {}, "pretend", Limits()

    def __init__(self, rule):
        self.rule, self.runs = rule, 0

    def check(self, attack):
        spec.Attack(attack)

    def fly(self, todo):
        self.runs += len(todo)
        return [({"unsafe": bool(self.rule(spec.parse(a), s)), "severity": 1.0}, {"unsafe": False}) for a, s, _ in todo]


def test_shrink_keeps_only_what_is_needed():
    t = Pretend(lambda p, s: p.get("jump", {}).get("size", 0) > 37)
    case = ("jump:size=700,heading=12+replay:delay=50+flight:gust=3,imu=2", "9", (("X", 1),))
    attack, seed, settings = hunt.shrink(t, case, "unsafe")
    p = spec.parse(attack)
    assert set(p) == {"jump"} and p["jump"]["heading"] == 90 and settings == () and seed == "9"
    assert 37 < p["jump"]["size"] < 37 * 1.03


def test_shrink_keeps_a_combination_that_is_needed():
    t = Pretend(lambda p, s: "jump" in p and "gyro_bias" in p and p.get("flight", {}).get("imu", 1) > 2)
    attack, *_ = hunt.shrink(t, ("jump:size=700+gyro_bias:size=9+flight:gust=3,imu=4", "9", ()), "unsafe")
    p = spec.parse(attack)
    assert {"jump", "gyro_bias", "flight"} == set(p) and p["flight"]["gust"] == 1 and p["flight"]["imu"] == 4


def test_a_sharp_boundary_is_found():
    b = hunt.boundary(Pretend(lambda p, s: p["jump"]["size"] > 63), "jump:size=70", (), "unsafe", "1", flights=20)
    assert b["verdict"] == "sharp" and b["safe_up_to"] <= 63 < b["unsafe_from"] < 63 * 1.2
    assert b["seeds_that_fail_then_survive_a_stronger_attack"] == 0


def test_a_gradual_boundary_is_called_gradual():
    def rule(p, s):  # each flight has its own threshold, spread over a factor of ten
        return p["jump"]["size"] > 20 * 10 ** Stream(s, "threshold").uniform(1)[0]
    b = hunt.boundary(Pretend(rule), "jump:size=70", (), "unsafe", "1", flights=40)
    assert b["verdict"] == "gradual" and b["safe_up_to"] < 20 * math.sqrt(10) * 1.4 and b["unsafe_from"] > 20 * math.sqrt(10) / 1.4


def test_non_monotonic_behaviour_gets_no_boundary():
    b = hunt.boundary(Pretend(lambda p, s: 30 < p["jump"]["size"] < 90), "jump:size=70", (), "unsafe", "1", flights=20)
    assert b["verdict"] == "non-monotonic" and b["safe_up_to"] is None and b["unsafe_from"] is None
    assert b["seeds_that_fail_then_survive_a_stronger_attack"] == 20


def test_pure_noise_gets_no_boundary():
    rule = lambda p, s: Stream(f"{s}/{p['jump']['size']}", "coin").uniform(1)[0] < 0.5
    b = hunt.boundary(Pretend(rule), "jump:size=70", (), "unsafe", "1", flights=20)
    assert b["verdict"] not in ("sharp", "gradual")


def test_nothing_fails_and_everything_fails():
    never = hunt.boundary(Pretend(lambda p, s: False), "jump:size=70", (), "unsafe", "1", flights=10)
    always = hunt.boundary(Pretend(lambda p, s: True), "jump:size=70", (), "unsafe", "1", flights=10)
    assert never["verdict"] == "no boundary found" and never["unsafe_from"] is None
    assert always["verdict"] == "no safe strength found" and always["safe_up_to"] is None


def test_a_failing_control_is_not_blamed_on_the_attack():
    bad, good = {"unsafe": True}, {"unsafe": False}
    assert hunt.failed((bad, good), "unsafe") is True
    assert hunt.failed((bad, bad), "unsafe") is False
    assert hunt.failed((None, good), "unsafe") is None


def test_controls_share_the_conditions():
    assert engine.control_of("jump:size=9+flight:gust=2,imu=3") == "flight:gust=2,imu=3"
    assert engine.control_of("jump") == engine.control_of("flight:imu=3") == engine.control_of("slow_drift") == "open_sky"


def test_every_proposal_is_valid_and_repeatable():
    t = Pretend(None)
    a, b = ([hunt.propose(Stream("7", "hunt") if not i else r, t) for i in range(1)] for r in (None, None))
    assert a == b
    rng = Stream("8", "hunt")
    texts = [hunt.propose(rng, t)[0] for _ in range(300)]
    assert all(spec.canonical(x) == x for x in texts)
    assert {f for x in texts for f in spec.parse(x)} == set(hunt.FAST) | {"flight"}


def test_judge():
    n, t = 100, (np.arange(100) + 1) / 5
    truth, p = np.zeros((n, 3, 3)), np.zeros((n, 3, 3))
    p[50:80, 0, 0] = 60      # unsafe and claiming 1 m
    p[50:53, 1, 0] = 60      # too short to count
    p[50:, 2, 0] = 60        # unsafe, admits it, and never recovers
    P = np.tile(np.eye(3) * 0.1, (n, 3, 1, 1))
    P[:, 2] *= 1e5
    r = judge(t, p, P, np.zeros((n, 3), int), truth, np.tile([0, 5.0, 17.0, 20.0], (3, 1)))
    assert [x["unsafe"] for x in r] == [True, False, True] and [x["misled"] for x in r] == [True, False, False]
    assert [x["stuck"] for x in r] == [False, False, True] and r[0]["unsafe_after_s"] == 5.2


def test_autopilot_scenarios_from_text():
    s, wind = autopilot.scenario("jump:size=80,heading=180+gyro_bias:size=3600+flight:wind=9,length=60")
    assert s.jump == 80 and s.dir[0] == -1 and s.duration == 60 and wind == 9
    assert dict(s.faults)["gyro_bias"] == pytest.approx(math.pi / 180)
    assert autopilot.scenario("altitude:speed=-1")[0].dir == (0.0, 0.0, -1.0)
    for no in ("imu_noise", "jump+flight:gust=2", "loss:every=9", "altitude+jump", "slow_drift"):
        with pytest.raises(ValueError):
            autopilot.scenario(no)


def test_a_real_hunt_and_reproduction(tmp_path):
    t = hunt.Fast("loose_ekf", Limits(), workers=2)
    r = hunt.hunt(t, tmp_path, n=12, seed="t", kinds=("misled",), flights=6, points=3, refine=0)
    assert r["attacks_flown"] == 12 and r["simulator"] == "navigation-only" and r["findings"]
    file = tmp_path / r["findings"][0]["case"]
    said = []
    assert cases.reproduce(file, say=said.append) == 0 and "MATCHES" in said[-1]
    case = json.loads(file.read_text())
    case["result"]["worst_error_m"] += 5
    file.write_text(json.dumps(case))
    assert cases.reproduce(file, say=said.append) == 2 and "DIFFERENT" in said[-1]
    case["replay_sha256"] = "0" * 64
    file.write_text(json.dumps(case))
    assert cases.reproduce(file, say=said.append) == 2 and "measurements" in said[-1]


class PretendAutopilot:
    """Stands in for a simulator. Fails by a rule, and can be cut off after some flights."""
    autopilot, sitl = "ardupilot", None

    def __init__(self, stop_after=None, stop_with=KeyboardInterrupt):
        self.flown, self.stop_after, self.stop_with = [], stop_after, stop_with

    def check(self, attack):
        return autopilot.scenario(attack)

    def describe(self):
        return {"target": "pretend"}

    def flight(self, attack, seed, settings=(), keep=None):
        if self.stop_after is not None and len(self.flown) >= self.stop_after:
            raise self.stop_with
        self.flown.append((attack, seed, settings))
        return attack


def _pretend_hunt(monkeypatch, out, stop_after=None, seed="3", stop_with=KeyboardInterrupt):
    size = lambda a: spec.parse(a).get("replay", {}).get("delay", 0) if a != engine.CONTROL else 0
    monkeypatch.setattr(autopilot, "outcome", lambda f, c, s, limits: {
        "unsafe": size(f) > 8, "misled": size(f) > 8, "stuck": False, "severity": size(f) / 8})
    t = object.__new__(hunt.Real)
    t.target, t.limits, t.workers, t.say, t.name = PretendAutopilot(stop_after, stop_with), Limits(), 1, print, "ardupilot-copter"
    t.settings, t.families = hunt.SETTINGS["ardupilot"], ("jump", "replay", "loss")
    t.runs, t.cost, t.lost, t.stalls, t.log = 0, 0.0, 0, 0, None
    r = hunt.hunt(t, out, n=12, seed=seed, kinds=("misled",), flights=4, points=4, refine=1, say=lambda *_: None)
    return r, t.target.flown


def test_an_interrupted_hunt_continues_where_it_stopped(tmp_path, monkeypatch):
    whole, flown = _pretend_hunt(monkeypatch, tmp_path / "whole")
    assert whole["findings"] and whole["sessions"] == 1 and whole["runs"] == len(flown)
    for stop in (3, len(flown) // 2, len(flown) - 1):  # during the controls, in the middle, and at the last flight
        out = tmp_path / str(stop)
        with pytest.raises(KeyboardInterrupt):
            _pretend_hunt(monkeypatch, out, stop)
        assert not (out / "hunt.json").exists()
        with open(out / "flights.jsonl", "a") as f:
            f.write('{"batch": 0, "ki')  # the power went while a line was being written
        with pytest.raises(ValueError, match="other settings"):
            _pretend_hunt(monkeypatch, out, seed="4")
        again, more = _pretend_hunt(monkeypatch, out)
        assert again["findings"] == whole["findings"] and again["by_family"] == whole["by_family"] and again["sessions"] == 2
        assert again["runs"] == stop + len(more)
        assert len(more) < len(flown) or stop == 3  # controls are flown again if their attacks are still to come
    # A simulator killed from outside stops the hunt too. Its flight is flown again, not remembered as "no result".
    out = tmp_path / "killed"
    with pytest.raises(sitl.SimulationKilled):
        _pretend_hunt(monkeypatch, out, len(flown) // 2, stop_with=sitl.SimulationKilled)
    assert '"result": null' not in (out / "flights.jsonl").read_text()
    assert _pretend_hunt(monkeypatch, out)[0]["findings"] == whole["findings"]
    # A finished hunt isn't continued: the same command flies again.
    assert len(_pretend_hunt(monkeypatch, tmp_path / "whole")[1]) == len(flown)


@pytest.mark.skipif(os.name != "posix", reason="needs signals")
def test_a_simulator_killed_from_outside_is_not_a_failed_flight(tmp_path):
    for how, error in (("kill -9 $$", sitl.SimulationKilled), ("exit 3", sitl.SimulationFailed)):
        sim = tmp_path / "sim"
        sim.write_text(f"#!/bin/sh\n{how}\n")
        sim.chmod(0o755)
        with pytest.raises(sitl.SimulationFailed) as e:
            sitl.fly(sim, tmp_path, "copter", sitl.HOME)
        assert type(e.value) is error
