"""Re-fly a published `bench --json` report and compare every number that makes up its score.

A report is untrusted. It can only choose a registered threat, seeds and built-in estimators; it
never supplies code, a path or a URL. Everything is validated before the first flight.
"""
from __future__ import annotations

import json
import math
import re
import sys

from .. import __version__, threats
from ..nav import REFERENCE
from ..rng import SIM_VERSION
from ..score import ScoreError, get_backend
from ..score.score import load_weights
from .seal import EstimatorFailed

MAX_BYTES = 16 * 1024 * 1024
MAX_FLIGHTS = 300  # one published file: 3 estimators x 100 seeds
MAX_TEXT = 128     # characters in a seed or version
MAX_DIGITS = 32    # in a JSON integer; Python 3.9 has no limit of its own

# Two values agree if they are within either tolerance: (relative, absolute).
TOLERANCE = {"score": (0.0, 1e-3), "cep50": (1e-5, 1e-3), "cep90": (1e-5, 1e-3),
             "anees": (1e-5, 1e-4), "outside_95": (0.0, 1e-4)}
METRICS = ("cep50", "cep90", "anees", "outside_95")
CHECKED = {"estimator", "threat", "runs", "score", "phases", "sim_version", "weights_version", "seeds",
           "replay_sha256"}


class BadReport(ValueError):
    """The report cannot be audited."""


def _require(ok, message):
    if not ok:
        raise BadReport(message)


def _show(x):
    """Untrusted text, safe for a terminal."""
    text = ascii(x)
    return text if len(text) <= 80 else text[:77] + "..."


def _integer(text):
    _require(len(text) <= MAX_DIGITS, "an integer is too long")
    return int(text)


def _constant(text):
    raise BadReport(f"{text} is not a valid number")


def _object(pairs):
    out = dict(pairs)
    _require(len(out) == len(pairs), "an object repeats a key")
    return out


def _text(x):
    # Half a surrogate pair is legal JSON but cannot be hashed as UTF-8.
    return isinstance(x, str) and 0 < len(x) <= MAX_TEXT and not re.search("[\ud800-\udfff]", x)


def _number(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def versions():
    return {"sim_version": SIM_VERSION, "weights_version": str(load_weights()["version"])}


def check(r):
    """Raise BadReport unless `r` is a complete report that this version can recompute."""
    _require(isinstance(r, dict), "must be an object")
    missing = sorted(CHECKED - set(r))
    _require(not missing, f"missing {', '.join(missing)}")
    for key in ("sim_version", "weights_version"):
        _require(_text(r[key]), f"{key} must be text of 1 to {MAX_TEXT} characters")
    name, threat, seeds, hashes = r["estimator"], r["threat"], r["seeds"], r["replay_sha256"]
    _require(isinstance(name, str) and name in REFERENCE,
             f"estimator {_show(name)} is not built in, and verify never runs submitted code; "
             f"it can check {', '.join(REFERENCE)}")
    _require(isinstance(threat, str) and threat in threats.THREATS,
             f"unknown threat {_show(threat)}; choose from {', '.join(sorted(threats.THREATS))}")
    _require(isinstance(seeds, list) and seeds and all(_text(s) for s in seeds),
             f"seeds must be a list of strings of 1 to {MAX_TEXT} characters")
    _require(len(set(seeds)) == len(seeds), "seeds are repeated")
    _require(type(r["runs"]) is int and r["runs"] == len(seeds), "runs must equal the number of seeds")
    _require(isinstance(hashes, list) and len(hashes) == len(seeds) and all(
        isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h) for h in hashes),
             "replay_sha256 must have one lowercase SHA-256 per seed")
    _require(_number(r["score"]), "score must be a finite number")
    if differing_versions(r):
        return  # another version may have had other phases, and is never re-flown
    phases, names = r["phases"], threats.get(threat).phase_names
    _require(isinstance(phases, dict) and set(phases) == set(names), f"phases must be {', '.join(names)}")
    for phase in names:
        _require(isinstance(phases[phase], dict) and all(_number(phases[phase].get(m)) for m in METRICS),
                 f"phase {phase} needs finite numbers for {', '.join(METRICS)}")


