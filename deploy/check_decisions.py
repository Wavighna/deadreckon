"""Check the installed distribution against the archived release pairs, outside the checkout."""
import argparse
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
from zipfile import ZipFile

PAIRS = "53de886fb48eb85a4f60c1b5a6f2fe419d5f9c13a25018a7c7c3218828b3f69a"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def check_links(report, sides):
    files = {f"{side}/{p.name}": p for side, folder in sides.items() for p in folder.glob("*.json")}
    hashes = {name: digest(p) for name, p in files.items()}
    require(hashes == report["inputs"], "recorded input hashes differ")
    documents = {}
    count = 0
    for finding in report["findings"]:
        if finding["level"] != "regression":
            continue
        require(finding["evidence"], "unsupported regression")
        for link in finding["evidence"]:
            name = link["file"]
            require(link["sha256"] == hashes[name], "wrong evidence digest")
            if name not in documents:
                documents[name] = json.loads(files[name].read_bytes())
            value = documents[name]
            pointer = link["pointer"]
            require(pointer.startswith("/"), "invalid evidence pointer")
            for key in pointer[1:].split("/"):
                key = key.replace("~1", "/").replace("~0", "~")
                value = value[int(key)] if isinstance(value, list) else value[key]
            require(json.dumps(value, sort_keys=True) == json.dumps(link["value"], sort_keys=True),
                    f"wrong value for {name}{pointer}")
            count += 1
    return count


def run(root, dest, name, before, after, expected, extra=()):
    folder = dest / name
    args = [sys.executable, "-I", "-m", "deadreckon.bench.cli", "decision", before, after, "--out", folder, *extra]
    proc = subprocess.run(args, cwd=root, capture_output=True, timeout=120)
    require(proc.returncode == expected, f"{name} exited {proc.returncode}: {proc.stderr[-600:]!r}")
    output = folder / "decision.json"
    page = folder / "decision.html"
    report = json.loads(output.read_bytes())
    outcome = {0: "pass", 1: "invalid", 3: "regression", 4: "inconclusive"}[expected]
    require(report["outcome"] == outcome and report["exit_code"] == expected, f"{name} result mismatch")
    require(report["headline"] in page.read_text(encoding="utf-8"), f"{name} page mismatch")
    sources = [f["source"] for f in report["findings"] if f["level"] == "regression"]
    if expected != 1:
        counts = {"forward": (3, 6), "reverse": (2, 0)}.get(name, (0, 0))
        require((sources.count("gate"), sources.count("recovery")) == counts
                and len(sources) == report["counts"]["regression"] == sum(counts), "wrong regression counts")
        links = check_links(report, {"baseline": before, "candidate": after})
    else:
        require(any("candidate/replays.json" in f["text"] for f in report["findings"]),
                "changed input was not identified")
        links = 0
    print(name, outcome, len(sources), "regressions,", links, "links checked", flush=True)
    return dict(outcome=outcome, exit=expected, links=links, json=digest(output), html=digest(page))


def verify(archive, package, dest):
    require(digest(archive) == PAIRS, "unexpected recording archive")
    dist = importlib.metadata.distribution("deadreckon")
    origin = json.loads(dist.read_text("direct_url.json") or "{}").get("archive_info", {})
    package_hash = digest(package)
    require(origin.get("hashes", {}).get("sha256") == package_hash
            or origin.get("hash") == "sha256=" + package_hash, "installed archive does not match")
    dest = dest.resolve()
    dest.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        with ZipFile(archive) as z:
            z.extractall(root)
        old, new = (root / "traced" / label for label in ("Ungated", "FilterpyEKF"))
        results = {}
        for name, a, b, expected in (
            ("forward", old, new, 3), ("reverse", new, old, 3), ("self", old, old, 0),
            ("legacy", root / "legacy" / old.name, root / "legacy" / new.name, 4),
        ):
            results[name] = run(root, dest, name, a, b, expected)
        first = json.loads((dest / "forward/decision.json").read_bytes())
        audit = root / "prior.json"
        audit.write_text(json.dumps(first["parts"]["audit"]["result"]), encoding="utf-8")
        # A whitespace change preserves the parsed values but breaks the trusted byte record.
        with (new / "replays.json").open("ab") as stream:
            stream.write(b"\n")
        results["changed"] = run(root, dest, "changed", old, new, 1, ["--audit", audit])
    receipt = dict(package=package.name, sha256=package_hash, version=dist.version,
                   python=platform.python_version(), pairs_sha256=PAIRS, checks=results)
    (dest / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("archive", "package", "out"):
        parser.add_argument(argument, type=Path)
    args = parser.parse_args()
    verify(args.archive, args.package, args.out)
