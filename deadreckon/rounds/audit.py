"""A round's paperwork: commit to seeds, lock entries, record receipts, reveal, verify.

    admin/   (0700, private)             public/   (publish each file as it appears)
      secret.json    config, seeds         round.json             config, commitment
      entries.json   entries, sources      entries.json           names and source hashes
      receipts/      full trails           receipts/NAME.sha256   digest of each receipt
                                           bundle.json            everything, after the reveal

The admin directory is the source of truth. Files are created once and never overwritten.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
from pathlib import Path

import numpy as np

import deadreckon

from .. import threats
from ..bench.seal import SCORE_EVERY, EstimatorFailed
from ..env import simulate
from ..rng import SIM_VERSION
from ..score import ScoreError, make_request, score
from ..score.score import load_weights
from . import sandbox

FORMAT = 1
MAX_FLIGHTS = 200
MAX_SOURCE = 1 << 20
NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
# What decides a number: a verifier needs exactly this code.
_SCORING = ("geo.py", "rng.py", "types.py", "env", "sensors", "threats", "truth", "score")


class RoundError(RuntimeError):
    """The operator asked for something the round's rules forbid."""


class VerifyError(RuntimeError):
    """The bundle does not support its claims."""


def canonical(x) -> bytes:
    return json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(x) -> str:
    return hashlib.sha256(canonical(x)).hexdigest()


def commitment_of(config, seeds) -> str:
    """Each seed holds 256 random bits, so the hash hides them without a separate salt."""
    return digest({"config": config, "seeds": seeds})


def scoring_sha256() -> str:
    root, h = Path(deadreckon.__file__).parent, hashlib.sha256()
    files = [f for part in _SCORING for f in ([root / part] if part.endswith(".py") else (root / part).rglob("*"))
             if f.suffix in (".py", ".yaml")]
    for f in sorted(files, key=lambda f: f.relative_to(root).as_posix()):
        body = f.read_bytes().replace(b"\r\n", b"\n")
        h.update(f"{f.relative_to(root).as_posix()} {len(body)}\n".encode() + body)
    return h.hexdigest()


def _create_file(path: Path, body: bytes, mode):
    """Appears whole or not at all, and never replaces anything."""
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "wb") as f:
            f.write(body)
            f.flush()
            os.fsync(f.fileno())
        os.link(tmp, path)
    except FileExistsError:
        raise RoundError(f"{path} already exists") from None
    finally:
        if tmp.exists():
            tmp.unlink()


def _publish(path: Path, body: bytes):
    """Repeatable, so a crash between a private file and its public one heals on the next command."""
    if not path.exists():
        _create_file(path, body, 0o644)
    elif path.read_bytes() != body:
        raise RoundError(f"{path} does not match the admin directory")


def _config(threat, flights, image, limits):
    threats.get(threat)
    if not 1 <= flights <= MAX_FLIGHTS:
        raise RoundError(f"flights must be 1 to {MAX_FLIGHTS}")
    if limits["memory_mb"] < 64 or limits["pids"] < 8 or limits["flight_seconds"] < 1 \
            or not 0.1 <= limits["cpus"] <= 64:
        raise RoundError("needs at least 64 MB, 8 processes, 1 second, and 0.1 to 64 CPUs")
    return {"format": FORMAT, "threat": threat, "flights": flights, "image": image, "limits": limits,
            "sim_version": SIM_VERSION, "weights_version": load_weights()["version"],
            "scoring_sha256": scoring_sha256()}


def create(admin, public, threat, flights, image, limits) -> str:
    """`image` must be a content ID. Returns the commitment."""
    admin, public = Path(admin).resolve(), Path(public).resolve()
    if admin == public or admin in public.parents or public in admin.parents:
        raise RoundError("the admin and public directories must be separate")
    for d in (admin, public):
        if d.exists():
            raise RoundError(f"{d} already exists")
    config = _config(threat, flights, image, limits)
    seeds = [secrets.token_hex(32) for _ in range(flights)]
    commitment = commitment_of(config, seeds)
    for d in (admin, admin / "receipts"):
        d.mkdir(mode=0o700)
    for d in (public, public / "receipts"):
        d.mkdir()
    _create_file(admin / "secret.json", canonical({"config": config, "seeds": seeds}), 0o600)
    _publish(public / "round.json", canonical({"config": config, "commitment": commitment}))
    return commitment


