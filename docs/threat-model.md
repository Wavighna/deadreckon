# What the referee protects, and what it doesn't

This covers three things people might rely on: a score someone ran themselves, a ranked round, and a hosted test.
**No outside party has reviewed any of it, and no public ranked round has been held.** We don't call any score unfakeable.

## Reproducible is not the same as tamper-proof

| | A local run | A ranked round | A hosted test |
|---|---|---|---|
| Can someone else get the same numbers? | yes, from the seed and versions | yes, after the seeds are published | yes: download `recording.json`, fly the same scenarios locally |
| Does it prove the entry didn't cheat? | **no** | makes cheating much harder; you still trust the operator | **no**: scenarios and seeds are the team's own |
| Who could still fake it? | the person who ran it | the operator | anyone who knows the seeds |

A local run can be faked completely. The simulator and practice seeds are public, so a filter can recognise the flight from its first
message and recite the truth. [tests/test_cheating.py](../tests/test_cheating.py) does it: 0.0 m of error on a published seed. The same code
gets nothing from a secret seed, which is why ranked rounds exist and why practice results are labelled as practice.

## What an entry might try

| Attempt | What stops it | Tested with real containers |
|---|---|---|
| Read truth from its inputs | it is sent measurements only, never truth, seed or scenario | in a separate process, locally |
| Look ahead | the next measurement is sent only after an answer | by construction |
| Guess the seed | 256 random bits per flight, committed in advance as a hash | |
| Read the operator's files | read-only container; the only host file in it is its own source | yes |
| Send data out, or fetch a model | no network | yes |
| Gain privileges | user 65534, no capabilities, no new privileges, seccomp | yes |
| Use up memory, processes or time | 512 MB, 64 processes, 1 CPU, a time limit per flight | yes |
| Hang, flood, or send malformed answers | time limit, length-checked frames, never unpickled; the entry is void | yes |
| Pass notes between flights | a new container each time, nothing writable | yes |
| Claim a tiny uncertainty | consistency (NEES) multiplies the accuracy score | |
| Claim a huge uncertainty | penalised too, less heavily | |
| Change an answer after the reveal | published receipts | |

## What it does not stop

- **A dishonest operator.** They hold the seeds. They could tell a friend, redraw seeds until a set suits, or invent a void. Publishing
  the commitment before entries, and receipts before the reveal, narrows this. Only a second, independent operator would close it.
- **A kernel or Docker exploit.** Containers share the host's kernel. Use a disposable machine.
- **Side channels.** An entry can see its CPU model, kernel version and the time, and could encode them in its answers.
- **Tuning to the simulator.** An entry can be excellent at this simulator and poor in the air. Secret seeds hide the draw, not the model.
- **Copied entries.** Nothing detects one team submitting another's work.
- **Few flights.** A round's ranking is a sample. Read the intervals.
- **ArduPilot and PX4 results.** They are run and reported by whoever runs them. There are no ranked autopilot rounds.

## Metrics from the original plan

| Metric | State |
|---|---|
| CEP50, CEP90, NEES, share outside 95% | scored |
| Drift rate, time to hazard, detection delay, false alarms, calibration | reported, not scored: [metrics.md](metrics.md) |
| NIS | **can't be measured**: a filter's innovations are not in its output, and guessing them would be inventing data |
| Broadband and pulsed jamming, barometer, magnetometer, radar altimeter, terrain matching | **not in the navigation-only simulator**. GPS loss stands in for jamming; barometer and compass faults are tested on real autopilots |

## Checked how

`DEADRECKON_DOCKER=1 python -m pytest tests/test_rounds.py tests/test_service.py tests/test_cheating.py` starts real containers with
hostile entries. The [isolated referee workflow](../.github/workflows/rounds.yml) runs it on a clean Linux machine, along with a complete
rehearsal: commit, fly, receipts, reveal and independent check. A rehearsal is not a ranked result.
