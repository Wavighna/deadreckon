"""Reads PX4 ULog files. Only the topics asked for are decoded."""
from __future__ import annotations

import re
import struct

import numpy as np

MAGIC = b"ULog\x01\x12\x35"
TYPES = {"int8_t": "i1", "uint8_t": "u1", "int16_t": "<i2", "uint16_t": "<u2", "int32_t": "<i4", "uint32_t": "<u4",
         "int64_t": "<i8", "uint64_t": "<u8", "float": "<f4", "double": "<f8", "bool": "?", "char": "S1"}


def _dtype(name, formats):
    """numpy type of a message. The padding PX4 leaves off the end of each record is left off here too."""
    fields = [x.split(" ", 1) for x in formats[name].split(";") if x.strip()]
    while fields and fields[-1][1].startswith("_padding"):
        fields.pop()
    out = []
    for kind, field in fields:
        base, count = re.fullmatch(r"([^\[]+)(?:\[(\d+)\])?", kind).groups()
        t = TYPES[base] if base in TYPES else _dtype(base, formats)
        out.append((field, t, (int(count),)) if count else (field, t))
    return np.dtype(out)


def read(path, wanted):
    """Returns (topics, messages, dropouts). `topics` maps (name, instance) to a structured array, `messages`
    is a list of (time in microseconds, text), and `dropouts` counts the gaps the logger admits to."""
    with open(path, "rb") as f:
        data = f.read()
    if data[:7] != MAGIC:
        raise ValueError(f"{path} is not a ULog file")
    formats, names, rows, messages, dropouts = {}, {}, {}, [], 0
    pos, end = 16, len(data)
    while pos + 3 <= end:
        size, kind = struct.unpack_from("<HB", data, pos)
        body, pos = pos + 3, pos + 3 + size
        if pos > end:  # the simulator was stopped in the middle of a record
            break
        if kind == 68:  # D
            i = struct.unpack_from("<H", data, body)[0]
            if i in rows:
                rows[i].append(data[body + 2:pos])
        elif kind == 70:  # F
            name, _, fmt = data[body:pos].decode("ascii", "replace").partition(":")
            formats[name] = fmt
        elif kind == 65:  # A
            multi, i = struct.unpack_from("<BH", data, body)
            name = data[body + 3:pos].decode("ascii", "replace")
            if name in wanted:
                names[i] = (name, multi)
                rows.setdefault(i, [])
        elif kind == 76:  # L
            messages.append((struct.unpack_from("<Q", data, body + 1)[0], data[body + 9:pos].decode("utf-8", "replace").strip()))
        elif kind == 79:  # O
            dropouts += 1
    topics = {}
    for i, (name, multi) in names.items():
        if rows[i]:
            t = _dtype(name, formats)
            topics[name, multi] = np.frombuffer(b"".join(r[:t.itemsize] for r in rows[i]), t)
    return topics, messages, dropouts
