#!/usr/bin/env python3
"""Independent recount of the archived simulator flights and split votes.

Python 3.9 standard library only. Reads the zip members in memory; writes only --out.
    python3 -I -S validation/independent_counts.py [ARCHIVE] [--out FILE]
ARCHIVE is docs/data/sitl-releases.zip from a deadreckon checkout. Without it, DEADRECKON_SITL_ARCHIVE is used, or that
file in the current folder or in a checkout that holds this script. Shares no code with paired_viewer.py.
Exits 1 on any internal inconsistency, 2 when it has nothing to read or cannot write.
"""
import hashlib
import io
import json
import os
import sys
import zipfile
from pathlib import Path

NAME, VARIABLE = "docs/data/sitl-releases.zip", "DEADRECKON_SITL_ARCHIVE"

WINDOW_S = 150.0
CASES = 8
ROUTES = 5
REPEATS = 3


class Inconsistent(Exception):
    pass


def check(cond, message):
    if not cond:
        raise Inconsistent(message)


def is_int(value):
    return type(value) is int


def no_duplicate_keys(pairs):
    out = {}
    for key, value in pairs:
        check(key not in out, "duplicate JSON key %r" % key)
        out[key] = value
    return out


def load(z, name):
    return json.loads(z.read(name).decode("utf-8"), object_pairs_hook=no_duplicate_keys)


def key_of(row):
    return "%s#%s" % (row["case"], row["seed"])


def read_build(folder, rec):
    rows = rec["flights"]
    check(len(rows) == CASES * ROUTES, "%s: %d rows" % (folder, len(rows)))
    check(len(rec["cases"]) == CASES and len(set(rec["cases"])) == CASES, "%s: cases" % folder)
    check(len(rec["seeds"]) == ROUTES and len(set(rec["seeds"])) == ROUTES, "%s: seeds" % folder)
    check(rec["repeats"] == REPEATS, "%s: header repeats" % folder)
    check(rec["could_not_fly"] == 0, "%s: could_not_fly" % folder)
    by_key = {}
    for row in rows:
        k = key_of(row)
        where = "%s %s" % (folder, k)
        check(k not in by_key, where + ": duplicate row")
        by_key[k] = row
        check(row["case"] in rec["cases"] and row["seed"] in rec["seeds"], where + ": unknown case/route")
        check(row["status"] == "flown", where + ": status %r" % row["status"])
        check(row["repeats"] == REPEATS and is_int(row["repeats"]), where + ": repeats")
        votes = row["repeats_unsafe"]
        check(is_int(votes) and 0 <= votes <= row["repeats"], where + ": votes")
        check(type(row["unsafe"]) is bool and row["unsafe"] == (votes >= 2), where + ": majority")
        check(len(row["worst_m_of_each"]) == row["repeats"], where + ": worst_m_of_each length")
        sha = row["replay_sha256"]
        check(isinstance(sha, str) and len(sha) == 64 and set(sha) <= set("0123456789abcdef"),
              where + ": hash")
        lost = row["position_lost_after_s"]
        check(lost is None or isinstance(lost, (int, float)), where + ": position_lost_after_s")
    check(set(by_key) == {"%s#%s" % (c, s) for c in rec["cases"] for s in rec["seeds"]},
          folder + ": grid incomplete")
    check(len({r["replay_sha256"] for r in rows}) == len(rows), folder + ": repeated mission hash")

    by_repeats = sum(r["repeats"] for r in rows)
    by_worst = sum(len(r["worst_m_of_each"]) for r in rows)
    check(by_repeats == by_worst == rec["autopilot_flights"],
          "%s: flight totals %d %d %d" % (folder, by_repeats, by_worst, rec["autopilot_flights"]))

    control = [r for r in rows if r["case"] == "open_sky"]
    check(len(control) == ROUTES, folder + ": control rows")
    lost = [r["position_lost_after_s"] for r in rows if r["position_lost_after_s"] is not None]
    return by_key, {
        "flights": by_repeats,
        "combinations": len(rows),
        "breaches": sum(r["repeats_unsafe"] for r in rows),
        "majority_failures": sum(1 for r in rows if r["unsafe"]),
        "split_votes": sum(1 for r in rows if 0 < r["repeats_unsafe"] < r["repeats"]),
        "control_flights": sum(r["repeats"] for r in control),
        "control_breaches": sum(r["repeats_unsafe"] for r in control),
        "position_lost_in_window": sum(1 for v in lost if v <= WINDOW_S),
        "position_lost_after_window": sum(1 for v in lost if v > WINDOW_S),
    }


