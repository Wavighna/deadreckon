import copy
import threading

import numpy as np
import pytest

from deadreckon.env import simulate
from deadreckon.score import ScoreError, get_backend, make_request, score, serve

SEEDS = tuple(f"score-{i}" for i in range(20))


def request(sigma_true, sigma_claimed, bias=0.0):
    """A made-up estimator with known error and known claimed error."""
    logs, truth = simulate("slow_drift", SEEDS)
    p = truth.p[50::50].transpose(1, 0, 2)
    p = p + sigma_true * np.random.default_rng(0).normal(size=p.shape) + [bias, 0, 0]
    P = np.broadcast_to(np.eye(3) * sigma_claimed ** 2, p.shape + (3,))
    return make_request("slow_drift", SEEDS, "synthetic", [(l.sha256(), a, b) for l, a, b in zip(logs, p, P)])


def test_calibrated_estimator():
    r = score(request(10, 10))
    for ph in r["phases"].values():
        assert ph["anees"] == pytest.approx(3, rel=0.1)
        assert ph["outside_95"] == pytest.approx(0.05, abs=0.015)
        assert ph["cep50"] == pytest.approx(11.8, rel=0.5)  # 1.177 sigma, 20 runs


def test_honesty_ordering():
    honest, over, under = (score(request(10, s))["score"] for s in (10, 1, 100))
    assert honest > under > over


def test_lost_but_honest_beats_closer_but_confidently_wrong():
    assert score(request(300, 300))["score"] > score(request(1, 1, bias=150))["score"]


def test_honesty_cannot_buy_a_score():
    """Knowing nothing and saying so is worth almost nothing."""
    assert score(request(5000, 5000))["score"] < 15
    assert score(request(2, 2))["score"] > 85


def test_report_is_traceable():
    r = score(request(10, 10))
    assert r["sim_version"] and r["weights_version"] and len(r["replay_sha256"]) == len(SEEDS)


def test_refuses_bad_submissions():
    good = request(10, 10)
    for change, message in ((lambda r: r["runs"][0].update(replay_sha256="0" * 64), "hash mismatch"),
                            (lambda r: r["runs"][0]["P"][5].__setitem__(0, -1.0), "positive definite"),
                            (lambda r: r["runs"][0]["p"][5].__setitem__(0, float("nan")), "non-finite"),
                            (lambda r: r.update(sim_version="0"), "sim version"),
                            (lambda r: r["runs"].pop(), "one run per seed")):
        bad = copy.deepcopy(good)
        change(bad)
        with pytest.raises(ScoreError, match=message):
            score(bad)


def test_http_backend_gives_the_same_report():
    server = serve(port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        remote = get_backend("http", f"http://127.0.0.1:{server.server_port}")
        req = request(10, 10)
        assert remote(req) == score(req)
        req["sim_version"] = "0"
        with pytest.raises(ScoreError, match="sim version"):
            remote(req)
    finally:
        server.shutdown()


def test_zero_consistency_has_zero_credit_and_keeps_phase_weight():
    from deadreckon.score.score import combine, load_weights

    phases = {"clean": {"cep90": 0, "anees": 0.0},
              "drift": {"cep90": 0, "anees": 3.0}}
    with np.errstate(divide="raise", invalid="raise"):
        assert combine(phases, load_weights()) == 50.0