def load(path):
    with open(path, "rb") as f:
        body = f.read(MAX_BYTES + 1)
    _require(len(body) <= MAX_BYTES, f"larger than {MAX_BYTES // 2 ** 20} MiB")
    try:
        reports = json.loads(body.decode("utf-8"), parse_int=_integer, parse_constant=_constant,
                             object_pairs_hook=_object)
    except BadReport:
        raise
    except (ValueError, RecursionError) as e:
        raise BadReport(f"not readable JSON: {e}") from None
    _require(isinstance(reports, list) and reports, "expected the list of reports written by bench --json")
    for i, r in enumerate(reports):
        try:
            check(r)
        except BadReport as e:
            raise BadReport(f"report {i + 1}: {e}") from None
    return reports


def differing_versions(r):
    return [f"{key}: reported {_show(r[key])}, installed {_show(ours)}"
            for key, ours in versions().items() if r[key] != ours]


def compare(r, ours):
    """Lines describing each item of `r` that differs from the recomputed report `ours`."""
    out = []
    bad = [s for s, a, b in zip(r["seeds"], r["replay_sha256"], ours["replay_sha256"]) if a != b]
    if bad:
        out.append(f"replay_sha256: {len(bad)} of {len(r['seeds'])} differ, seeds "
                   + ", ".join(_show(s) for s in bad[:5]) + (" ..." if len(bad) > 5 else ""))
    items = [("score", "score", r["score"], ours["score"])]
    items += [(f"{phase}.{m}", m, r["phases"][phase][m], values[m])
              for phase, values in ours["phases"].items() for m in METRICS]
    for label, metric, a, b in items:
        rel, absolute = TOLERANCE[metric]
        if not math.isclose(a, b, rel_tol=rel, abs_tol=absolute):
            out.append(f"{label}: reported {a:.9g}, recomputed {b:.9g} "
                       f"(tolerance {absolute:g}" + (f" or {rel:g} relative)" if rel else ")"))
    return out


def refly(reports, workers=None):
    """{(threat, seeds, estimator): recomputed report}, flying each combination once."""
    from .cli import bench  # here because the CLI imports this module
    groups, out = {}, {}
    for r in reports:
        names = groups.setdefault((r["threat"], tuple(r["seeds"])), [])
        if r["estimator"] not in names:
            names.append(r["estimator"])
    for (threat, seeds), names in groups.items():
        print(f"Re-flying {len(seeds)} {threat} seed(s) through {', '.join(names)}...", flush=True)
        for ours in bench(threat, seeds, names, get_backend("local"), workers)[0]:
            out[threat, seeds, ours["estimator"]] = ours
    return out


def arguments(ap):
    ap.add_argument("reports", nargs="+", metavar="REPORT", help="a file written by bench --json")
    ap.add_argument("--max-flights", type=int, default=MAX_FLIGHTS,
                    help=f"refuse to fly more than this in total (default {MAX_FLIGHTS})")
    ap.add_argument("--workers", type=int, help="parallel worker processes (default: cores - 1)")


def main(a):
    """0: everything matches. 1: could not be audited. 2: something differs."""
    try:
        _require(a.max_flights >= 1, "--max-flights must be at least 1")
        _require(a.workers is None or a.workers >= 1, "--workers must be at least 1")
        entries = []
        for path in a.reports:
            try:
                entries += [(path, r) for r in load(path)]
            except BadReport as e:
                raise BadReport(f"{path}: {e}") from None
        current = [r for _, r in entries if not differing_versions(r)]
        flights = sum(len(seeds) for _, seeds, _ in
                      {(r["threat"], tuple(r["seeds"]), r["estimator"]) for r in current})
        _require(flights <= a.max_flights, f"this needs {flights} flights and the limit is "
                                           f"{a.max_flights}; raise it with --max-flights")
        ours = refly(current, a.workers)
    except (BadReport, OSError, EstimatorFailed, ScoreError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    failed = 0
    for path, r in entries:
        found = differing_versions(r)
        if found:
            found.append("not re-flown: numbers from different versions are never compared")
        else:
            found = compare(r, ours[r["threat"], tuple(r["seeds"]), r["estimator"]])
        failed += bool(found)
        print(f"{'DIFFERS' if found else 'match'}  {path}: {r['estimator']}, {r['threat']}, {r['runs']} seed(s)")
        for line in found:
            print(f"  {line}")
        extra = sorted(set(r) - CHECKED)
        if extra:
            print(f"  not checked: {', '.join(_show(k) for k in extra[:5])}" + (" ..." if len(extra) > 5 else ""))
    print(f"{len(entries) - failed} of {len(entries)} report(s) match deadreckon {__version__}")
    return 2 if failed else 0


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(prog="deadreckon verify", description=__doc__.splitlines()[0])
    arguments(parser)
    sys.exit(main(parser.parse_args()))
