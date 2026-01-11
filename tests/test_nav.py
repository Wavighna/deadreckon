import numpy as np

from deadreckon import Flags
from deadreckon.env import Env
from deadreckon.nav import REFERENCE
from deadreckon.score import nees


def fly(name, threat, seed=7):
    env, est = Env(threat, seed), REFERENCE[name]()
    est.reset(env.home, 0.0)
    out = {}
    for m in env:
        s = est.update(m)
        out[round(m.t, 2)] = s
    t = np.arange(1, 451)
    err = np.array([out[k].p for k in t]) - env.truth_log["p"][50::50]
    P = np.array([out[k].P[:3, :3] for k in t])
    return {"miss": np.hypot(err[:, 0], err[:, 1]), "nees": nees(err, P),
            "flags": np.array([out[k].flags for k in t]),
            "on": int(env.phases["clean"]), "off": int(env.phases["drift"])}


def test_open_sky_is_accurate_and_quiet():
    r = fly("monitored_ekf", "open_sky")
    assert r["miss"][10:].max() < 6 and r["nees"].mean() < 9
    assert not (r["flags"] & Flags.SPOOF_DETECTED).any()


def test_plain_ekf_is_fooled_without_noticing():
    r = fly("loose_ekf", "slow_drift")
    assert r["miss"][r["off"] - 1] > 200 and r["nees"][r["off"] - 1] > 1000
    assert not r["flags"][r["on"]:r["off"]].any()


def test_monitored_ekf_detects_and_recovers():
    r = fly("monitored_ekf", "slow_drift")
    alarm = np.flatnonzero(r["flags"] & Flags.SPOOF_DETECTED)
    assert r["on"] <= alarm[0] < r["off"]
    assert r["miss"][-1] < 5 and r["nees"][r["off"] - 1] < 50


def test_dead_reckoning_ignores_the_threat():
    a, b = fly("dead_reckoning", "open_sky"), fly("dead_reckoning", "slow_drift")
    assert np.array_equal(a["miss"], b["miss"])
