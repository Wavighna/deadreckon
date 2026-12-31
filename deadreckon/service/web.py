"""The web page and the JSON API. Both go through Store, and both check the caller's team and role first.

There is no JavaScript here except inside reports, and those are served in a sandboxed origin of their own.
"""
from __future__ import annotations

import ast
import base64
import hmac
import hashlib
import json
import math
import re
import secrets
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .. import threats
from ..bench.gate import SUITE
from ..reporting import CSS, esc, table
from .store import FILES, ROLES, Refused, Store, clean

MAX_BODY, MAX_SOURCE = 1 << 20, 256 << 10
MAX_CASES, MAX_RUNS, MAX_FLIGHTS = 20, 50, 400
SESSION = 12 * 3600
STATES = {"queued": "Waiting", "running": "Flying", "done": "Done", "failed": "Failed", "cancelled": "Cancelled"}
STYLE = """
nav{display:flex;gap:18px;align-items:center;flex-wrap:wrap}nav a{color:var(--ink)}a{color:var(--green)}
form.inline{display:inline}form.sheet{background:#fff;border:1px solid var(--line);border-radius:10px;padding:20px;display:grid;gap:14px;max-width:640px}
input:not([type=file]):not([type=hidden]),textarea{font:inherit;color:var(--ink);width:100%;padding:8px 10px;border:1px solid #91a7a1;border-radius:6px;background:#fff}
textarea{font:13px/1.6 ui-monospace,monospace;min-height:190px}.pair{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}
button.go{background:var(--green);color:#fff;border-color:var(--green);padding:9px 18px;justify-self:start}button.go:hover{background:#00574e}
.note{background:#fff0dc;border-radius:8px;padding:12px 16px;max-width:76ch}h1{font-size:36px;margin:28px 0 12px}label span{font-weight:400;color:#46615f}
"""


def check_source(source: bytes):
    if not source or len(source) > MAX_SOURCE:
        raise Refused(f"send one Python file of at most {MAX_SOURCE >> 10} KB")
    try:
        text = source.decode("utf-8")
        if "\0" in text:
            raise ValueError
        ast.parse(text)  # reads it; runs nothing
    except (UnicodeDecodeError, SyntaxError, ValueError, RecursionError, MemoryError):
        raise Refused("that file is not valid Python 3 in UTF-8") from None


def check_request(x) -> dict:
    """A job request with every field checked and nothing else in it."""
    def number(k, default, lo, hi, kind=int):
        try:
            v = kind(x.get(k, default))
        except (TypeError, ValueError, OverflowError):
            raise Refused(f"{k} must be a number") from None
        if not (math.isfinite(v) and lo <= v <= hi):
            raise Refused(f"{k} must be from {lo} to {hi}")
        return v

    cls = str(x.get("class", ""))
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,99}", cls):
        raise Refused("class must be the name of the estimator class in your file")
    cases = x.get("cases") or list(SUITE)
    if not isinstance(cases, list) or len(cases) > MAX_CASES or not all(isinstance(c, str) and len(c) <= 300 for c in cases):
        raise Refused(f"cases must be a list of at most {MAX_CASES} scenarios")
    for c in cases:
        try:
            threats.get(c)
        except ValueError as e:
            raise Refused(str(e)) from None
    out = {"label": clean(x.get("label") or cls, "the label"), "class": cls, "cases": list(dict.fromkeys(cases)),
           "seed": number("seed", 200000, 0, 10 ** 12), "runs": number("runs", 5, 1, MAX_RUNS),
           "limit": number("limit", 50.0, 1, 10000, float), "baseline": str(x.get("baseline") or "")}
    if len(out["cases"]) * out["runs"] > MAX_FLIGHTS:
        raise Refused(f"at most {MAX_FLIGHTS} flights per job")
    return out


def public(job):
    """What the API says about a job."""
    return {k: job[k] for k in ("id", "label", "author", "request", "state", "created", "started", "finished", "done", "total", "summary", "error")}


def _when(t):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(t)) if t else "never"


class Sessions:
    """Browser sessions, in memory: restarting the web server signs everyone out."""

    def __init__(self):
        self.key, self.live, self.failed, self.lock = secrets.token_bytes(32), {}, {}, threading.Lock()

    def open(self, token):
        sid = secrets.token_urlsafe(32)
        with self.lock:
            now = time.time()
            self.live = {k: v for k, v in self.live.items() if v[1] > now}
            self.live[sid] = token, now + SESSION
        return sid

    def token(self, sid):
        with self.lock:
            found = self.live.get(sid)
        return found[0] if found and found[1] > time.time() else None

    def close(self, sid):
        with self.lock:
            self.live.pop(sid, None)

    def csrf(self, sid):
        return hmac.new(self.key, sid.encode(), hashlib.sha256).hexdigest()

    def allowed(self, address, failed=False):
        """At most 10 wrong tokens per address in 5 minutes."""
        with self.lock:
            now = time.time()
            if len(self.failed) > 10000:
                self.failed.clear()
            recent = [t for t in self.failed.get(address, []) if t > now - 300] + [now] * failed
            self.failed[address] = recent
            return len(recent) <= 10 - (not failed)


