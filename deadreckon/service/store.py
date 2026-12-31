"""Teams, tokens, jobs and results: one SQLite file and one folder per job.

Every read or write of a job takes the team it belongs to, so a request can't reach another team's data by
guessing a number. Tokens are stored as hashes.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

ROLES = ("viewer", "member", "admin")  # each can do everything the ones before it can
LEASE = 900  # s a worker may stay silent before its job goes back in the queue
ATTEMPTS = 3
FILES = ("recording.json", "replays.json", "comparison.json", "new-failures.json", "report.html", "estimator.py")
SCHEMA = """
create table if not exists teams(id integer primary key, name text unique not null, retention_days integer not null,
    max_waiting integer not null default 5, created real not null);
create table if not exists tokens(id integer primary key, team integer not null references teams(id) on delete cascade,
    name text not null, role text not null, sha256 text unique not null, created real not null, expires real, used real, revoked real);
create table if not exists jobs(id text primary key, team integer not null references teams(id) on delete cascade,
    label text not null, author text not null, request text not null, state text not null, created real not null,
    started real, finished real, worker text, lease real, attempts integer not null default 0,
    done integer not null default 0, total integer not null, summary text, error text);
create index if not exists waiting on jobs(state, created);
create table if not exists audit(time real not null, team integer, actor text not null, action text not null, detail text not null);
"""


class Refused(ValueError):
    """Something the caller may not do, with a reason they can be shown."""


def clean(text, what, most=80):
    text = " ".join(str(text).split())
    if not text or len(text) > most or not text.isprintable():
        raise Refused(f"{what} must be 1 to {most} printable characters")
    return text


class Store:
    def __init__(self, root, shared=False):
        """`shared` lets the folder's group write too, so that the web server and the worker can be different users."""
        self.root, self.mode = Path(root), 0o770 if shared else 0o700
        self.root.mkdir(parents=True, exist_ok=True, mode=self.mode)
        (self.root / "jobs").mkdir(exist_ok=True, mode=self.mode)
        new = not (self.root / "service.db").exists()
        with self.db() as db:
            db.executescript(SCHEMA)
        if new:
            os.chmod(self.root / "service.db", self.mode & 0o666)

    @contextmanager
    def db(self):
        """One transaction. It takes the write lock at once, so that two workers can't claim the same job."""
        db = sqlite3.connect(self.root / "service.db", timeout=30, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("pragma journal_mode=wal")
            db.execute("pragma foreign_keys=on")
            db.execute("begin immediate")
            yield db
            if db.in_transaction:
                db.execute("commit")
        except BaseException:
            if db.in_transaction:
                db.execute("rollback")
            raise
        finally:
            db.close()

    @staticmethod
    def note(db, team, actor, action, detail=""):
        db.execute("insert into audit values(?,?,?,?,?)", (time.time(), team, actor, action, str(detail)[:200]))

    # --- teams and tokens

    def add_team(self, name, retention_days=30):
        name = clean(name, "the team name")
        if not 1 <= int(retention_days) <= 3650:
            raise Refused("retention must be 1 to 3650 days")
        with self.db() as db:
            try:
                team = db.execute("insert into teams(name, retention_days, created) values(?,?,?)", (name, int(retention_days), time.time())).lastrowid
            except sqlite3.IntegrityError:
                raise Refused("there is already a team with that name") from None
            self.note(db, team, "operator", "team created", name)
        return team

    def team_id(self, name):
        with self.db() as db:
            row = db.execute("select id from teams where name=?", (name,)).fetchone()
        if not row:
            raise Refused(f"no team is called {name!r}")
        return row["id"]

    def set_retention(self, team, days, actor):
        if not 1 <= int(days) <= 3650:
            raise Refused("retention must be 1 to 3650 days")
        with self.db() as db:
            db.execute("update teams set retention_days=? where id=?", (int(days), team))
            self.note(db, team, actor, "retention changed", f"{int(days)} days")

    def remove_team(self, team):
        """The team, its tokens, its jobs and every file. The audit trail keeps only that it happened."""
        with self.db() as db:
            ids = [r["id"] for r in db.execute("select id from jobs where team=?", (team,))]
            db.execute("delete from teams where id=?", (team,))
            db.execute("delete from audit where team=?", (team,))
            self.note(db, None, "operator", "team removed", f"{len(ids)} jobs")
        for i in ids:
            shutil.rmtree(self.root / "jobs" / i, ignore_errors=True)

    def add_token(self, team, name, role, actor="operator", days=365):
        """The token itself. It is shown once and can't be recovered."""
        if role not in ROLES:
            raise Refused(f"the role must be one of {', '.join(ROLES)}")
        if days is not None and not 1 <= days <= 3650:
            raise Refused("a token must expire in 1 to 3650 days")
        token = "dr_" + secrets.token_urlsafe(32)
        with self.db() as db:
            db.execute("insert into tokens(team, name, role, sha256, created, expires) values(?,?,?,?,?,?)",
                       (team, clean(name, "the token name"), role, hashlib.sha256(token.encode()).hexdigest(), time.time(),
                        time.time() + 86400 * days if days else None))
            self.note(db, team, actor, "token created", f"{name} ({role})")
        return token

    def revoke(self, team, token_id, actor):
        with self.db() as db:
            n = db.execute("update tokens set revoked=? where id=? and team=? and revoked is null", (time.time(), token_id, team)).rowcount
            if not n:
                raise Refused("no such token")
            self.note(db, team, actor, "token revoked", token_id)

    def tokens(self, team):
        with self.db() as db:
            return [dict(r) for r in db.execute("select id, name, role, created, expires, used, revoked from tokens where team=? order by id", (team,))]

    def who(self, token):
        """The live token's row joined with its team, or None."""
        digest = hashlib.sha256(str(token).encode()).hexdigest()
        with self.db() as db:
            row = db.execute("""select tokens.id, tokens.name, role, team, teams.name as team_name, retention_days, max_waiting from tokens
                join teams on teams.id = team where sha256=? and revoked is null and (expires is null or expires > ?)""",
                             (digest, time.time())).fetchone()
            if row:
                db.execute("update tokens set used=? where id=?", (time.time(), row["id"]))
        return dict(row) if row else None

    # --- jobs

    def submit(self, team, author, request, source: bytes):
        """Queues a checked request. Returns the job's id."""
        job, flights = secrets.token_hex(8), len(request["cases"]) * request["runs"]
        with self.db() as db:
            most = db.execute("select max_waiting from teams where id=?", (team,)).fetchone()["max_waiting"]
            if db.execute("select count(*) as n from jobs where team=? and state in ('queued','running')", (team,)).fetchone()["n"] >= most:
                raise Refused(f"the team already has {most} jobs waiting or running")
            if request.get("baseline"):
                base = db.execute("select state, request from jobs where id=? and team=?", (request["baseline"], team)).fetchone()
                if not base or base["state"] != "done":
                    raise Refused("the baseline must be one of your team's finished jobs")
                old = json.loads(base["request"])
                if any(old[k] != request[k] for k in ("cases", "seed", "runs", "limit")):
                    raise Refused("the baseline used different scenarios, seeds, runs or limit, so the two can't be compared")
            folder = self.folder(job)
            folder.mkdir(mode=self.mode)
            (folder / "estimator.py").write_bytes(source)
            db.execute("insert into jobs(id, team, label, author, request, state, created, total) values(?,?,?,?,?,'queued',?,?)",
                       (job, team, request["label"], author, json.dumps(request), time.time(), flights))
            self.note(db, team, author, "job submitted", job)
        return job

    def folder(self, job):
        if not re.fullmatch(r"[0-9a-f]{16}", str(job)):
            raise Refused("no such job")
        return self.root / "jobs" / job

    def job(self, team, job):
        with self.db() as db:
            row = db.execute("select * from jobs where id=? and team=?", (str(job), team)).fetchone()
        if not row:
            raise Refused("no such job")
        return _job(row)

    def jobs(self, team, most=200):
        with self.db() as db:
            return [_job(r) for r in db.execute("select * from jobs where team=? order by created desc limit ?", (team, most))]

    def file(self, team, job, name):
        self.job(team, job)  # checks that it is theirs
        path = self.folder(job) / name
        if name not in FILES or not path.is_file():
            raise Refused("no such file")
        return path.read_bytes()

    def cancel(self, team, job, actor):
        with self.db() as db:
            if not db.execute("update jobs set state='cancelled', finished=? where id=? and team=? and state in ('queued','running')",
                              (time.time(), job, team)).rowcount:
                raise Refused("that job is not waiting or running")
            self.note(db, team, actor, "job cancelled", job)

    def delete(self, team, job, actor):
        folder = self.folder(job)
        with self.db() as db:
            if not db.execute("delete from jobs where id=? and team=? and state not in ('queued','running')", (job, team)).rowcount:
                raise Refused("only finished jobs can be deleted; cancel it first")
            self.note(db, team, actor, "job deleted", job)
        shutil.rmtree(folder, ignore_errors=True)

    def history(self, team, most=200):
        with self.db() as db:
            return [dict(r) for r in db.execute("select time, actor, action, detail from audit where team=? order by time desc limit ?", (team, most))]

    # --- the worker's side

    def claim(self, worker):
        """The next job, or None. Teams take turns: the one that was served longest ago goes first."""
        now = time.time()
        with self.db() as db:
            for r in db.execute("select id, team, attempts from jobs where state='running' and lease < ?", (now,)).fetchall():
                if r["attempts"] >= ATTEMPTS:
                    db.execute("update jobs set state='failed', finished=?, error=? where id=?",
                               (now, f"the worker disappeared {ATTEMPTS} times", r["id"]))
                else:
                    db.execute("update jobs set state='queued', worker=null, done=0 where id=?", (r["id"],))
                self.note(db, r["team"], "service", "worker lost", r["id"])
            row = db.execute("""select * from jobs where state='queued' order by
                (select coalesce(max(started), 0) from jobs as j where j.team = jobs.team), created limit 1""").fetchone()
            if not row:
                return None
            db.execute("update jobs set state='running', started=?, worker=?, lease=?, attempts=attempts+1, done=0 where id=?",
                       (now, worker, now + LEASE, row["id"]))
            return _job(db.execute("select * from jobs where id=?", (row["id"],)).fetchone())

    def orphans(self):
        """Jobs left running by a worker that is known to be gone go back at once, without waiting for their lease."""
        with self.db() as db:
            db.execute("update jobs set lease=0 where state='running'")

    def beat(self, job, worker, done):
        """Records progress. False means stop: the job was cancelled or given to someone else."""
        with self.db() as db:
            return bool(db.execute("update jobs set lease=?, done=? where id=? and worker=? and state='running'",
                                   (time.time() + LEASE, done, job, worker)).rowcount)

    def finish(self, job, worker, summary=None, error=None):
        with self.db() as db:
            n = db.execute("update jobs set state=?, done=case when ? then done else total end, finished=?, summary=?, error=?, lease=null "
                           "where id=? and worker=? and state='running'", ("failed" if error else "done", bool(error), time.time(), json.dumps(summary) if summary else None, error, job, worker)).rowcount
            if n:
                team = db.execute("select team from jobs where id=?", (job,)).fetchone()["team"]
                self.note(db, team, "service", "job failed" if error else "job finished", job)
        return bool(n)

    def release(self, job, worker):
        """Puts a job back untouched, when the fault is the service's own."""
        with self.db() as db:
            db.execute("update jobs set state=case when attempts >= ? then 'failed' else 'queued' end, error='the sandbox was unavailable', "
                       "worker=null, lease=null, done=0 where id=? and worker=? and state='running'", (ATTEMPTS, job, worker))

    # --- upkeep

    def purge(self, now=None):
        """Deletes finished jobs past their team's retention, files with no job, and old audit lines. Returns how many jobs."""
        now = now or time.time()
        with self.db() as db:
            old = [r["id"] for r in db.execute("""select jobs.id from jobs join teams on teams.id = team where state in ('done','failed','cancelled')
                and finished < ? - 86400.0 * retention_days""", (now,))]
            db.executemany("delete from jobs where id=?", [(i,) for i in old])
            db.execute("delete from audit where time < ?", (now - 365 * 86400,))
            known = {r["id"] for r in db.execute("select id from jobs")}
            for d in (self.root / "jobs").iterdir():
                if d.name not in known:
                    shutil.rmtree(d, ignore_errors=True)
        return len(old)

    def backup(self, path):
        """A consistent copy of the database, taken while the service runs. Copy the jobs folder after it."""
        if Path(path).exists():
            raise Refused(f"{path} already exists")
        a, b = sqlite3.connect(self.root / "service.db"), sqlite3.connect(path)
        try:
            a.backup(b)
            os.chmod(path, 0o600)
        finally:
            a.close(), b.close()

    def health(self):
        with self.db() as db:
            n = dict(db.execute("select state, count(*) from jobs group by state").fetchall())
            oldest = db.execute("select min(created) as t from jobs where state='queued'").fetchone()["t"]
        return {"waiting": n.get("queued", 0), "running": n.get("running", 0), "oldest_waiting_s": round(time.time() - oldest) if oldest else 0,
                "free_gb": round(shutil.disk_usage(self.root).free / 2 ** 30, 1)}


def _job(row):
    d = dict(row)
    d["request"], d["summary"] = json.loads(d["request"]), json.loads(d["summary"]) if d["summary"] else None
    return d
