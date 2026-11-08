"""Runs under the replaying Python, inside the pinned copy of deadreckon. Two small jobs:

    inside.py probe OUTSIDE        versions, where the code really came from, and whether the confinement holds
    inside.py explain CAMPAIGN BLOCK SLOT INDEX SAVE
                                   the replay command refuses to save a run that disagrees. This saves the same
                                   files for it, so that both sets of values can be shown.
"""
import hashlib
import json
import multiprocessing as mp
import os
import platform
import socket
import sys
from pathlib import Path


def origin(_=None):
    import deadreckon.bench.campaign_export as x
    return str(Path(x.__file__).resolve().parents[2])


def child(pipe):
    pipe.send(origin())


def refused(act):
    try:
        act()
    except OSError as e:
        return isinstance(e, PermissionError)
    return False


def probe(outside):
    import numpy as np
    from deadreckon import __version__
    from deadreckon.bench import campaign
    from deadreckon.rng import SIM_VERSION
    ctx = mp.get_context("spawn")  # the way the filter's own process is started
    ours, theirs = ctx.Pipe()
    p = ctx.Process(target=child, args=(theirs,))
    p.start()
    far = ours.recv()
    p.join()
    try:
        blas = np.show_config(mode="dicts")["Build Dependencies"]["blas"]
        blas = f"{blas.get('name')} {blas.get('version')}"
    except (TypeError, KeyError):
        blas = "unknown"

    def write():
        with open(outside, "x"):
            pass
        os.unlink(outside)
    x = {"origins": [origin(), far], "python": platform.python_version(), "build": sys.version.replace("\n", " "), "numpy": np.__version__, "blas": blas,
         "deadreckon": __version__, "sim_version": SIM_VERSION, "code_sha256": campaign.code_hash(), "system": f"{platform.system()} {platform.release()}",
         "machine": platform.machine(), "network_refused": refused(lambda: socket.create_connection(("127.0.0.1", 9), 1)), "outside_writes_refused": refused(write)}
    print(json.dumps(x))


def explain(out, block, slot, index, save):
    import numpy as np
    from deadreckon import __version__
    from deadreckon.bench import campaign, campaign_export as x
    campaign._one_thread()
    m, row = x.select(out, block, slot, index)
    flights, files, seen = {}, {}, None
    for label, r in {"control": index, **({"fault": slot * campaign.SEEDS + index} if slot else {})}.items():
        seen = x.observe(m["name"], row, r, m["limit_m"])
        was, now, wrong = x.compare(row, r, seen)
        if wrong:  # compare leaves these as digits when anything disagrees
            for d in (was, now):
                d.update({k: d[k] == "1" for k in campaign.FLAGS}, detection=x.verdict.OUTCOMES[int(d["detection"])])
        flights[label] = {"run": r, "scenario": seen["case"], "recorded": was, "replayed": now, "disagrees": wrong, "phase_edges_s": seen["edges"].tolist()}
        files.update({k: v for k, v in x._series(label, seen).items() if not k.startswith("truth/")})
    files["truth/flight.csv"] = x._truth(seen)
    receipt = {"record": {"block": block, "slot": slot, "index": index, "filter": row["filter"], "scenario": row["scenarios"][slot], "seed": f"{m['name']}/{block}/{index}"},
               "replayed_with": {"deadreckon": __version__, "code_sha256": campaign.code_hash(), "numpy": np.__version__, "python": platform.python_version()},
               "tolerance": {"nees_floor": 1e-6, "metres": x.campaign_report.TOLERANCE_M, "relative": x.RELATIVE, "times_s": 1 / x.verdict.HZ}, "flights": flights,
               "files": {k: {"sha256": hashlib.sha256(v).hexdigest(), "bytes": len(v)} for k, v in files.items()}}
    files["receipt.json"] = x._json(receipt)
    x.write(save, files)


if __name__ == "__main__":
    if sys.argv[1] == "probe":
        probe(sys.argv[2])
    else:
        explain(sys.argv[2], *map(int, sys.argv[3:6]), sys.argv[6])