class Handler(BaseHTTPRequestHandler):
    server_version, sys_version, protocol_version, timeout = "deadreckon", "", "HTTP/1.1", 30
    store: Store
    sessions: Sessions
    https = proxied = False

    def log_message(self, form, *args):
        pass  # the request line can hold nothing secret, but addresses are personal data: the proxy decides

    # --- replies

    def send(self, code, body, kind="text/html; charset=utf-8", headers=(), policy=None):
        body = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        for k, v in (("Content-Type", kind), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
                     ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "same-origin"), ("X-Frame-Options", "DENY"),
                     ("Content-Security-Policy", policy or "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"),
                     *((("Strict-Transport-Security", "max-age=31536000"),) if self.https else ()), *headers):
            self.send_header(k, v)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, code, x):
        self.send(code, json.dumps(x), "application/json")

    def go(self, where, headers=()):
        self.send(303, b"", headers=(("Location", where), *headers))

    def page(self, title, body, me=None, code=200, note=""):
        if me:
            links = [("/", "Tests"), ("/new", "New test")] if me["role"] != "viewer" else [("/", "Tests")]
            links += [("/team", "Team")] if me["role"] == "admin" else []
            nav = f"<nav>{''.join(f'<a href={h!r}>{t}</a>' for h, t in links)}<span>{esc(me['team_name'])}</span>{self.button('/logout', 'Sign out')}</nav>"
        else:
            nav = ""
        note = f"<p class='note' role='status'>{esc(note)}</p>" if note else ""
        self.send(code, f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(title)} · deadreckon</title><style>{CSS}{STYLE}</style></head><body><main><header><b>deadreckon</b>{nav}</header>
