# Autopilot release comparisons

The [benchmark job](https://github.com/Wavighna/deadreckon/actions/runs/52399628036) recorded 960 software-in-the-loop flights on eight builds. These public practice runs are separate from the estimator campaign and the [hover trials](paired-sitl.md).

**Read the counts as recorded outcomes.** Matching a route and scenario identifies the planned mission. The [comparability audit](../tools/paired-evidence/README.md) blocks all 40 PX4 plane comparisons because the aircraft started the test window about 417–811 m apart horizontally and 117–118 m apart vertically. Both builds had a recorded starting position for 22 combinations. The other 18 use at least one estimate from other tracks on the same route. The three inconclusive changes below describe split votes, a separate issue from the starting positions.

| Release comparison | Matched routes × scenarios | New | Resolved | Inconclusive changes |
|---|---:|---:|---:|---:|
| ArduCopter 4.6.3 → 4.7.3 | 40 | 0 | 0 | 0 |
| ArduPlane 4.6.3 → 4.7.3 | 40 | 0 | 0 | 0 |
| PX4 copter 1.16.2 → 1.17.0 | 40 | 0 | 0 | 0 |
| PX4 plane 1.16.2 → 1.17.0 | 40 | 0 | 0 | 3 |

A changed majority counts as a regression or resolution only when all repeats agree on both builds. A split vote can also leave the majority unchanged. Zero confirmed changes does not establish equivalence. None of the four pairs isolates the effect of the flight code. Simulator versions and default settings were not archived.

| Build | Flights | Breaches | Majority failures | Split votes | Control breaches |
|---|---:|---:|---:|---:|---:|
| ArduCopter 4.6.3 | 120 | 60/120 | 20/40 | 0/40 | 0/15 |
| ArduCopter 4.7.3 | 120 | 60/120 | 20/40 | 0/40 | 0/15 |
| ArduPlane 4.6.3 | 120 | 75/120 | 25/40 | 0/40 | 0/15 |
| ArduPlane 4.7.3 | 120 | 75/120 | 25/40 | 0/40 | 0/15 |
| PX4 copter 1.16.2 | 120 | 60/120 | 20/40 | 0/40 | 0/15 |
| PX4 copter 1.17.0 | 120 | 60/120 | 20/40 | 0/40 | 0/15 |
| PX4 plane 1.16.2 | 120 | 71/120 | 24/40 | 3/40 | 0/15 |
| PX4 plane 1.17.0 | 120 | 70/120 | 23/40 | 3/40 | 0/15 |

Each build flew five routes across eight scenarios, three repeats per combination. Breaches count individual flights. Majority failures count combinations with at least two breaches. Control flights are included in the totals.

A breach requires horizontal error over 50 m or vertical error over 20 m for one continuous second during the 150 s test window. Position unavailable is a separate outcome. A lack of recorded error does not establish that the vehicle stayed on course. Five routes are too few to rank builds. Vehicle dynamics and sensors differ between simulators.

## Reproduce the comparison

From an installed checkout, run `python examples/check_sitl_releases.py --check`. The [archive](data/sitl-releases.zip) includes the eight recordings, representative failure replays and four original comparisons from commit a02463e. Each mission hash covers the vehicle, route, home and scenario. It does not cover every sensor sample. This check verifies repeat counts, majority decisions, pair identities and changed verdicts. It cannot reconstruct missing raw logs or authenticate the original operator.

To fly the tests again, use the [benchmark workflow](../.github/workflows/benchmark.yml) and compare binary hashes against the recordings. See [simulator limits](autopilots.md).