def _load(admin, public):
    admin, public = Path(admin).resolve(), Path(public).resolve()
    if os.name == "posix" and admin.stat().st_mode & 0o077:
        raise RoundError(f"{admin} is open to other users; chmod 700 it")
    secret = json.loads((admin / "secret.json").read_bytes())
    config, seeds = secret["config"], secret["seeds"]
    commitment = commitment_of(config, seeds)
    _publish(public / "round.json", canonical({"config": config, "commitment": commitment}))
    if config["scoring_sha256"] != scoring_sha256():
        raise RoundError("the simulator or scorer has changed since this round was created")
    return admin, public, config, seeds, commitment


def _lock(admin, public, commitment, specs):
    """Fixes the entries, all of them, before the first flight. Reads their source, never runs it."""
    path = admin / "entries.json"
    if specs:
        entries, sources = [], {}
        for spec in specs:
            name, _, rest = spec.partition("=")
            file, _, cls = rest.rpartition(":")
            if not NAME.fullmatch(name) or not file.endswith(".py") or not cls.isidentifier():
                raise RoundError(f"{spec!r}: expected name=path/to/file.py:Class, name in a-z 0-9 _ -")
            if name in sources:
                raise RoundError(f"two entries are called {name}")
            with open(file, "rb") as f:
                body = f.read(MAX_SOURCE + 1)
            if len(body) > MAX_SOURCE:
                raise RoundError(f"{name}: source is over {MAX_SOURCE} bytes")
            try:
                sources[name] = body.decode("utf-8")
            except UnicodeDecodeError:
                raise RoundError(f"{name}: source is not UTF-8") from None
            entries.append({"name": name, "class": cls, "source_sha256": hashlib.sha256(body).hexdigest()})
        if path.exists():
            raise RoundError("entries are already locked; run without --entry to finish the round")
        _create_file(path, canonical({"entries": entries, "sources": sources}), 0o600)
    elif not path.exists():
        raise RoundError("name at least one --entry")
    held = json.loads(path.read_bytes())
    _publish(public / "entries.json", canonical({"commitment": commitment, "entries": held["entries"]}))
    return held["entries"], held["sources"]


def _request(threat, seeds, name, logs, trails):
    s = slice(SCORE_EVERY - 1, None, SCORE_EVERY)
    runs = [(log.sha256(), *trail.scored(), trail.flags[s]) for log, trail in zip(logs, trails)]
    return make_request(threat, seeds, name, runs)


def _receipt(entry, source, config, seeds, commitment, say):
    logs, _ = simulate(config["threat"], tuple(seeds))
    out = {"commitment": commitment, **entry, "status": "void", "reason": None, "request": None, "report": None}
    trails = []
    try:
        for i, log in enumerate(logs, 1):
            say(f"  {entry['name']}: flight {i}/{len(logs)}")
            trails.append(sandbox.fly(config["image"], source, entry["class"], log, config["limits"]))
    except EstimatorFailed as e:  # anything else is our fault, and leaves no receipt
        out["reason"] = f"flight {len(trails) + 1}: {e}"
        return out
    request = _request(config["threat"], seeds, entry["name"], logs, trails)
    try:
        report = score(request)
        canonical(report)  # raises ValueError if any figure is not finite
    except (ScoreError, np.linalg.LinAlgError, ValueError) as e:
        out["reason"] = f"cannot be scored: {sandbox.printable(str(e))}"
    else:
        out.update(status="scored", request=request, report=report)
    return out