<h1>{esc(title)}</h1>{note}{body}<footer>Simulated navigation tests. Not a certification of anything.</footer></main></body></html>""")

    def button(self, where, text, **fields):
        hidden = "".join(f"<input type='hidden' name='{esc(k)}' value='{esc(v)}'>" for k, v in {"csrf": self.csrf, **fields}.items())
        return f"<form class='inline' method='post' action='{esc(where)}'>{hidden}<button>{esc(text)}</button></form>"

    # --- who is asking

    def address(self):
        # Only a proxy we were told about may speak for someone else. It appends the real address last.
        said = self.headers.get("X-Forwarded-For", "").split(",")[-1].strip() if self.proxied else ""
        return said or self.client_address[0]

    def caller(self):
        """(team member or None, whether they used an API token)."""
        self.sid, self.csrf = None, ""
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            if not self.sessions.allowed(self.address()):
                raise PermissionError("too many wrong tokens; wait five minutes")
            me = self.store.who(auth[7:].strip())
            if not me:
                self.sessions.allowed(self.address(), failed=True)
            return me, True
        try:
            sid = SimpleCookie(self.headers.get("Cookie", "")).get("session")
        except Exception:  # a malformed cookie is no cookie
            sid = None
        token = self.sessions.token(sid.value) if sid else None
        if token:
            self.sid, self.csrf = sid.value, self.sessions.csrf(sid.value)
            return self.store.who(token), False  # looked up every time, so a revoked token stops at once
        return None, False

    @staticmethod
    def need(me, role):
        if ROLES.index(me["role"]) < ROLES.index(role):
            raise PermissionError(f"this needs the {role} role; yours is {me['role']}")

    def body(self):
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            raise Refused("send a Content-Length")
        try:
            size = int(self.headers.get("Content-Length", 0))
        except ValueError:
            size = -1
        if not 0 <= size <= MAX_BODY:
            self.close_connection = True
            raise Refused("the request is too large")
        return self.rfile.read(size)

    # --- routing

    def do_GET(self):
        self.answer(self.get)

    do_HEAD = do_GET

    def do_POST(self):
        self.answer(self.post)

    def answer(self, handle):
        path = urlsplit(self.path).path
        api = path.startswith("/api/")
        try:
            handle(path)
        except PermissionError as e:
            self.json(403, {"error": str(e)}) if api else self.page("Not allowed", f"<p>{esc(e)}</p>", code=403)
        except Refused as e:
            code = 404 if str(e).startswith("no such") else 422
            self.json(code, {"error": str(e)}) if api else self.page("That didn't work", f"<p>{esc(e)}</p><p><a href='/'>Back to your tests</a></p>", code=code)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception as e:  # say nothing about our insides to the caller
            print(json.dumps({"error": type(e).__name__, "path": path[:200]}), flush=True)
            self.close_connection = True
            self.json(500, {"error": "internal error"}) if api else self.page("Something broke", "<p>The error was logged.</p>", code=500)

    def get(self, path):
        if path == "/healthz":
            return self.json(200, {"ok": True})
        me, bearer = self.caller()
        if not me:
            if path.startswith("/api/"):
                return self.json(401, {"error": "send a valid token as: Authorization: Bearer dr_..."})
            return self.login_page()
        if path == "/api/jobs":
            return self.json(200, {"jobs": [public(j) for j in self.store.jobs(me["team"])]})
        if path == "/":
            return self.list_page(me)
        if path == "/new":
            self.need(me, "member")
            return self.new_page(me)
        if path == "/team":
            self.need(me, "admin")
            return self.team_page(me)
        m = re.fullmatch(r"(/api)?/jobs/([0-9a-f]{16})(?:/([a-z.-]+))?", path)
        if not m:
            raise Refused("no such page")
        api, job, name = m.groups()
        if name:
            data = self.store.file(me["team"], job, name)
            if name == "report.html":
                return self.send(200, data, policy="sandbox allow-scripts; default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'")
            return self.send(200, data, "application/octet-stream", (("Content-Disposition", f'attachment; filename="{job}-{name}"'),))
        job = self.store.job(me["team"], job)
        return self.json(200, public(job)) if api else self.job_page(me, job)

    def post(self, path):
        raw = self.body()
        if path == "/login":
            return self.login(raw)
        me, bearer = self.caller()
        if path.startswith("/api/"):
            # A browser session is not accepted here, so another site can't use one through a visitor's browser.
            if not me or not bearer:
                return self.json(401, {"error": "send a valid token as: Authorization: Bearer dr_..."})
            return self.api_post(me, path, raw)
        if not me:
            return self.go("/")
        kind = self.headers.get("Content-Type", "")
        form = _multipart(raw, kind) if kind.startswith("multipart/form-data") else {k: v[-1] for k, v in parse_qs(raw.decode("utf-8", "replace"), max_num_fields=50).items()}
        if not hmac.compare_digest(_text(form, "csrf"), self.csrf):
            raise PermissionError("this form has expired; go back, reload and try again")
        if path == "/logout":
            self.sessions.close(self.sid)
            return self.go("/", (("Set-Cookie", self.cookie("", 0)),))
        if path == "/new":
            self.need(me, "member")
            source = form.get("file") or b""
            source = source if source else _text(form, "source").replace("\r\n", "\n").encode()
            check_source(source)
            request = check_request({**{k: _text(form, k) for k in ("label", "class", "seed", "runs", "limit", "baseline") if _text(form, k)},
                                     "cases": [x.strip() for x in _text(form, "cases").splitlines() if x.strip()]})
            return self.go("/jobs/" + self.store.submit(me["team"], me["name"], request, source))
        m = re.fullmatch(r"/jobs/([0-9a-f]{16})/(cancel|delete)", path)
        if m:
            self.need(me, "member")
            getattr(self.store, m[2])(me["team"], m[1], me["name"])
            return self.go("/" if m[2] == "delete" else f"/jobs/{m[1]}")
        if path.startswith("/team/"):
            self.need(me, "admin")
            if path == "/team/token":
                token = self.store.add_token(me["team"], _text(form, "name"), _text(form, "role"), me["name"], _whole(form, "days"))
                return self.team_page(me, token)
            if path == "/team/revoke":
                self.store.revoke(me["team"], _whole(form, "id"), me["name"])
                return self.go("/team")
            if path == "/team/retention":
                self.store.set_retention(me["team"], _whole(form, "days"), me["name"])
                return self.go("/team")
        raise Refused("no such page")

    def api_post(self, me, path, raw):
        self.need(me, "member")
        if path == "/api/jobs":
            try:
                x = json.loads(raw)
                source = x["source"].encode() if "source" in x else base64.b64decode(x["source_base64"], validate=True)
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                raise Refused("send JSON with class and source") from None
            check_source(source)
            return self.json(201, {"id": self.store.submit(me["team"], me["name"], check_request(x), source)})
        m = re.fullmatch(r"/api/jobs/([0-9a-f]{16})/(cancel|delete)", path)
        if not m:
            raise Refused("no such page")
        getattr(self.store, m[2])(me["team"], m[1], me["name"])
        self.json(200, {"ok": True})

    # --- signing in

    def cookie(self, value, age):
        return f"session={value}; Max-Age={age}; Path=/; HttpOnly; SameSite=Strict" + ("; Secure" if self.https else "")

    def login(self, raw):
        if not self.sessions.allowed(self.address()):
            raise PermissionError("too many wrong tokens; wait five minutes")
        token = parse_qs(raw.decode("utf-8", "replace"), max_num_fields=5).get("token", [""])[0].strip()
        if not self.store.who(token):
            self.sessions.allowed(self.address(), failed=True)
            return self.login_page("That token is not valid. It may have expired or been revoked.", 403)
        self.go("/", (("Set-Cookie", self.cookie(self.sessions.open(token), SESSION)),))

    def login_page(self, note="", code=200):
        self.page("Sign in", """<form class="sheet" method="post" action="/login"><label for="token">Access token</label>
