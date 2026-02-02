"""Runs inside the container: loads the one mounted entry and answers one measurement at a time.

Also holds the wire format, which the host shares. A frame is a 4-byte length and a body whose first
byte is its kind. Numbers travel as raw little-endian doubles. Nothing is ever unpickled.
"""
from __future__ import annotations

import json
import os
import struct
import sys
import traceback
import types

import numpy as np

from ..types import Align, GeoPoint, Gnss, Imu

ENTRY = "/entry/estimator.py"
READY, STARTED, ANSWER, ERROR = b"R", b"S", b"A", b"!"
SOLUTION = struct.Struct("<17d")  # p, q, P (3x3), flags
MAX_ANSWER = 2048   # the most the host will read from an entry in one frame
MAX_MESSAGE = 65536
_LENGTH = struct.Struct("<I")


def send(stream, body: bytes):
    stream.write(_LENGTH.pack(len(body)) + body)
    stream.flush()


def receive(stream, limit: int):
    """One frame, or None if the stream ended. The length is checked before the body is read."""
    head = stream.read(_LENGTH.size)
    if len(head) < _LENGTH.size:
        return None
    n, = _LENGTH.unpack(head)
    if not 0 < n <= limit:
        raise ValueError(f"frame of {n} bytes; the limit is {limit}")
    body = stream.read(n)
    return body if len(body) == n else None


def encode(m) -> bytes:
    if isinstance(m, Imu):
        kind, x = b"I", (m.t, m.dt, *m.dtheta, *m.dv)
    elif isinstance(m, Gnss):
        rows = np.column_stack([m.prn, m.pr, m.prr, m.sat_pos, m.sat_vel])
        kind, x = b"G", np.concatenate([[m.t], rows.ravel()])
    elif isinstance(m, Align):
        kind, x = b"L", np.concatenate([[m.t], m.p, m.v, m.q, np.ravel(m.P)])
    else:
        raise TypeError(f"no wire format for {type(m).__name__}")
    return kind + np.asarray(x, "<f8").tobytes()


def decode(body: bytes):
    kind, x = body[:1], np.frombuffer(body, "<f8", offset=1).astype(float)
    t = float(x[0])
    if kind == b"I":
        return Imu(t, float(x[1]), x[2:5], x[5:8])
    if kind == b"G":
        r = x[1:].reshape(-1, 9)
        return Gnss(t, r[:, 0].astype(int), r[:, 1], r[:, 2], r[:, 3:6], r[:, 6:9])
    if kind == b"L":
        return Align(t, x[1:4], x[4:7], x[7:11], x[11:].reshape(9, 9))
    raise ValueError(f"unknown message {kind!r}")


def _answer(s) -> bytes:
    p, q, P = np.asarray(s.p, float), np.asarray(s.q, float), np.asarray(s.P, float)
    if p.shape != (3,) or q.shape != (4,) or P.shape not in ((3, 3), (6, 6), (9, 9)):
        raise ValueError(f"expected p (3,), q (4,), P 3x3, 6x6 or 9x9; got {p.shape}, {q.shape}, {P.shape}")
    return ANSWER + SOLUTION.pack(*p, *q, *P[:3, :3].ravel(), int(s.flags))


def main(entry=ENTRY):
    with open(entry, "rb") as f:  # before READY, so an unreadable mount is never blamed on the entry
        source = f.read()
    inp, out = os.fdopen(os.dup(0), "rb"), os.fdopen(os.dup(1), "wb")
    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):  # an entry that prints must not corrupt the frames
        os.dup2(null, fd)
    send(out, READY)
    first = receive(inp, MAX_MESSAGE)
    if first is None:
        return
    try:
        start = json.loads(first)
        module = types.ModuleType("submitted_estimator")
        module.__file__ = entry
        sys.modules[module.__name__] = module
        exec(compile(source, entry, "exec"), module.__dict__)
        est = getattr(module, start["class"])()
        est.reset(GeoPoint(*start["home"]), start["t0"])
        send(out, STARTED)
        while True:
            body = receive(inp, MAX_MESSAGE)
            if body is None:
                return
            send(out, _answer(est.update(decode(body))))
    except BaseException:
        send(out, ERROR + traceback.format_exc().encode("ascii", "replace")[1 - MAX_ANSWER:])


if __name__ == "__main__":
    main()
