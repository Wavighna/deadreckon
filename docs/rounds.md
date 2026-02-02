# Ranked rounds

Practice seeds are public, so practice scores prove nothing about an entry. A round uses secret seeds:
commit to them, fly submitted code on them in a sandbox, then reveal them so anyone can re-check the board.

## Run a round

You need Linux with Docker (rootful, or rootless on cgroup v2) and this repository. Build the sandbox
image once; only this step uses the network.

```
docker build -f Dockerfile.rounds -t deadreckon-rounds .

python -m deadreckon.rounds create --admin round1-private --public round1 --threat slow_drift --flights 100
python -m deadreckon.rounds run    --admin round1-private --public round1 \
    --entry alice=alice.py:Filter --entry bob=bob.py:Nav
python -m deadreckon.rounds reveal --admin round1-private --public round1
```

1. **`create`** draws one 256-bit seed per flight and fixes the threat, limits, image ID and scoring code.
   It prints a commitment. **Publish `round.json` before you accept entries.**
2. **`run`** locks the full entry list, then flies each entry, one flight at a time, each in a new
   container. **Publish `entries.json` and `receipts/*.sha256` before the reveal.** If the run is
   interrupted, use `run` again without `--entry`: finished entries are kept and unfinished ones start over.
3. **`reveal`** verifies the round, then writes `bundle.json`: seeds, every answer that was scored, and the
   reports. Add `--include-sources` to publish the entries' code, if the entrants agreed.

Never publish or share the admin directory before the reveal. It holds the seeds and the full trails,
which nearly give away the truth. Files are written once; a new round needs new directories.

An entry is one UTF-8 Python file with a class that follows the usual `Estimator` protocol. It may import
NumPy, `deadreckon`, `deadreckon.geo` and `deadreckon.nav`. Any exception, bad answer or exceeded limit
in any flight voids the entry, and the receipt says why.

## Verify a round

Offline, without Docker, from the deadreckon version the round used:

```
python -m deadreckon.rounds verify bundle.json --commitment HEX \
    --entries-sha256 HEX --receipt alice=HEX --receipt bob=HEX
```

Take these values from the announcements, not from the bundle. The entries value is printed by `run`; it is
also the SHA-256 of `entries.json`. The command says which optional checks you left out.

| A passing check shows | Because |
|---|---|
| The seeds and configuration were fixed when the commitment was published | SHA-256 commitment |
| Each score follows from the published answers and those seeds | the ordinary scorer recomputes truth and score |
| No entry was added, dropped or renamed after the entries were announced | `--entries-sha256` |
| No answer, score or void reason changed after the receipts were announced | `--receipt` |

**It cannot show** the following, so you are trusting the operator that:

- The seeds were drawn at random. An operator could draw many sets and pick one. Committing before entries
  arrive stops them picking a set to suit an entry.
- The answers came from the submitted code, in the sandbox, and a void was deserved. With the source, you
  can fly it on the revealed seeds and compare.
- Nobody was shown the seeds early, and no entry was flown more than once.
- Announcements were made when they claim. Post them somewhere with a timestamp you don't control.

## What the sandbox does

The host never imports an entry. It passes measurements through a pipe, one at a time, and sends the next
only after an answer. Answers are length-checked frames of 17 numbers, never pickles. The entry is not told
the seed, threat, round, its own entry name or how many flights there are.

| | |
|---|---|
| Network | none |
| Files | read-only root, no writable mounts; the only host file mounted is a copy of the entry, read-only |
| Identity | uid 65534, no capabilities, no new privileges, Docker's default seccomp profile |
| Limits | 512 MB with no swap, 1 CPU, 64 processes, 600 s per flight; set at `create` |
| Afterwards | the container is killed and removed, and the next flight won't start if one remains |

It fails closed. If Docker is missing, can't enforce a limit, has seccomp off (as some Docker Desktop
versions do), or can't start or remove a container, the round stops with no receipt. There is no unsandboxed
mode. A failure once the entry's code has begun counts against the entry, so use an idle machine and a
generous time limit.

Remaining risks:

- **A container shares the host's kernel.** A kernel or Docker exploit escapes it. Use a disposable
  machine with nothing else on it, ideally a VM.
- Docker access is root access to the host. Only the operator should have it.
- Docker supplies its own `/etc/hosts`, `/etc/hostname` and `/etc/resolv.conf`, and `/proc` shows
  the kernel version and hardware. An entry could encode what it sees in its answers, which become public.
- The image ID records which image was used, but rebuilding it won't give the same ID. Keep it
  (`docker save`), and pin the base image with `--build-arg BASE=python@sha256:...` (Python 3.12).
- If Docker can't see the system temporary directory (snap installs), set `TMPDIR`.

If the operator process is killed outright, a container can be left behind. The next run refuses to start
and prints the command that removes it.

## Test it

```
python -m pytest tests/test_rounds.py                         # no Docker: a stand-in runs the real worker
DEADRECKON_DOCKER=1 python -m pytest tests/test_rounds.py     # real containers, hostile entries
```

The first shows that the rules, wire format and audit work. Only the second tests isolation.