<input id="token" name="token" type="password" autocomplete="current-password" required autofocus>
<button class="go">Sign in</button><p class="small">Your team's admin creates tokens.</p></form>""", note=note, code=code)

    # --- pages

    def list_page(self, me):
        rows = "".join(f"<tr><td><a href='/jobs/{j['id']}'>{esc(j['label'])}</a></td><td>{esc(_state(j))}</td><td>{esc(_outcome(j))}</td>"
                       f"<td>{esc(j['author'])}</td><td>{esc(_when(j['created']))}</td></tr>" for j in self.store.jobs(me["team"]))
        if not rows:
            more = "<p><a href='/new'>Test an estimator</a></p>" if me["role"] != "viewer" else ""
            return self.page("Tests", f"<p>Nothing here yet. A test flies your navigation filter through GPS and IMU failures and shows where it goes wrong.</p>{more}", me)
        self.page("Tests", f"<div class='scroll'><table><thead><tr><th>Version</th><th>State</th><th>Result</th><th>By</th><th>Submitted</th></tr></thead><tbody>{rows}</tbody></table></div>"
                  f"<p class='small'>Results are deleted {me['retention_days']} days after a test finishes.</p>", me)

    def new_page(self, me):
        done = [j for j in self.store.jobs(me["team"]) if j["state"] == "done"]
        options = "".join(f"<option value='{j['id']}'>{esc(j['label'])}, {esc(_when(j['created']))}</option>" for j in done)
        self.page("New test", f"""<form class="sheet" method="post" action="/new" enctype="multipart/form-data"><input type="hidden" name="csrf" value="{self.csrf}">
<label>Python file<br><input type="file" name="file" accept=".py" required></label>
<label>Class name<input name="class" required pattern="[A-Za-z_][A-Za-z0-9_]*" placeholder="MyFilter"></label>
<label>Version label <span>(optional)</span><input name="label" maxlength="80" placeholder="v1.4"></label>
<label>Compare with <span>(use the same scenarios, seeds, runs and limit)</span><select name="baseline"><option value="">Nothing, just test it</option>{options}</select></label>
<div class="pair"><label>Seeds per scenario<input name="runs" type="number" min="1" max="{MAX_RUNS}" value="5"></label>
<label>First seed<input name="seed" type="number" min="0" value="200000"></label>
<label>Unsafe above (m)<input name="limit" type="number" min="1" value="50"></label></div>
<label for="cases">Scenarios, one per line</label><textarea id="cases" name="cases">{esc(chr(10).join(SUITE))}</textarea>
<button class="go">Queue the test</button></form>
<p class="small">Your file runs in a container with no network and no writable files. It may import NumPy, deadreckon.geo and deadreckon.nav.
Your team can download it from the test's page until the test is deleted.</p>""", me)

    def job_page(self, me, j):
        r, base = j["request"], f"/jobs/{j['id']}"
        body = f"<div class='cards'><div class='card'><div class='label'>State</div><b>{esc(_state(j))}</b></div>"
        if j["summary"]:
            s = j["summary"]
            body += f"<div class='card'><div class='label'>Unsafe flights</div><b>{s['unsafe']} of {s['flights']}</b></div>"
            if s["introduced"] is not None:
                body += (f"<div class='card'><div class='label'>New failures</div><b class='{'bad' if s['introduced'] else 'good'}'>{s['introduced']}</b></div>"
                         f"<div class='card'><div class='label'>Fixed</div><b>{s['fixed']}</b></div>")
        body += "</div>"
        if j["error"]:
            body += f"<p class='note'>{esc(j['error'])}</p>"
        if j["state"] == "done":
            have = [f for f in FILES if (self.store.folder(j["id"]) / f).is_file()]
            body += f"<p><a href='{base}/report.html'><strong>Open the report</strong></a></p><p>Download: " + ", ".join(
                f"<a href='{base}/{f}'>{f}</a>" for f in have if f != "report.html") + "</p>"
        elif j["state"] in ("queued", "running"):
            body += "<p>Reload this page to see progress.</p>"
        rows = [["Class", r["class"]], ["Seeds", f"{r['seed']} to {r['seed'] + r['runs'] - 1}"], ["Unsafe above", f"{r['limit']:g} m"],
                ["Submitted", f"{_when(j['created'])} by {j['author']}"], ["Finished", _when(j["finished"]) if j["finished"] else "not yet"]]
        if r["baseline"]:
            body += f"<p>Compared with <a href='/jobs/{esc(r['baseline'])}'>an earlier test</a>.</p>"
        body += "<h2>What was asked</h2>" + table(["Setting", "Value"], rows) + "<h2>Scenarios</h2><pre>" + esc("\n".join(r["cases"])) + "</pre>"
        if me["role"] != "viewer":
            body += self.button(base + "/cancel", "Cancel this test") if j["state"] in ("queued", "running") else self.button(base + "/delete", "Delete this test and its files")
        self.page(j["label"], body, me)

    def team_page(self, me, token=None):
        body = ""
        if token:
            body += f"<p class='note'>Copy this token now. It won't be shown again.</p><pre>{esc(token)}</pre>"
        rows = "".join(f"<tr><td>{esc(t['name'])}</td><td>{esc(t['role'])}</td><td>{esc(_when(t['used']))}</td><td>{esc(_when(t['expires']))}</td>"
                       f"<td>{'revoked' if t['revoked'] else self.button('/team/revoke', 'Revoke', id=t['id'])}</td></tr>" for t in self.store.tokens(me["team"]))
        body += f"""<h2>Tokens</h2><div class='scroll'><table><thead><tr><th>Name</th><th>Role</th><th>Last used</th><th>Expires</th><th></th></tr></thead><tbody>{rows}</tbody></table></div>
<h2>Add someone</h2><form class="sheet" method="post" action="/team/token"><input type="hidden" name="csrf" value="{self.csrf}">
<label>Name<input name="name" maxlength="80" required></label><div class="pair"><label>Role<br><select name="role"><option value="viewer">Viewer: read results</option>
<option value="member" selected>Member: run tests</option><option value="admin">Admin: manage the team</option></select></label>
<label>Expires in (days)<input name="days" type="number" min="1" max="3650" value="90"></label></div><button class="go">Create token</button></form>
<h2>Keep results for</h2><form class="sheet" method="post" action="/team/retention"><input type="hidden" name="csrf" value="{self.csrf}">
<label>Days after a test finishes<input name="days" type="number" min="1" max="3650" value="{me['retention_days']}"></label><button class="go">Save</button></form>
<h2>What happened</h2>""" + table(["When", "Who", "What", ""], [[_when(h["time"]), h["actor"], h["action"], h["detail"]] for h in self.store.history(me["team"], 50)])
        self.page("Team", body, me)


