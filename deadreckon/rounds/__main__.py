from __future__ import annotations

import argparse
import json
import signal
import sys

from .. import threats
from ..bench.cli import table
from . import audit, sandbox


def _results(reports, receipts):
    if reports:
        print(table(reports))
    for name, r in sorted(receipts.items()):
        if r["status"] == "void":
            print(f"void: {name}: {sandbox.printable(r['reason'])[-300:]}")


def _receipt_arg(text):
    name, _, sha = text.partition("=")
    if not sha:
        raise argparse.ArgumentTypeError("expected NAME=SHA256")
    return name, sha


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m deadreckon.rounds",
                                 description="Ranked rounds: secret seeds, sandboxed entries, a public audit.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create", help="draw secret seeds and commit to them and the configuration")
    r = sub.add_parser("run", help="lock the entries and fly them, one container and one flight at a time")
    v = sub.add_parser("reveal", help="check the finished round, then publish its seeds and audit bundle")
    for p in (c, r, v):
        p.add_argument("--admin", required=True, metavar="DIR", help="private; holds the seeds")
        p.add_argument("--public", required=True, metavar="DIR", help="publish what appears here")
    c.add_argument("--threat", default="slow_drift", choices=sorted(threats.THREATS))
    c.add_argument("--flights", type=int, default=100, help=f"1 to {audit.MAX_FLIGHTS} (default 100)")
    c.add_argument("--image", default="deadreckon-rounds", help="local image built from Dockerfile.rounds")
    for key, value in sandbox.LIMITS.items():
        c.add_argument("--" + key.replace("_", "-"), type=type(value), default=value, help=f"default {value}")
    r.add_argument("--entry", action="append", default=[], metavar="NAME=FILE.py:CLASS",
                   help="repeatable, first run only; leave out to finish an interrupted round")
    v.add_argument("--include-sources", action="store_true", help="publish the entries' source code too")
    k = sub.add_parser("verify", help="recompute everything in a bundle, offline and without Docker")
    k.add_argument("bundle")
    k.add_argument("--commitment", required=True, help="as announced before the round, not from the bundle")
    k.add_argument("--entries-sha256", help="as announced when the entries were locked")
    k.add_argument("--receipt", action="append", default=[], type=_receipt_arg, metavar="NAME=SHA256",
                   help="as announced before the reveal; repeatable")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "create":
            sandbox.check_host()
            limits = {key: getattr(a, key) for key in sandbox.LIMITS}
            print("commitment", audit.create(a.admin, a.public, a.threat, a.flights,
                                             sandbox.resolve_image(a.image), limits))
            print(f"Announce it, with {a.public}/round.json, before accepting entries. Keep {a.admin} private.")
        elif a.cmd == "run":
            for name, sha in audit.run(a.admin, a.public, a.entry, lambda s: print(s, flush=True)).items():
                print(f"receipt {name}={sha}")
            with open(f"{a.public}/entries.json", "rb") as f:
                print("entries", audit.digest(json.load(f)))
            print("Announce these before the reveal.")
        elif a.cmd == "reveal":
            bundle = audit.reveal(a.admin, a.public, a.include_sources)
            _results([x["report"] for x in bundle["receipts"].values() if x["report"]], bundle["receipts"])
            print(f"Wrote {a.public}/bundle.json. The seeds are now public.")
        else:
            with open(a.bundle, "rb") as f:
                bundle = json.load(f)
            reports = audit.verify(bundle, a.commitment, a.entries_sha256, dict(a.receipt))
            _results(reports, bundle["receipts"])
            print("verified: seeds and configuration match the commitment; every score recomputed.")
            unchecked = sorted(set(bundle["receipts"]) - {n for n, _ in a.receipt})
            if a.entries_sha256 is None:
                print("not checked: that the entry list is the one announced (--entries-sha256)")
            if unchecked:
                print("not checked: that these receipts predate the reveal (--receipt): " + ", ".join(unchecked))
    except (audit.RoundError, audit.VerifyError, sandbox.SandboxError, OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so that a stopped run still removes its container
    sys.exit(main())
