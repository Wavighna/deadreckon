"""The scoreboard renderer: a standalone HTML page built only from the runs passed in."""
from deadreckon.bench import scoreboard


def _report(name, score):
    ph = {"clean": {"cep50": 1.0, "cep90": 2.0, "anees": 3.0, "outside_95": 0.0},
          "drift": {"cep50": 90.0, "cep90": 200.0, "anees": 3.3, "outside_95": 0.1},
          "release": {"cep50": 1.0, "cep90": 2.0, "anees": 3.8, "outside_95": 0.0}}
    return {"estimator": name, "threat": "slow_drift", "runs": 2, "score": score, "phases": ph,
            "sim_version": "0.1.0", "weights_version": "0.1.0", "seeds": ["0", "1"],
            "replay_sha256": ["a" * 64, "b" * 64]}


def _data():
    return {"threat": "slow_drift",
            "reports": [_report("pkg:Weak", 37.3), _report("pkg:Strong", 79.6)],
            "cost": {"flights": 2, "workers": 1, "wall_s": 1.0, "core_seconds": 1.0,
                     "flights_per_core_s": 2.0, "million_flights_core_hours": 139.0},
            "generated": "2026-01-01", "reproduce": ["pip install deadreckon", "deadreckon bench"]}


def test_render_is_a_standalone_page_with_the_numbers():
    out = scoreboard.render(_data())
    assert out.startswith("<!DOCTYPE html>") and out.rstrip().endswith("</html>")
    assert "79.6" in out and "Strong" in out and "Weak" in out
    assert "139" in out and "core-hours" in out          # cost section
    assert "SHA-256" in out and "a" * 64 in out           # methodology + replay hash
    assert "practice" in out.lower()                      # limitations are present


def test_leaderboard_is_sorted_by_score_descending():
    out = scoreboard.render(_data())
    assert out.index("Strong") < out.index("Weak")        # 79.6 before 37.3