def _state(j):
    return f"Flying, {j['done']} of {j['total']}" if j["state"] == "running" else STATES[j["state"]]


def _outcome(j):
    s = j["summary"]
    if not s:
        return ""
    return f"{s['unsafe']} of {s['flights']} unsafe" + (f"; {s['introduced']} new, {s['fixed']} fixed" if s["introduced"] is not None else "")


def _text(form, key):
    v = form.get(key, "")
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else v


def _whole(form, key):
    try:
        return int(_text(form, key))
    except ValueError:
        raise Refused(f"{key} must be a whole number") from None


def _multipart(raw, kind):
    """{field: bytes}. Python's own parser for this was removed in 3.13; the email parser reads the same format."""
    from email.parser import BytesParser
    from email.policy import HTTP
    m = BytesParser(policy=HTTP).parsebytes(b"Content-Type: " + kind.encode("latin-1", "replace") + b"\r\n\r\n" + raw)
    if not m.is_multipart():
        raise Refused("the form could not be read")
    out = {}
    for p in list(m.iter_parts())[:50]:
        name = p.get_param("name", header="content-disposition")
        if name:
            out[str(name)] = p.get_payload(decode=True) or b""
    return out


def server(store, host="127.0.0.1", port=8421, https=False, proxied=False):
    handler = type("Bound", (Handler,), {"store": store, "sessions": Sessions(), "https": https, "proxied": proxied})
    s = ThreadingHTTPServer((host, port), handler)
    s.daemon_threads = True
    return s
