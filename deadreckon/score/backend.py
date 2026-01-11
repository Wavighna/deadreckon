"""Where scoring happens. The HTTP server runs the same `score` function as the local backend."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .score import ScoreError, score

MAX_BODY = 256 * 1024 * 1024
MAX_RUNS = 1000


def http_backend(url):
    def post(req):
        call = urllib.request.Request(url.rstrip("/") + "/v1/score", json.dumps(req).encode(),
                                      {"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(call, timeout=600) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise ScoreError(f"scorer refused: {e.read().decode(errors='replace')}") from None
        except urllib.error.URLError as e:
            raise ScoreError(f"cannot reach scorer at {url}: {e.reason}") from None
    return post


def get_backend(kind="local", url="http://127.0.0.1:8420"):
    return {"local": lambda: score, "http": lambda: http_backend(url)}[kind]()


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/v1/score":
            return self._reply(404, {"error": "POST /v1/score"})
        try:
            size = int(self.headers.get("Content-Length", 0))
            if size > MAX_BODY:
                return self._reply(413, {"error": "request too large"})
            req = json.loads(self.rfile.read(size))
            if len(req["seeds"]) > MAX_RUNS:
                return self._reply(413, {"error": f"at most {MAX_RUNS} runs"})
            self._reply(200, score(req))
        except (ValueError, KeyError, TypeError) as e:  # ScoreError is a ValueError
            self._reply(422, {"error": str(e)})

    def _reply(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def serve(port=8420, host="127.0.0.1"):
    return ThreadingHTTPServer((host, port), _Handler)
