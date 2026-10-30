"""Black-box edge cases for paired_viewer.py, using altered in-memory copies of the one real archive.

    DEADRECKON_SITL_ARCHIVE=path/to/sitl-releases.zip python3 -I -S -B tests/test_edge_cases.py

The variable can be left out where the tool finds docs/data/sitl-releases.zip by itself.
Every altered archive is loaded with any_archive=True, so a rejection comes from the checks, not from the hash pin.
Temporary files are made inside this folder and removed. The source archive is only read.
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
import warnings
import zipfile
from pathlib import Path

sys.dont_write_bytecode = True  # no __pycache__ beside the tool

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent / "paired_viewer.py"
PIN = "81b2bc6a034eaf46268cac769430bc3af374a4bdcabfe0f3e9821e8e19f444f1"
OUTPUTS = ("paired-releases.html", "paired-releases.json")

_spec = importlib.util.spec_from_file_location("paired_viewer", str(TOOL))
pv = importlib.util.module_from_spec(_spec)
sys.modules["paired_viewer"] = pv
_spec.loader.exec_module(pv)
PLACEHOLDER = "@@PLACEHOLDER@@" in getattr(pv, "PAGE", "")
try:
    ARCHIVE = pv.find_archive()
except FileNotFoundError as e:
    sys.exit(f"These tests need the archived recordings. {e}")
html_text = unittest.skipIf(PLACEHOLDER, "the HTML page is still a placeholder")

RAW = ARCHIVE.read_bytes()
if hashlib.sha256(RAW).hexdigest() != PIN:
    sys.exit(f"These tests need the pinned archive. {ARCHIVE} has SHA-256 {hashlib.sha256(RAW).hexdigest()}, "
             f"expected {PIN}. Use docs/data/sitl-releases.zip as committed at 6586c0a.")
with zipfile.ZipFile(io.BytesIO(RAW)) as _z:
    MEMBERS = {n: _z.read(n) for n in _z.namelist()}

AC0, AC1 = "arducopter-4.6.3", "arducopter-4.7.3"
AP0, AP1 = "arduplane-4.6.3", "arduplane-4.7.3"
XC0, XC1 = "px4-copter-1.16.2", "px4-copter-1.17.0"
XP0, XP1 = "px4-plane-1.16.2", "px4-plane-1.17.0"
FOLDERS = (AC0, AC1, AP0, AP1, XC0, XC1, XP0, XP1)
PAIRS = ((AC0, AC1), (AP0, AP1), (XC0, XC1), (XP0, XP1))
DRIFT, SKY = "drift:accel=0.1,speed=3#1", "open_sky#1"


def rec(folder):
    return folder + "/recording.json"


def rep(folder):
    return folder + "/replays.json"


def cmp_(old, new):
    return "%s-to-%s/comparison.json" % (old, new)


# --- building altered archives

def build(members=None, extra=(), compression=zipfile.ZIP_DEFLATED):
    members = MEMBERS if members is None else members
    out = io.BytesIO()
    with warnings.catch_warnings(), zipfile.ZipFile(out, "w", compression) as z:
        warnings.simplefilter("ignore")  # duplicate names are deliberate
        for name, data in [*members.items(), *extra]:
            z.writestr(zipfile.ZipInfo(name, (2020, 1, 1, 0, 0, 0)), data, compress_type=compression)
    return out.getvalue()


def altered(*edits):
    """Each edit is (member, function). The function changes the parsed JSON in place; what it returns is ignored."""
    members = dict(MEMBERS)
    for name, change in edits:
        value = json.loads(members[name])
        change(value)
        members[name] = json.dumps(value).encode()
    return build(members)


def raw_member(name, data):
    return build(dict(MEMBERS, **{name: data}))


def find(recording, key):
    return next(r for r in recording["flights"] if "%s#%s" % (r["case"], r["seed"]) == key)


def on_row(folder, key, **values):
    return (rec(folder), lambda d: find(d, key).update(values))


def on_top(member, **values):
    return (member, lambda d: d.update(values))


def on_track(folder, key, change):
    return (rep(folder), lambda d: change(d[key]))


def header_index(data, name, signature, name_offset):
    """Offset of the zip header with this signature that belongs to `name`."""
    at = data.find(signature)
    while at >= 0:
        if data[at + name_offset:at + name_offset + len(name)] == name.encode():
            return at
        at = data.find(signature, at + 4)
    raise AssertionError("no header for " + name)


def patched(name, local_offset, central_offset, change):
    data = bytearray(build())
    for signature, name_at, field in ((b"PK\x03\x04", 30, local_offset), (b"PK\x01\x02", 46, central_offset)):
        at = header_index(data, name, signature, name_at) + field
        data[at:at + 2] = struct.pack("<H", change(struct.unpack("<H", data[at:at + 2])[0]))
    return bytes(data)


# --- running

def temp():
    return tempfile.TemporaryDirectory(dir=str(HERE), prefix=".tmp-")


def load_bytes(data, any_archive=True):
    with temp() as d:
        path = Path(d, "a.zip")
        path.write_bytes(data)
        return pv.load(path, any_archive=any_archive)


def cli(*args, seed=None, cwd=None, archive_variable=False):
    """-I ignores PYTHON* variables, so a run with a chosen hash seed has to drop it."""
    flags = ["-S", "-B"] if seed is not None else ["-I", "-S", "-B"]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    if seed is not None:
        env["PYTHONHASHSEED"] = str(seed)
    if archive_variable is not False:  # None removes it, a value replaces it
        env.pop("DEADRECKON_SITL_ARCHIVE", None)
        if archive_variable is not None:
            env["DEADRECKON_SITL_ARCHIVE"] = str(archive_variable)
    return subprocess.run([sys.executable, *flags, str(TOOL), *map(str, args)], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, env=env, cwd=cwd, timeout=120)


def snapshot(folder):
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in Path(folder).iterdir()}


class Base(unittest.TestCase):
    def rejected(self, data, *names):
        with self.assertRaises(pv.EvidenceError) as caught:
            load_bytes(data)
        if "not readable as strict JSON" in str(caught.exception):
            names = names[:1]  # refused while parsing, before there is a row to name
        for name in names:
            self.assertIn(name, str(caught.exception), "the message does not name what is wrong")

    def table(self, cases):
        """cases: (label, bytes or thunk, *strings the message must contain)"""
        for label, data, *names in cases:
            with self.subTest(label):
                self.rejected(data() if callable(data) else data, *names)


class Control(Base):
    """Without these, every rejection below could be the tool rejecting everything."""

    def test_real_and_rezipped_load(self):
        self.assertIsInstance(pv.load(ARCHIVE), dict)
        self.assertIsInstance(load_bytes(build()), dict)
        self.assertIsInstance(load_bytes(altered(*[(n, lambda d: None) for n in MEMBERS])), dict)

    def test_error_type(self):
        self.assertTrue(issubclass(pv.EvidenceError, ValueError))


class Pin(Base):
    def test_files(self):
        flipped = bytearray(RAW)
        flipped[len(flipped) // 2] ^= 1
        cases = [("flipped byte", bytes(flipped)), ("truncated", RAW[:len(RAW) // 2]),
                 ("tail cut", RAW[:-10]), ("not a zip", b"hello\n" * 100), ("empty", b"")]
        for label, data in cases:
            for any_archive in (False, True):
                with self.subTest(label, any_archive=any_archive):
                    with self.assertRaises(pv.EvidenceError):
                        load_bytes(data, any_archive)

    def test_rezipped_needs_any_archive(self):
        with self.assertRaises(pv.EvidenceError):
            load_bytes(build(), any_archive=False)

    def test_missing_and_directory(self):
        with temp() as d:
            for label, path in (("missing", Path(d, "nope.zip")), ("directory", Path(d))):
                for any_archive in (False, True):
                    with self.subTest(label, any_archive=any_archive):
                        with self.assertRaises(pv.EvidenceError):
                            pv.load(path, any_archive=any_archive)


class Members(Base):
    def test_missing(self):
        self.table([(n, build({k: v for k, v in MEMBERS.items() if k != n}))
                    for n in (rec(AC0), rep(XP1), cmp_(XP0, XP1))])

    def test_extra_and_duplicate(self):
        cases = [("extra " + n, build(extra=[(n, b"{}")])) for n in
                 ("notes.txt", AC0 + "/extra.json", "../escape.json", "/abs.json", AC0 + "/", "__MACOSX/x")]
        cases += [("duplicate same", build(extra=[(rec(AC0), MEMBERS[rec(AC0)])])),
                  ("duplicate other", build(extra=[(rec(AC0), MEMBERS[rec(AC1)])]))]
        self.table(cases)

    def test_damaged(self):
        def bad_crc():
            return patched(rec(AC0), 14, 16, lambda v: v ^ 1)
        self.table([("wrong CRC", bad_crc),
                    ("encrypted flag", lambda: patched(rec(AC0), 6, 8, lambda v: v | 1)),
                    ("unknown compression", lambda: patched(rec(AC0), 8, 10, lambda v: 99))])


class Json(Base):
    def test_bytes(self):
        cases = []
        for name in (rec(AC0), rep(AC0), cmp_(AC0, AC1)):
            good = MEMBERS[name]
            cases += [(name + " cut", raw_member(name, good[:-5])),
                      (name + " list", raw_member(name, b"[]")),
                      (name + " number", raw_member(name, b"1")),
                      (name + " null", raw_member(name, b"null")),
                      (name + " empty", raw_member(name, b"")),
                      (name + " not utf-8", raw_member(name, good.replace(b"{", b'{"x":"\xff",', 1))),
                      (name + " utf-16", raw_member(name, good.decode().encode("utf-16"))),
                      (name + " trailing", raw_member(name, good + b"{}")),
                      (name + " deep", raw_member(name, b"[" * 100000 + b"]" * 100000))]
        self.table(cases)

    def test_non_finite_duplicates_huge(self):
        good = MEMBERS[rec(AC0)].decode()
        cases = []
        for token in ("NaN", "Infinity", "-Infinity", "1e999", "1" + "0" * 400, "1" + "0" * 5000):
            for field in ("worst_m", "end_m"):
                text, n = re.subn(r'("%s":\s*)[-0-9.eE]+' % field, lambda m: m.group(1) + token, good, count=1)
                assert n == 1
                cases.append(("%s=%s" % (field, token[:12]), raw_member(rec(AC0), text.encode())))
        for label, old, new in (("top duplicate", "{", '{"format": 1,'),
                                ("row duplicate", '"case":', '"case": "open_sky", "case":'),
                                ("same-value duplicate vote", '"repeats_unsafe":', '"repeats_unsafe": 0, "repeats_unsafe":')):
            assert old in good
            cases.append((label, raw_member(rec(AC0), good.replace(old, new, 1).encode())))
        self.table(cases)


class Votes(Base):
    def test_types_and_ranges(self):
        cases = []
        for folder, key, value in ((AC0, SKY, -1), (AC0, DRIFT, 4), (AC0, SKY, False), (XP0, "loss#2", True),
                                   (XP0, "loss#3", 2.0), (XP0, "loss#3", "2"), (XP0, "loss#3", None)):
            cases.append(("%s %s=%r" % (folder, key, value), altered(on_row(folder, key, repeats_unsafe=value)),
                          folder, key))
        for folder, key, value in ((AC0, DRIFT, False), (AC0, SKY, True), (AC0, SKY, 0), (AC0, DRIFT, "true")):
            cases.append(("unsafe=%r on %s" % (value, key), altered(on_row(folder, key, unsafe=value)), folder, key))
        cases.append(("repeats=2", altered(on_row(AC0, DRIFT, repeats=2)), AC0, DRIFT))
        self.table(cases)

    def test_worst_of_each(self):
        nan = float("nan")
        cases = [(repr(v), altered(on_row(XP0, "loss#3", worst_m_of_each=v)), XP0, "loss#3") for v in
                 ([31.49, 98.78], [31.49, 98.78, 66.14, 1.0], [None, 98.78, 66.14], [-1.0, 98.78, 66.14],
                  [nan, 98.78, 66.14], ["31.49", 98.78, 66.14], None)]
        cases += [("representative is none of the three", altered(on_row(XP0, "loss#3", worst_m=70.0)), XP0, "loss#3")]
        self.table(cases)

    def test_archived_comparison_disagrees(self):
        def make_safe(d):
            del d[DRIFT]
        self.table([
            ("candidate consistently safe", altered(
                on_row(AC1, DRIFT, unsafe=False, misled=False, repeats_unsafe=0, unsafe_at_s=None), (rep(AC1), make_safe))),
            ("split vote made unanimous", altered(on_row(XP1, "loss#1", repeats_unsafe=0))),
            ("still_unsafe", altered((cmp_(AC0, AC1), lambda d: d["overall"].update(still_unsafe=19)))),
            ("baseline unsafe count", altered((cmp_(AC0, AC1), lambda d: d["overall"]["baseline"]["unsafe"].update(count=19)))),
        ])


class Coverage(Base):
    def test_rows(self):
        def flights(change):
            return altered((rec(AC0), lambda d: change(d["flights"])))
        self.table([
            ("row removed", flights(lambda f: f.pop(0))),
            ("row duplicated", flights(lambda f: f.append(dict(f[0])))),
            ("row replaced by duplicate", flights(lambda f: f.__setitem__(1, dict(f[0])))),
            ("unknown scenario", altered(on_row(AC0, SKY, case="teleport"))),
            ("unknown route", altered(on_row(AC0, SKY, seed="6"))),
            ("route as number", altered(on_row(AC0, SKY, seed=1))),
            ("not flown", altered(on_row(AC0, SKY, status="not flown")), AC0, SKY),
            ("row not an object", flights(lambda f: f.__setitem__(0, 5))),
            ("flights not a list", altered(on_top(rec(AC0), flights={}))),
        ])

    def test_header(self):
        cases = [(label, altered(on_top(rec(AC0), **v))) for label, v in (
            ("autopilot_flights", {"autopilot_flights": 119}), ("could_not_fly", {"could_not_fly": 1}),
            ("params", {"params": {"EK3_SRC1_POSZ": 3}}), ("limit_m", {"limit_m": 60.0}),
            ("limit_vertical_m", {"limit_vertical_m": 30.0}), ("limit missing", {"limit_vertical_m": None}),
            ("repeats", {"repeats": 2}), ("seeds", {"seeds": ["1", "2", "3", "4"]}),
            ("cases", {"cases": ["open_sky"]}), ("format", {"format": 2}), ("kind", {"kind": "navigation-only"}))]
        both = (on_top(rec(AC0), params={"A": 1}), on_top(rec(AC1), params={"A": 1}),
                on_top(cmp_(AC0, AC1), params=[{"A": 1}, {"A": 1}]))
        cases.append(("params consistently non-empty", altered(*both)))
        cases.append(("limits consistently different", altered(
            on_top(rec(AC0), limit_m=60.0), on_top(rec(AC1), limit_m=60.0), on_top(cmp_(AC0, AC1), limit_m=60.0))))
        self.table(cases)


class Pairing(Base):
    def test_mission_hash(self):
        def set_hash(value):
            return lambda d: find(d, SKY).update(replay_sha256=value)

        def swap(d):
            a, b = find(d, SKY), find(d, "open_sky#2")
            a["replay_sha256"], b["replay_sha256"] = b["replay_sha256"], a["replay_sha256"]
        self.table([
            ("all eight recordings alike", altered(*[(rec(f), set_hash("0" * 64)) for f in FOLDERS])),
            ("one side", altered((rec(AC1), set_hash("0" * 64)))),
            ("swapped, one side", altered((rec(AC1), swap))),
            # The same mission is flown by both autopilots, so these two are detectable across pairs.
            ("both sides of one pair", altered((rec(AC0), set_hash("0" * 64)), (rec(AC1), set_hash("0" * 64)))),
            ("swapped, both sides of one pair", altered((rec(AC0), swap), (rec(AC1), swap))),
        ])

    def test_identity(self):
        c = cmp_(AC0, AC1)
        binary = json.loads(MEMBERS[rec(AC0)])["source_sha256"]

        def side(name, **v):
            return (c, lambda d: d[name].update(v))

        def swap_sides(d):
            d["baseline"], d["candidate"] = d["candidate"], d["baseline"]
        swapped = dict(MEMBERS)
        for name in ("recording.json", "replays.json"):
            swapped[AC0 + "/" + name], swapped[AC1 + "/" + name] = MEMBERS[AC1 + "/" + name], MEMBERS[AC0 + "/" + name]
        self.table([
            ("same binary", altered(on_top(rec(AC1), source_sha256=binary), side("candidate", source_sha256=binary))),
            ("label in recording only", altered(on_top(rec(AC0), label="ArduCopter 4.6.4"))),
            ("label wrong in both", altered(on_top(rec(AC0), label="ArduPlane 4.6.3"), side("baseline", label="ArduPlane 4.6.3"))),
            ("estimator wrong in both", altered(on_top(rec(AC0), estimator="px4-copter"), side("baseline", estimator="px4-copter"))),
            ("folder contents exchanged", build(swapped)),
            ("baseline and candidate swapped", altered((c, swap_sides))),
            ("comparisons exchanged", build(dict(MEMBERS, **{c: MEMBERS[cmp_(AP0, AP1)], cmp_(AP0, AP1): MEMBERS[c]}))),
        ])

    def test_change_lists(self):
        x, c = cmp_(XP0, XP1), cmp_(AC0, AC1)

        def add(where, key):
            return lambda d: d["overall"][where].append(key)
        self.table([
            ("uncertain emptied", altered(on_top(x, uncertain=[]))),
            ("uncertain shortened", altered(on_top(x, uncertain=["loss#1", "loss#2"]))),
            ("uncertain extended", altered(on_top(c, uncertain=[SKY]))),
            ("made-up introduced", altered((c, add("introduced", SKY)))),
            ("made-up fixed", altered((c, add("fixed", DRIFT)))),
            ("introduced unknown row", altered((c, add("introduced", "nothing#9")))),
            ("uncertain promoted", altered((x, add("introduced", "loss#2")))),
            ("per-case introduced", altered((c, lambda d: d["cases"]["open_sky"]["introduced"].append(SKY)))),
            ("not_flown", altered(on_top(c, not_flown=[SKY]))),
        ])


class GpsLoss(Base):
    def test_field(self):
        def drop(row_filter):
            def change(d):
                for r in d["flights"]:
                    if row_filter(r):
                        del r["position_lost_after_s"]
            return change
        cases = [("missing on one row", altered((rec(AC0), drop(lambda r: r["case"] == "open_sky" and r["seed"] == "1"))), AC0),
                 ("predates correction", altered((rec(XC0), drop(lambda r: True))), XC0),
                 ("predates, all builds", altered(*[(rec(f), drop(lambda r: True)) for f in FOLDERS]))]
        for value in (-1.0, "5.2", True, float("nan"), [5.2], 10000.0):
            cases.append(("loss=%r" % (value,), altered(on_row(XC0, "replay:delay=20#1", position_lost_after_s=value)),
                          XC0, "replay:delay=20#1"))
        self.table(cases)

    def test_breach_time(self):
        def delete(d):
            del find(d, DRIFT)["unsafe_at_s"]
        cases = [("on non-breach row", altered(on_row(AC0, SKY, unsafe_at_s=100.0)), AC0, SKY),
                 ("null on breach row", altered(on_row(AC0, DRIFT, unsafe_at_s=None)), AC0, DRIFT),
                 ("absent on breach row", altered((rec(AC0), delete)), AC0, DRIFT)]
        for value in (10.0, -5.0, 10000.0, "100"):
            cases.append(("unsafe_at_s=%r" % (value,), altered(on_row(AC0, DRIFT, unsafe_at_s=value)), AC0, DRIFT))
        self.table(cases)


class Replays(Base):
    def test_set(self):
        def remove(d):
            del d[DRIFT]
        self.table([
            ("missing", altered((rep(AC0), remove)), AC0, DRIFT),
            ("extra for a safe row", altered((rep(AC0), lambda d: d.update({SKY: d[DRIFT]}))), AC0, SKY),
            ("extra for no row", altered((rep(AC0), lambda d: d.update({"nothing#9": d[DRIFT]}))), AC0),
            ("empty", raw_member(rep(AC0), b"{}"), AC0),
        ])

    def test_track(self):
        def t(change):
            return altered(on_track(AC0, DRIFT, change))

        def move(field, i):
            def change(x):
                x[field][i][0] += 500
            return change

        def swap_time(x):
            x["t"][10], x["t"][11] = x["t"][11], x["t"][10]
        cases = [("short " + f, t(lambda x, f=f: x[f].pop()), AC0, DRIFT) for f in ("t", "p", "q", "scale")]
        cases += [("no " + f, t(lambda x, f=f: x.pop(f)), AC0, DRIFT) for f in ("t", "p", "q", "scale", "on", "off")]
        cases += [(label, t(change), AC0, DRIFT) for label, change in (
            ("all empty", lambda x: x.update(t=[], p=[], q=[], scale=[])),
            ("time swapped", swap_time),
            ("time repeated", lambda x: x["t"].__setitem__(11, x["t"][10])),
            ("belief moved 500 m", move("q", 150)),
            ("truth moved 500 m", move("p", 150)),
            ("truth jumps before the attack", move("p", 50)),
            ("two coordinates", lambda x: x["p"][5].pop()),
            ("string coordinate", lambda x: x["p"][5].__setitem__(0, "1")),
            ("NaN coordinate", lambda x: x["p"][5].__setitem__(0, float("nan"))),
            ("huge coordinate", lambda x: x["p"][5].__setitem__(0, 10 ** 400)),
            ("negative scale", lambda x: x["scale"].__setitem__(5, -1.0)),
            ("on after breach", lambda x: x.update(on=200.0)),
            ("on moved early", lambda x: x.update(on=10.0)),
            ("off before on", lambda x: x.update(off=10.0)),
            ("off far past the end", lambda x: x.update(off=1000.0)),
            ("on is a string", lambda x: x.update(on="90")))]
        self.table(cases)


PAYLOADS = ("</script><script>alert(1)</script>", "<img src=x onerror=alert(1)>", "\"'><svg onload=alert(1)>",
            "a\u2028b\u2029c", "\u202eevil\u200f", "<!--<script>")


@html_text
class Text(Base):
    def test_inert_or_rejected(self):
        c = cmp_(AC0, AC1)
        for field in ("label", "platform", "python", "deadreckon"):
            for payload in PAYLOADS:
                with self.subTest(field=field, payload=payload), temp() as d:
                    value = "ArduCopter 4.6.3" + payload
                    path, out = Path(d, "a.zip"), Path(d, "out")
                    path.write_bytes(altered(on_top(rec(AC0), **{field: value}),
                                             (c, lambda x: x["baseline"].update({field: value}))))
                    try:
                        pv.load(path, any_archive=True)
                    except pv.EvidenceError:
                        continue
                    self.assertEqual(run_main(path, "--out", out, "--any-archive"), 0)
                    html = (out / "paired-releases.html").read_text(encoding="utf-8")
                    self.assertNotIn(payload, html)


def run_main(*args):
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return pv.main([str(a) for a in args])


class Cli(Base):
    @classmethod
    def setUpClass(cls):
        cls.dir = temp()
        cls.addClassCleanup(cls.dir.cleanup)
        cls.root = Path(cls.dir.name)
        cls.good = cls.root / "good"
        cls.first = cli(ARCHIVE, "--out", cls.good)
        cls.bad = cls.root / "bad.zip"
        cls.bad.write_bytes(altered(on_row(AC0, DRIFT, repeats_unsafe=4)))
        cls.rezip = cls.root / "rezip.zip"
        cls.rezip.write_bytes(build())

    def setUp(self):
        self.assertEqual(self.first.returncode, 0, self.first.stderr.decode(errors="replace"))

    def outputs(self, folder):
        return {n: (Path(folder) / n).read_bytes() for n in OUTPUTS}

    def test_writes_exactly_two_files(self):
        self.assertEqual(sorted(p.name for p in self.good.iterdir()), sorted(OUTPUTS))

    def test_model_is_the_json(self):
        self.assertEqual(json.loads((self.good / OUTPUTS[1]).read_text(encoding="utf-8")),
                         json.loads(json.dumps(pv.load(ARCHIVE))))

    def test_deterministic(self):
        copy = self.root / "another-name.zip"
        copy.write_bytes(RAW)
        for label, archive, seed in (("again", ARCHIVE, None), ("seed 1", ARCHIVE, 1), ("seed 2", ARCHIVE, 2),
                                     ("copied archive, other name", copy, None)):
            with self.subTest(label):
                out = self.root / ("det-" + label)
                self.assertEqual(cli(archive, "--out", out, seed=seed, cwd=str(self.root)).returncode, 0)
                self.assertEqual(self.outputs(out), self.outputs(self.good))

    def test_rejected_leaves_dir_alone(self):
        missing = self.root / "nope.zip"
        cases = (("tampered", [self.bad, "--any-archive"], [AC0, DRIFT]), ("pin", [self.rezip], []),
                 ("tampered without flag", [self.bad], []), ("missing", [missing], []), ("directory", [self.root], []))
        for label, args, names in cases:
            with self.subTest(label), temp() as d:
                for name in (*OUTPUTS, "other.txt"):
                    Path(d, name).write_bytes(b"old " + name.encode())
                before = snapshot(d)
                for check in ([], ["--check"]):
                    r = cli(*args, "--out", d, *check)
                    err = r.stderr.decode(errors="replace")
                    self.assertEqual(r.returncode, 3, err)
                    self.assertEqual(len(err.strip().splitlines()), 1, err)
                    self.assertTrue(err.startswith("rejected: "), err)
                    for name in names:
                        self.assertIn(name, err)
                    self.assertEqual(snapshot(d), before)
                absent = Path(d, "not-there")
                self.assertEqual(cli(*args, "--out", absent).returncode, 3)
                self.assertFalse(absent.exists(), "a rejected run created DIR")

    def test_no_traceback_on_odd_input(self):
        for label, data in (("huge int", raw_member(rec(AC0), MEMBERS[rec(AC0)].replace(
                b'"worst_m":', b'"worst_m": 1' + b"0" * 400 + b', "x":', 1))),
                ("deep", raw_member(rec(AC0), b"[" * 100000)),
                ("encrypted", patched(rec(AC0), 6, 8, lambda v: v | 1)),
                ("lone surrogate label", altered(on_top(rec(AC0), label="\ud800"),
                                                 (cmp_(AC0, AC1), lambda d: d["baseline"].update(label="\ud800")))),
                ("lone surrogate platform", altered(on_top(rec(AC0), platform="\ud800"),
                                                    (cmp_(AC0, AC1), lambda d: d["baseline"].update(platform="\ud800"))))):
            with self.subTest(label), temp() as d:
                path = Path(d, "a.zip")
                path.write_bytes(data)
                r = cli(path, "--out", Path(d, "out"), "--any-archive")
                self.assertNotIn(b"Traceback", r.stderr)
                self.assertEqual(r.returncode, 3, r.stderr.decode(errors="replace"))
                self.assertFalse(Path(d, "out").exists())

    def test_check(self):
        with temp() as d:
            out = Path(d, "out")
            self.assertEqual(cli(ARCHIVE, "--out", out, "--check").returncode, 1)
            self.assertFalse(out.exists(), "--check created DIR")
            self.assertEqual(cli(ARCHIVE, "--out", out).returncode, 0)
            before = snapshot(out)
            self.assertEqual(cli(ARCHIVE, "--out", out, "--check").returncode, 0)
            self.assertEqual(snapshot(out), before)
            for name in OUTPUTS:
                good = (out / name).read_bytes()
                for label, change in (("appended", lambda p: p.write_bytes(good + b" ")),
                                      ("truncated", lambda p: p.write_bytes(good[:-1])),
                                      ("missing", lambda p: p.unlink())):
                    with self.subTest(name=name, change=label):
                        change(out / name)
                        before = snapshot(out)
                        self.assertEqual(cli(ARCHIVE, "--out", out, "--check").returncode, 1)
                        self.assertEqual(snapshot(out), before)
                        (out / name).write_bytes(good)

    def test_usage(self):
        out = self.root / "unused"
        for label, args in (("nothing", []), ("no out", [ARCHIVE]),
                            ("out without value", [ARCHIVE, "--out"]), ("unknown", [ARCHIVE, "--out", out, "--nope"]),
                            ("two archives", [ARCHIVE, ARCHIVE, "--out", out])):
            with self.subTest(label):
                r = cli(*args)
                self.assertEqual(r.returncode, 2, r.stderr.decode(errors="replace"))
                self.assertNotIn(b"Traceback", r.stderr)
        self.assertFalse(out.exists())

    def test_archive_left_out(self):
        with temp() as d:
            out = Path(d, "out")
            r = cli("--out", out, cwd=d, archive_variable=ARCHIVE)
            self.assertEqual(r.returncode, 0, r.stderr.decode(errors="replace"))
            self.assertEqual(self.outputs(out), self.outputs(self.good))
            r = cli("--out", Path(d, "other"), cwd=d, archive_variable=self.rezip)
            self.assertEqual(r.returncode, 3, "the variable does not skip the pin")
            r = cli("--out", Path(d, "none"), cwd=d, archive_variable=Path(d, "nope.zip"))
            self.assertEqual(r.returncode, 2)
            self.assertNotIn(b"Traceback", r.stderr)
            self.assertIn(b"DEADRECKON_SITL_ARCHIVE", r.stderr)
            self.assertFalse(Path(d, "none").exists())

    def test_no_archive_anywhere(self):
        if any((p / "docs/data/sitl-releases.zip").is_file() for p in TOOL.parents):
            self.skipTest("the tool sits inside a checkout, so it always finds an archive")
        with temp() as d:
            r = cli("--out", Path(d, "out"), cwd=d, archive_variable=None)
            self.assertEqual(r.returncode, 2, r.stderr.decode(errors="replace"))
            self.assertNotIn(b"Traceback", r.stderr)
            self.assertIn(b"DEADRECKON_SITL_ARCHIVE", r.stderr)
            self.assertFalse(Path(d, "out").exists())

    def test_main_returns_int(self):
        with temp() as d:
            self.assertEqual(run_main(ARCHIVE, "--out", Path(d, "a")), 0)
            self.assertEqual(run_main(self.bad, "--out", Path(d, "b"), "--any-archive"), 3)
            self.assertEqual(run_main(ARCHIVE, "--out", Path(d, "c"), "--check"), 1)
            try:
                code = run_main()
            except SystemExit as e:
                self.fail("main() raised SystemExit(%s) instead of returning it" % e.code)
            self.assertEqual(code, 2)

    def test_unpinned_is_labelled(self):
        out = self.root / "unpinned"
        self.assertEqual(cli(self.rezip, "--out", out, "--any-archive").returncode, 0)
        said = re.compile(r"not\b[^.<\"]{0,40}\bpinned|unpinned|\"pinned\":\s*false", re.I)
        for name, data in self.outputs(out).items():
            if PLACEHOLDER and name.endswith(".html"):
                continue
            with self.subTest(name):
                self.assertRegex(data.decode("utf-8"), said)

    @html_text
    def test_offline(self):
        html = (self.good / OUTPUTS[0]).read_text(encoding="utf-8")
        for label, pattern in (("src", r"<[a-z][^<>]*\ssrc\s*=\s*[\"']?(?!data:|#)"), ("link", r"<link\b"),
                               ("import", r"@import"), ("css url", r"url\(\s*[\"']?(?!data:|#)(https?:|//)"),
                               ("fetch", r"\bfetch\s*\("), ("xhr", r"XMLHttpRequest|WebSocket|EventSource|sendBeacon"),
                               ("module import", r"\bimport\s*\(|\bfrom\s+[\"']https?:"),
                               ("frames", r"<(iframe|object|embed|base)\b"), ("refresh", r"http-equiv=[\"']?refresh")):
            with self.subTest(label):
                self.assertNotRegex(html, re.compile(pattern, re.I))

    # The model's layout: model["pairs"][i]["rows"][j] with "older" / "newer" sides.
    def sides(self):
        model = pv.load(ARCHIVE)
        out = {}
        for pair in model["pairs"]:
            for row in pair["rows"]:
                for side in ("older", "newer"):
                    out[pair[side], row["key"]] = (row, row[side])
        self.assertEqual(len(out), 320)
        return out

    def test_lost_without_breach_is_never_called_safe(self):
        sides = self.sides()
        lost = {k: v for k, v in sides.items() if v[1]["representative"]["position"]["timing"] == "in_window"}
        unbreached = {k for k, v in lost.items() if not v[1]["majority_breached"]}
        self.assertEqual(len(unbreached), 22)
        for k, (row, side) in sides.items():
            with self.subTest(k):
                self.assertNotRegex(row["summary"].lower(), r"\bsafe\b|\bon course\b|within (the )?limits?")
                if k in unbreached:
                    # a split row says "split", which is as true; it must never say a clean result
                    self.assertIn(side["outcome"], ("position_unavailable", "split"))
                    if not row["older"]["breaches"] and not row["newer"]["breaches"]:
                        self.assertIn("missing evidence", row["summary"])
                if k in lost:
                    self.assertIsNone(side["representative"]["end_error_m"])
                    self.assertEqual(side["representative"]["position"]["other_flights"], "not archived")

    def test_loss_fields_match_the_recordings(self):
        sides = self.sides()
        for folder in FOLDERS:
            for r in json.loads(MEMBERS[rec(folder)])["flights"]:
                key = "%s#%s" % (r["case"], r["seed"])
                side = sides[folder, key][1]
                shown, p = side["representative"], side["representative"]["position"]
                lost = r["position_lost_after_s"]
                with self.subTest(folder=folder, key=key):
                    self.assertEqual(side["breaches"], r["repeats_unsafe"])
                    self.assertEqual(p["first_loss_after_s"], lost)
                    self.assertEqual(p["timing"], "none" if lost is None else "in_window" if lost <= 150 else "after_window")
                    self.assertEqual(shown["end_error_m"], r["end_m"] if lost is None else None)
                    if p["reported_again_by_s"] is not None:
                        self.assertGreater(p["reported_again_by_s"], lost)
                    spans = p["window"]
                    self.assertEqual(spans[0]["from_s"], 0)
                    for x, y in zip(spans, spans[1:]):
                        self.assertEqual(x["to_s"], y["from_s"])
                    self.assertTrue(all(x["from_s"] < x["to_s"] <= 150 for x in spans), spans)
        # breaches long after a loss at 5.2 s: the loss must not be drawn as lasting
        for route in "245":
            p = sides[XP1, "loss#" + route][1]["representative"]["position"]
            self.assertIsNotNone(p["reported_again_by_s"])

    def test_peak_is_not_a_breach(self):
        sides = self.sides()
        for folder, key in ((XP0, "loss#2"), (XP1, "loss#1"), (XP1, "loss#3")):
            with self.subTest(folder=folder, key=key):
                self.assertFalse(sides[folder, key][1]["majority_breached"])
                self.assertEqual(sides[folder, key][1]["breaches"], 1)

    def test_change_needs_unanimity(self):
        for (folder, key), (row, _) in self.sides().items():
            o, n = row["older"], row["newer"]
            flip = o["majority_breached"] != n["majority_breached"]
            sure = o["breaches"] in (0, 3) and n["breaches"] in (0, 3)
            want = "same" if not flip else "inconclusive" if not sure else "new" if n["majority_breached"] else "resolved"
            self.assertEqual(row["change"], want, (folder, key))

    def test_wording(self):
        for name, data in self.outputs(self.good).items():
            with self.subTest(name):
                self.assertNotRegex(data.decode("utf-8").lower(), r"never came down|did not come down|stayed airborne")


class DocumentedLimits(Base):
    """NOT DETECTABLE once the pin is off: each change is self-consistent and nothing else in the archive repeats
    the number. Each is asserted as ACCEPTED today and marked as not the pinned archive, so a change shows up here."""

    def test_undetectable_in_principle(self):
        def nudge(d):
            find(d, "loss#3")["worst_m_of_each"][0] = 32.0

        def track(x):
            x["p"][150][0] += 1.0

        fake = "f" * 64
        cases = {
            "a non-representative peak": altered((rec(XP0), nudge)),
            "a safe row's vertical peak": altered(on_row(AC0, SKY, worst_vertical_m=0.01)),
            "loss time changed on a row with no track": altered(on_row(XC0, "loss#1", position_lost_after_s=6.0)),
            "split vote that stays inconclusive": altered(on_row(XP0, "loss#2", repeats_unsafe=0)),
            "notice time": altered(on_row(AP0, "loss#1", noticed_after_s=1.0)),
            "1 m in a track": altered(on_track(AC0, DRIFT, track)),
            "binary hash in recording and comparison": altered(
                on_top(rec(AC0), source_sha256=fake), (cmp_(AC0, AC1), lambda d: d["baseline"].update(source_sha256=fake))),
        }
        for label, data in cases.items():
            with self.subTest(label):
                self.assertIs(load_bytes(data)["archive"]["pinned"], False)
                with self.assertRaises(pv.EvidenceError):
                    load_bytes(data, any_archive=False)


if __name__ == "__main__":
    unittest.main(verbosity=1)