def compare(a, b):
    out = {"matched": 0, "new": [], "resolved": [], "inconclusive": [],
           "split_but_majority_unchanged": []}
    for k in sorted(set(a) | set(b)):
        check(k in a and k in b, "unmatched combination " + k)
        x, y = a[k], b[k]
        check(x["replay_sha256"] == y["replay_sha256"], "mission hash differs for " + k)
        out["matched"] += 1
        split = any(0 < r["repeats_unsafe"] < r["repeats"] for r in (x, y))
        if x["unsafe"] != y["unsafe"]:
            out["inconclusive" if split else ("new" if y["unsafe"] else "resolved")].append(k)
        elif split:
            out["split_but_majority_unchanged"].append(k)
    return out


def compute(path):
    with open(path, "rb") as f:
        blob = f.read()
    result = {"archive_sha256": hashlib.sha256(blob).hexdigest(), "flights": 0,
              "builds": {}, "split_votes": [], "pairs": {}, "position_lost": []}
    rows = {}
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        names = z.namelist()
        check(len(names) == len(set(names)), "duplicate zip members")
        builds = sorted(n.split("/")[0] for n in names if n.endswith("/recording.json"))
        pairs = sorted(n.split("/")[0] for n in names if n.endswith("/comparison.json"))
        check(len(builds) == 8 and len(pairs) == 4, "expected 8 builds and 4 pairs")
        for folder in builds:
            rows[folder], result["builds"][folder] = read_build(
                folder, load(z, folder + "/recording.json"))
    for folder in builds:
        for k, r in sorted(rows[folder].items()):
            if 0 < r["repeats_unsafe"] < r["repeats"]:
                result["split_votes"].append({"build": folder, "case": r["case"], "route": r["seed"],
                                              "breaches": r["repeats_unsafe"], "repeats": r["repeats"]})
            if r["position_lost_after_s"] is not None:
                result["position_lost"].append({"build": folder, "case": r["case"], "route": r["seed"],
                                                "after_s": r["position_lost_after_s"]})
    for pair in pairs:
        old, new = pair.split("-to-")
        check(old in rows and new in rows, "pair names unknown build " + pair)
        result["pairs"][pair] = compare(rows[old], rows[new])
    result["flights"] = sum(b["flights"] for b in result["builds"].values())
    check(result["flights"] == sum(len(r["worst_m_of_each"]) for t in rows.values() for r in t.values()),
          "grand total mismatch")
    check(len(result["split_votes"]) == sum(b["split_votes"] for b in result["builds"].values()),
          "split total mismatch")
    return result


def find_archive():
    if os.environ.get(VARIABLE):
        return os.environ[VARIABLE]
    for folder in (Path.cwd(), *Path(__file__).resolve().parents):
        if (folder / NAME).is_file():
            return str(folder / NAME)
    return None


def main(argv):
    out = None
    if len(argv) >= 2 and argv[-2] == "--out":
        argv, out = argv[:-2], argv[-1]
    if len(argv) > 1 or any(a.startswith("-") for a in argv):
        sys.stderr.write("usage: independent_counts.py [ARCHIVE] [--out FILE]\n")
        return 2
    path = argv[0] if argv else find_archive()
    if path is None:
        sys.stderr.write("No archive found. Name it, set %s to its path, or run from the root of a deadreckon "
                         "checkout, which holds %s.\n" % (VARIABLE, NAME))
        return 2
    try:
        result = compute(path)
    except OSError as error:
        sys.stderr.write("Cannot read the archive %r: %s. Name %s from a deadreckon checkout, or set %s to its path.\n"
                         % (path, error.strerror, NAME, VARIABLE))
        return 2
    except zipfile.BadZipFile as error:
        sys.stderr.write("INCONSISTENT: %r is not a readable zip: %s\n" % (path, error))
        return 1
    except (Inconsistent, KeyError) as error:
        sys.stderr.write("INCONSISTENT: %s\n" % error)
        return 1
    print("archive sha256", result["archive_sha256"])
    print("flights", result["flights"])
    columns = list(next(iter(result["builds"].values())))
    print("build | " + " | ".join(columns))
    for name, b in result["builds"].items():
        print(name + " | " + " | ".join(str(b[c]) for c in columns))
    print("split votes (%d)" % len(result["split_votes"]))
    for s in result["split_votes"]:
        print("  %(build)s %(case)s#%(route)s %(breaches)d/%(repeats)d" % s)
    for name, p in result["pairs"].items():
        print(name, json.dumps(p))
    print("position lost (%d)" % len(result["position_lost"]))
    for p in result["position_lost"]:
        print("  %(build)s %(case)s#%(route)s %(after_s)s" % p)
    if out:
        try:
            with open(out, "w") as f:
                json.dump(result, f, indent=1)
                f.write("\n")
        except OSError as error:
            sys.stderr.write("Cannot write %r: %s\n" % (out, error.strerror))
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
