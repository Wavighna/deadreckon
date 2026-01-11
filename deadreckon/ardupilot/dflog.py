"""Reads ArduPilot DataFlash .BIN logs. Only the message types asked for are decoded."""
from __future__ import annotations

import mmap
import struct

import numpy as np

HEADER = b"\xa3\x95"
FMT = 128
FMT_BODY = struct.Struct("<BB4s16s64s")

# Format letter -> numpy type and the scale that turns it into plain units.
TYPES = {"a": ("(32,)<i2", 1), "b": ("i1", 1), "B": ("u1", 1), "h": ("<i2", 1), "H": ("<u2", 1),
         "i": ("<i4", 1), "I": ("<u4", 1), "f": ("<f4", 1), "d": ("<f8", 1), "g": ("<f2", 1),
         "n": ("S4", None), "N": ("S16", None), "Z": ("S64", None), "M": ("u1", 1),
         "c": ("<i2", 0.01), "C": ("<u2", 0.01), "e": ("<i4", 0.01), "E": ("<u4", 0.01),
         "L": ("<i4", 1e-7), "q": ("<i8", 1), "Q": ("<u8", 1)}


def read(path, wanted):
    """Returns {name: {column: array}} for the message names in `wanted`. A log that stops mid-record,
    as it does when the simulator is shut down, is read up to that point."""
    rows, formats, lengths = {}, {}, {FMT: 89}
    with open(path, "rb") as f:
        data = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        pos, end = 0, len(data)
        while pos + 3 <= end:
            if data[pos:pos + 2] != HEADER:
                pos = data.find(HEADER, pos + 1)
                if pos < 0:
                    break
                continue
            kind = data[pos + 2]
            size = lengths.get(kind)
            if size is None:
                pos += 1
                continue
            if pos + size > end:
                break
            if kind == FMT:
                t, n, name, fmt, cols = FMT_BODY.unpack(data[pos + 3:pos + 89])
                name = name.rstrip(b"\0").decode()
                lengths[t] = n
                if name in wanted:
                    formats[t] = (name, fmt.rstrip(b"\0").decode(), cols.rstrip(b"\0").decode().split(","))
                    rows.setdefault(t, [])
            elif kind in formats:
                rows[kind].append(data[pos + 3:pos + size])
            pos += size
        data.close()
    out = {}
    for t, (name, fmt, cols) in formats.items():
        if not rows[t]:
            continue
        raw = np.frombuffer(b"".join(rows[t]), np.dtype([(c, TYPES[x][0]) for c, x in zip(cols, fmt)]))
        table = {}
        for c, x in zip(cols, fmt):
            scale = TYPES[x][1]
            if scale is None:
                table[c] = np.array([s.split(b"\0")[0].decode(errors="replace") for s in raw[c]])
            else:
                table[c] = raw[c] if scale == 1 else raw[c] * scale
        out[name] = table
    return out
