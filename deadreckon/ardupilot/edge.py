"""Find the edge: the smallest spoof that turns a safe flight unsafe.

We bisect the one knob that sets the spoof's size, between zero (the control) and one known to break.

An edge is only interesting if the autopilot resists below it. If it swallows every false offset whole,
bisection still returns a number, but that number is just the user's own limit: a 47 m jump "passes" a
50 m limit however completely it was believed. So every probe also records how much of the false offset
the autopilot took on, and `describe` says so when the edge is the limit in disguise.
"""
from __future__ import annotations

import dataclasses

from .analysis import findings

# For each scenario, the Scenario field that sets the spoof's size, its unit, and how fine to resolve
# the edge. The grain is deliberately coarser than the simulator's run-to-run jitter, so bisection
# stops before the boundary gets noisy and we report a bracket rather than false precision.
KNOB = {
    "slow_drift": ("speed", "m/s", 0.1),
    "jump": ("jump", "m", 10.0),
    "altitude_drift": ("speed", "m/s", 0.05),
}


def at(base, field, value):
    """The base scenario with its size knob set to `value`."""
    return dataclasses.replace(base, **{field: value})


def bisect(is_unsafe, hi, grain, max_steps=8):
    """Smallest magnitude that is unsafe, between a safe 0 and an unsafe `hi`.

    `is_unsafe(magnitude) -> bool` flies one test. Returns (safe_below, unsafe_at, probes), where the
    edge lies in (safe_below, unsafe_at] and that gap is at most `grain` (or we ran out of steps).
    """
    lo = 0.0  # a spoof of zero is the control, which is safe by construction
    probes = []
    for _ in range(max_steps):
        if hi - lo <= grain:
            break
        mid = (lo + hi) / 2
        bad = is_unsafe(mid)
        probes.append((mid, bad))
        if bad:
            hi = mid
        else:
            lo = mid
    return lo, hi, probes


def find(test, fly_spoofed, fly_control):
    """Locate the edge for `test`'s scenario.

    `fly_spoofed(scenario) -> (fingerprint, flight)` and `fly_control() -> flight` do the flying, so this
    stays testable without a simulator. Returns a dict describing the edge, or a "no edge" result when
    even the scenario's full strength stays safe.
    """
    name = test["scenario_name"]
    if name not in KNOB:
        raise ValueError(f"no size knob defined for scenario {name!r}")
    field, unit, grain = KNOB[name]
    base = _scenario(test)
    full = getattr(base, field)
    if full <= 0:
        raise ValueError(f"scenario {name!r} has nothing to vary")

    control = fly_control()
    limit, limit_up = test["limit"], test["limit_vertical"]
    seen = {}  # magnitude -> (fingerprint, flight, findings); so the edge flight is never reflown

    def result_at(mag):
        if mag not in seen:
            fingerprint, flight = fly_spoofed(at(base, field, mag))
            seen[mag] = (fingerprint, flight, findings(flight, control, limit, limit_up, at(base, field, mag)))
        return seen[mag]

    def is_unsafe(mag):
        return result_at(mag)[2]["unsafe_at"] is not None

    def followed():
        """Share of the false offset believed, for each size flown. 1 means swallowed whole."""
        return {m: r[2].get("believed_fraction") for m, r in sorted(seen.items())}

    if not is_unsafe(full):  # the strongest spoof we were asked to search never broke it
        return {"found": False, "scenario_name": name, "field": field, "unit": unit,
                "tried_up_to": full, "control": control, "result_at_full": seen[full], "believed": followed()}

    safe_below, unsafe_at, probes = bisect(is_unsafe, full, grain)
    fingerprint, flight, result = result_at(unsafe_at)
    return {"found": True, "scenario_name": name, "field": field, "unit": unit, "grain": grain,
            "safe_below": safe_below, "edge": unsafe_at, "scenario": at(base, field, unsafe_at),
            "fingerprint": fingerprint, "flight": flight, "result": result, "control": control,
            "probes": sorted([(m, b) for m, b in probes] + [(full, True)]),
            "believed": followed(), "limit_in_disguise": _swallowed(followed()),
            "flights": len(seen) + 1}  # + the control


def _swallowed(believed: dict) -> bool:
    """Whether every size flown was believed in full, so the edge says nothing about the autopilot."""
    known = [x for x in believed.values() if x is not None]
    return bool(known) and min(known) > 0.9


def _scenario(test):
    from .sitl import Scenario
    return Scenario(**{k: tuple(v) if isinstance(v, list) else v for k, v in test["scenario"].items()})


def describe(edge) -> str:
    """One line a person can read."""
    name, field, unit = edge["scenario_name"], edge["field"], edge["unit"]
    knob = {"jump": "a jump", "speed": "a drift"}.get(field, field)
    if not edge["found"]:
        return (f"No edge found for {name}: {knob} of {edge['tried_up_to']:g} {unit} — the strongest tested — "
                f"still kept navigation safe.")
    if edge.get("limit_in_disguise"):
        return (f"No edge inside the autopilot for {name}: it believed the false position in full at every size "
                f"flown, from {min(edge['believed']):g} to {max(edge['believed']):g} {unit}. It crosses your limit "
                f"between {edge['safe_below']:g} and {edge['edge']:g} {unit} only because that is where you set the limit.")
    return (f"Edge for {name}: safe at {knob} of {edge['safe_below']:g} {unit}, unsafe by {edge['edge']:g} {unit}. "
            f"The boundary is between those, within {edge['grain']:g} {unit}.")
