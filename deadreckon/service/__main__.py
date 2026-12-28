"""python -m deadreckon.service: run and look after a hosted deadreckon. See docs/hosting.md."""
from __future__ import annotations

import argparse
import json
import os
import sys

from ..rounds.sandbox import LIMITS, SandboxError
from .store import ROLES, Refused, Store


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m deadreckon.service", description=__doc__)
    p.add_argument("--data", required=True, metavar="DIR", help="where the database and results live")
    p.add_argument("--shared", action="store_true", help="let the data folder's group write, for a web user and a worker user")
    sub = p.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("web", help="serve the page and the API")
    w.add_argument("--host", default="127.0.0.1")
    w.add_argument("--port", type=int, default=8421)
    w.add_argument("--https", action="store_true", help="it is reached over HTTPS: mark cookies Secure and send HSTS")
    w.add_argument("--behind-proxy", action="store_true", help="believe the last X-Forwarded-For address")
    k = sub.add_parser("worker", help="fly queued tests in containers")
    k.add_argument("--image", default="deadreckon-rounds")
    k.add_argument("--flight-seconds", type=int, default=120)
    k.add_argument("--once", action="store_true", help="stop when the queue is empty")
    t = sub.add_parser("add-team")
    t.add_argument("name")
    t.add_argument("--retention-days", type=int, default=30)
    d = sub.add_parser("remove-team", help="delete a team and everything it stored")
    d.add_argument("name")
    d.add_argument("--yes", action="store_true", required=True)
    a = sub.add_parser("add-token", help="prints a new token once")
    a.add_argument("team")
    a.add_argument("name")
    a.add_argument("--role", choices=ROLES, default="admin")
    a.add_argument("--days", type=int, default=90)
    sub.add_parser("purge", help="delete what is past its retention; the worker also does this every hour")
    sub.add_parser("health", help="queue and disk, as JSON; exits 1 if work is stuck or the disk is nearly full")
    b = sub.add_parser("backup", help="copy the database safely while it is in use")
    b.add_argument("file")
    a = p.parse_args(argv)
    try:
        os.umask(0o007 if a.shared else 0o077)
        store = Store(a.data, a.shared)
        if a.cmd == "web":
            from .web import server
            s = server(store, a.host, a.port, a.https, a.behind_proxy)
            print(f"Serving on http://{a.host}:{s.server_port}", flush=True)
            try:
                s.serve_forever()
            except KeyboardInterrupt:
                pass
        elif a.cmd == "worker":
            from .worker import only_worker, sandboxed, work
            try:
                fly = sandboxed(a.image, {**LIMITS, "flight_seconds": a.flight_seconds})
                with only_worker(store):
                    work(store, fly, a.once)
            except KeyboardInterrupt:
                pass
        elif a.cmd == "add-team":
            store.add_team(a.name, a.retention_days)
            print(f"Created {a.name}. Next: add-token {a.name!r} YOUR_NAME")
        elif a.cmd == "remove-team":
            store.remove_team(store.team_id(a.name))
            print(f"Removed {a.name} and its files. Backups you made still hold them.")
        elif a.cmd == "add-token":
            print(store.add_token(store.team_id(a.team), a.name, a.role, days=a.days))
        elif a.cmd == "purge":
            print(f"Deleted {store.purge()} jobs")
        elif a.cmd == "backup":
            store.backup(a.file)
        elif a.cmd == "health":
            h = store.health()
            print(json.dumps(h))
            return int(h["free_gb"] < 2 or (h["oldest_waiting_s"] > 3600 and not h["running"]))
    except (Refused, SandboxError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
