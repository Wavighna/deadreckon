"""Serves the three.js viewer from localhost, and records it to a GIF with headless Chrome."""
from __future__ import annotations

import io
import json
import shutil
import subprocess
import tempfile
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np

from .. import threats
from ..rng import SIM_VERSION

STATIC = Path(__file__).parent / "static"
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".LICENSE": "text/plain"}
CHROME = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
          "/Applications/Chromium.app/Contents/MacOS/Chromium",
          "google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "msedge")
SAMPLE = 10  # truth samples per viewer sample: 5 Hz, matching Trail


def scene(threat, seed, truth, trails, index=0):
    """Everything the page needs. Built after the run, so it may include truth."""
    th = threats.get(threat)
    edges = th.phases((str(seed),))[0]
    pt = truth.p[SAMPLE::SAMPLE, index]
    ests = []
    for name, tr in trails.items():
        d = tr.p - pt
        ests.append({"name": name, "p": tr.p.round(2).tolist(), "q": tr.q.round(5).tolist(),
                     "cov": tr.P[:, [0, 0, 1], [0, 1, 1]].round(3).tolist(),
                     "miss": np.hypot(d[:, 0], d[:, 1]).round(2).tolist(), "flags": tr.flags.tolist()})
    return {"threat": threat, "seed": str(seed), "sim": SIM_VERSION, "dt": SAMPLE * float(truth.t[1]),
            "phases": [{"name": n, "start": float(a), "end": float(b)}
                       for n, a, b in zip(th.phase_names, edges[:-1], edges[1:])],
            "truth": {"p": pt.round(2).tolist(), "q": truth.q[SAMPLE::SAMPLE, index].round(5).tolist()},
            "estimators": ests}


def _server(data):
    body = json.dumps(data).encode()
    frames, done = {}, threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/run.json":
                return self._send(200, "application/json", body)
            f = STATIC / ("index.html" if path == "/" else path.lstrip("/"))
            if f.parent != STATIC or not f.is_file():
                return self._send(404, "text/plain", b"not found")
            self._send(200, TYPES.get(f.suffix, "application/octet-stream"), f.read_bytes())

        def do_POST(self):
            url = urlparse(self.path)
            blob = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if url.path == "/frame":
                frames[int(parse_qs(url.query)["i"][0])] = blob
            elif url.path == "/done":
                done.set()
            self._send(200, "text/plain", b"ok")

        def _send(self, code, kind, payload):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, frames, done


def show(data, open_browser=True):
    server, _, _ = _server(data)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"viewer at {url}  (Ctrl-C to stop)", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        server.shutdown()


def record(data, path, size=(800, 480), fps=15, seconds=13, hold=2.0, colors=64):
    try:
        from PIL import Image
    except ImportError:
        raise SystemExit("recording needs Pillow: pip install 'deadreckon[gif]'") from None
    chrome = next((c for c in map(shutil.which, CHROME) if c), None)
    if not chrome:
        raise SystemExit("recording needs Chrome or Chromium")
    server, frames, done = _server(data)
    count = int(fps * seconds)
    url = f"http://127.0.0.1:{server.server_port}/?record={size[0]}x{size[1]}x{count}"
    tmp = tempfile.mkdtemp(prefix="deadreckon-")
    try:
        proc = subprocess.Popen([chrome, "--headless=new", f"--user-data-dir={tmp}", "--no-first-run",
                                 "--no-default-browser-check", "--hide-scrollbars",
                                 f"--window-size={size[0]},{size[1]}", url],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        finished = done.wait(180)
        proc.terminate()
        proc.wait(20)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        server.shutdown()
    if not finished or len(frames) != count:
        raise SystemExit(f"recording stopped after {len(frames)} of {count} frames")

    images = [Image.open(io.BytesIO(frames[i])).convert("RGB") for i in range(count)]
    # One palette for the whole clip, or colours flicker between frames.
    picks = images[:: max(1, count // 12)]
    sheet = Image.new("RGB", (size[0], size[1] * len(picks)))
    for i, im in enumerate(picks):
        sheet.paste(im, (0, size[1] * i))
    palette = sheet.quantize(colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
    images = [im.quantize(palette=palette, dither=Image.Dither.NONE) for im in images]
    ms = [round(1000 / fps / 10) * 10] * count
    ms[-1] = int(hold * 1000)
    images[0].save(path, save_all=True, append_images=images[1:], duration=ms, loop=0, optimize=False)