def run(admin, public, specs=(), say=print) -> dict:
    """Flies every locked entry that has no receipt yet. Returns {name: receipt digest}."""
    admin, public, config, seeds, commitment = _load(admin, public)
    sandbox.check_host()
    if sandbox.resolve_image(config["image"]) != config["image"]:
        raise RoundError("the round's image is not on this machine")
    entries, sources = _lock(admin, public, commitment, specs)
    digests = {}
    for entry in entries:
        name = entry["name"]
        path = admin / "receipts" / f"{name}.json"
        if not path.exists():
            receipt = _receipt(entry, sources[name].encode("utf-8"), config, seeds, commitment, say)
            _create_file(path, canonical(receipt), 0o600)
        digests[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        _publish(public / "receipts" / f"{name}.sha256", f"{digests[name]}  {name}.json\n".encode())
    return digests


def reveal(admin, public, include_sources=False) -> dict:
    """Checks the whole round the way a stranger would, and only then publishes the seeds."""
    admin, public, config, seeds, commitment = _load(admin, public)
    entries, sources = _lock(admin, public, commitment, ())
    receipts, published = {}, {}
    for name in (e["name"] for e in entries):
        path = admin / "receipts" / f"{name}.json"
        if not path.exists():
            raise RoundError(f"{name} has not finished; use run first")
        receipts[name] = json.loads(path.read_bytes())
        published[name] = (public / "receipts" / f"{name}.sha256").read_text().split()[0]
    bundle = {"config": config, "commitment": commitment, "seeds": seeds, "entries": entries, "receipts": receipts}
    if include_sources:
        bundle["sources"] = sources
    verify(bundle, commitment, digest({"commitment": commitment, "entries": entries}), published)
    _publish(public / "bundle.json", canonical(bundle))
    return bundle


def _same(a, b) -> bool:
    """Equal, but for the last digits of floats, which differ between CPUs."""
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(map(_same, a, b))
    if isinstance(a, float) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-9)
    return a == b


def _require(ok, message):
    if not ok:
        raise VerifyError(message)


def verify(bundle, commitment, entries_sha256=None, receipts=None) -> list:
    """Offline. `commitment` must come from the announcement, not from the bundle. Returns fresh reports."""
    try:
        return _verify(bundle, commitment, entries_sha256, receipts or {})
    except VerifyError:
        raise
    except (KeyError, TypeError, AttributeError, ValueError, LookupError, np.linalg.LinAlgError) as e:
        raise VerifyError(f"malformed bundle: {type(e).__name__}: {sandbox.printable(str(e))[:200]}") from None


def _verify(bundle, commitment, entries_sha256, digests):
    config, seeds, entries, held = (bundle[k] for k in ("config", "seeds", "entries", "receipts"))
    _require(bundle["commitment"] == commitment, "this is not the round that was announced")
    _require(commitment_of(config, seeds) == commitment, "the seeds or configuration do not match the commitment")
    _require(config["format"] == FORMAT, "unknown bundle format")
    _require(len(seeds) == config["flights"] == len(set(seeds))
             and all(re.fullmatch(r"[0-9a-f]{64}", s) for s in seeds), "seeds are not distinct 256-bit strings")
    _require(config["scoring_sha256"] == scoring_sha256(),
             "this deadreckon's simulator or scorer differs from the round's; check out the version it used")
    names = [e["name"] for e in entries]
    _require(all(NAME.fullmatch(n) for n in names) and len(set(names)) == len(names), "bad entry names")
    if entries_sha256 is not None:
        _require(digest({"commitment": commitment, "entries": entries}) == entries_sha256,
                 "the entries are not the ones locked before the first flight")
    _require(set(held) == set(names), "entries and receipts do not match up")
    _require(set(digests) <= set(names), "a published receipt is missing from the bundle")
    for name, want in digests.items():
        _require(digest(held[name]) == want, f"{name}: the receipt was altered after its digest was published")
    for name, text in bundle.get("sources", {}).items():
        want = next(e["source_sha256"] for e in entries if e["name"] == name)
        _require(hashlib.sha256(text.encode("utf-8")).hexdigest() == want, f"{name}: source does not match its hash")

    reports = []
    for entry in entries:
        name, r = entry["name"], held[entry["name"]]
        _require(r["commitment"] == commitment and all(r[k] == entry[k] for k in entry),
                 f"{name}: the receipt belongs to another round or entry")
        if r["status"] == "void":
            _require(r["report"] is None and r["request"] is None and isinstance(r["reason"], str),
                     f"{name}: a void entry cannot carry a score")
            continue
        _require(r["status"] == "scored", f"{name}: unknown status")
        req = r["request"]
        _require(req["threat"] == config["threat"] and req["seeds"] == seeds and req["estimator"] == name,
                 f"{name}: the scored request is not for this round")
        try:
            fresh = score(req)
        except ScoreError as e:
            raise VerifyError(f"{name}: {sandbox.printable(str(e))}") from None
        _require(_same(fresh, r["report"]), f"{name}: the published score is not what the scorer gives")
        reports.append(fresh)
    return reports
