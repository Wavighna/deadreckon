# Status, 29 December 2026

What is true of the branch `karan/crash-test-lab`, which is `main` plus the work below. DONE means built and checked by running it.
Everything here is simulation unless it says otherwise.

| | Goal | Status | Works, with evidence | Remains |
|---|---|---|---|---|
| 1 | Real autopilots | DONE | ArduPilot 4.7.3 and PX4 1.17.0 and 1.16.2, pinned, on the same missions and faults: [benchmark](benchmark.md). [What makes them hard to compare](autopilots.md). Both were installed from nothing and flown on a blank Linux machine by the `clean install` workflow. | |
| 1 | Connect your own filter | DONE | [my_estimator.py](../examples/my_estimator.py), and a third-party library: [filterpy_ekf.py](../examples/filterpy_ekf.py) | |
| 1 | `pip install deadreckon` | BLOCKED | The built package installs and runs in empty Python 3.9 and 3.13 containers; the workflow keeps the files and hashes. | The PyPI account owner must add a trusted publisher: [RELEASING.md](../RELEASING.md). Until then it doesn't work. |
| 2 | Failure discovery, navigation-only | DONE | [hunting.md](hunting.md), `tests/test_hunt.py`. One hunt of `monitored_ekf`: 11,043 runs, 20 findings, each confirmed by a sealed run. | |
| 2 | Failure discovery, copters | DONE | [Two complete hunts](hunting.md#hunts-of-real-autopilots): 224 ArduCopter and 800 PX4 copter flights, searched, shrunk, repeated and bounded without help. Three cases published, each reproduced. | Results for short GPS replays are withheld until they're understood. |
| 2 | Failure discovery, fixed-wing | PARTIAL | An [ArduPlane hunt](hunting.md#fixed-wing-hunts-not-finished) was started and stopped partway. | **Not finished, because nobody has run it to the end.** The ArduPlane hunt is incomplete and the PX4 plane hunt never started. They need a computer left running for a few hours, nothing else. |
| 3 | 1,000,000-run campaign | DONE | [campaign.md](campaign.md): 1,000,000 navigation-only runs, 17.57 processor hours on one laptop. 400 runs, 300 of them failures, were flown again independently and all agreed. | |
| 4 | Referee | PARTIAL | Truth stays out of the filter's process. Committed seeds, sandbox and disclosure: [rounds.md](rounds.md). Hostile entries are tested in real containers in CI. [Threat model](threat-model.md), with a test showing that practice scores *can* be faked. [Metrics](metrics.md). | [Round 0](rounds/2026-12-round-0/README.md), a trial with our own filters, is committed, with one of four entries flown. **Not finished, because nobody has run the rest.** It needs Docker and about an hour. **A round that means something needs outside entries and an operator who didn't write any of them.** NIS can't be measured: a filter doesn't report what it would need. |
| 5 | Compare releases | DONE | [release-gate.md](release-gate.md): new and fixed failures, uncertainty, detection, error, saved replays, a GitHub Action. Real examples: a filter change that fixed 12 flights and broke 20, and [four autopilot upgrades](data/release-comparisons.txt) that changed no verdict. | |
| 6 | Reports and benchmark | DONE | [Campaign report](campaign/report.html), [benchmark](benchmark.md) with autopilot flights and navigation-only runs kept apart, and [24 published cases](cases) that anyone can fly again. | The [scoreboard](scoreboard.html) holds practice results only, until a ranked round is held (goal 4). |
| 7 | Hosted product | PARTIAL | [hosting.md](hosting.md): queue, storage, team page, access tokens, retention, same scoring code. Tests kill a worker mid-job and compare hosted with local results, on real Docker. | Nobody is running it. **Needs:** a Linux server someone pays for and runs, and an outside security review. |
| 8 | Reality check | PARTIAL | [reality-check.md](reality-check.md): one real PX4 log. It shares one failure pattern with the simulator, and real drift is far larger than the default simulation's. | That log is a boat's. **Needs:** real aircraft logs, and permission to download them (one public set has been found), and logs of real spoofing, which we don't have. The protocol is written. |
| 9 | Finding and fix | PARTIAL | One candidate in a pinned autopilot, repeated on two releases, 8 routes and 3 wind speeds against clean controls. It is being kept private. An earlier version of this page said its cause was known. **That was wrong:** a test change to the suspected code made only a small difference. | **Needs:** the project owner's decision on reporting it, then the maintainers. There is no fix. Nothing is claimed as new, reported or fixed. |
| 10 | Outside adoption | BLOCKED | [for-drone-teams.md](for-drone-teams.md), [CONTRIBUTING.md](../CONTRIBUTING.md), forms for results and reproductions | Real people. The [record](adoption.md) stands at 0 teams, 0 reproductions, 0 fixes. |

## A correction

Until today our autopilot analysis held ArduPilot's last position after it stopped reporting one, so a copter landing safely after losing GPS looked 80 m wrong in height.
Earlier autopilot results for GPS loss are withdrawn, including this page's former statement that a PX4 copter was unsafe on 8 of 8 routes. It
now shows what happens: the copter says it has no position after about 5 s, and lands. [Details](autopilots.md#when-the-autopilot-says-its-lost).

## Tests

- **On an Apple M5, everything switched on:** all 238 tests passed on 28 December 2026, including hostile entries in real Docker containers and real ArduPilot and PX4 flights.
  `DEADRECKON_SITL=1 DEADRECKON_DOCKER=1 pytest`; one of them ran separately, because it needs `DEADRECKON_PX4_BUILD`.
- **In CI, [run at `35a9c95`](https://github.com/Wavighna/deadreckon/actions/runs/52457430137):** every job passed on Linux (x86 and Arm), Windows and macOS, including ArduPilot flights.
  At [`6fb0d1e`](https://github.com/Wavighna/deadreckon/actions/runs/52489339384), the last code change, every job that ran passed. That run is marked failed because GitHub had no free Mac for one of them.
- After that last change, the hunting, ArduPilot, PX4 and release-gate tests were run again on the M5: 57 passed, 3 skipped. The full set wasn't.
- Tests that need Docker or a simulator are skipped by default.
