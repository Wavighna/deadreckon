# Status, 28 December 2026

What is true of the branch `karan/crash-test-lab`, which is `main` plus the work below. DONE means built and checked by running it.
Everything here is simulation unless it says otherwise.

| | Goal | Status | Works, with evidence | Remains |
|---|---|---|---|---|
| 1 | Real autopilots | DONE | ArduPilot 4.7.3 and PX4 1.17.0 and 1.16.2, pinned, on the same missions and faults: [benchmark](benchmark.md). [What makes them hard to compare](autopilots.md). Both were installed from nothing and flown on a blank Linux machine by the `clean install` workflow. | |
| 1 | Connect your own filter | DONE | [my_estimator.py](../examples/my_estimator.py), and a third-party library: [filterpy_ekf.py](../examples/filterpy_ekf.py) | |
| 1 | `pip install deadreckon` | BLOCKED | The built package installs and runs in empty Python 3.9 and 3.13 containers; the workflow keeps the files and hashes. | The PyPI account owner must add a trusted publisher: [RELEASING.md](../RELEASING.md). Until then it doesn't work. |
| 2 | Failure discovery, navigation-only | DONE | [hunting.md](hunting.md), `tests/test_hunt.py`. One hunt of `monitored_ekf`: 11,043 runs, 20 findings, each confirmed by a sealed run. | |
| 2 | Failure discovery, autopilots | PARTIAL | Searching, shrinking and controls are built, and single flights work. | No hunt has been run from start to finish on an autopilot. |
| 3 | 1,000,000-run campaign | PARTIAL | **552,000 navigation-only runs are finished and saved.** The runner resumes after being stopped, which has now happened for real. | The other 448,000, the independent replay of a sample, and the published report. Paused because the computer went onto battery. |
| 4 | Referee | PARTIAL | Truth stays out of the filter's process. Committed seeds, sandbox and disclosure: [rounds.md](rounds.md). Hostile entries are tested in real containers in CI. [Threat model](threat-model.md), with a test showing that practice scores *can* be faked. [Metrics](metrics.md). | No public ranked round has been held. NIS can't be measured: a filter doesn't report what it would need. |
| 5 | Compare releases | DONE | [release-gate.md](release-gate.md): new and fixed failures, uncertainty, detection, error, saved replays, a GitHub Action. Real examples: a filter change that fixed 12 flights and broke 20, and [four autopilot upgrades](data/release-comparisons.txt) that changed no verdict. | |
| 6 | Reports and benchmark | PARTIAL | [benchmark.md](benchmark.md): 960 autopilot flights, all kept. [A published case](adoption.md#first-case-to-try) made on a Mac repeats exactly on Linux. Campaign reports are built and tested. | The reference-filter table and the campaign's own report wait for goal 3. The scoreboard holds practice results only. |
| 7 | Hosted product | PARTIAL | [hosting.md](hosting.md): queue, storage, team page, access tokens, retention, same scoring code. Tests kill a worker mid-job and compare hosted with local results, on real Docker. | Nobody is running it. No outside security review. |
| 8 | Reality check | PARTIAL | [reality-check.md](reality-check.md): one real PX4 log. It shares one failure pattern with the simulator, and real drift is far larger than the default simulation's. | That log is a boat's. Real aircraft logs and real spoofing logs haven't been compared; the protocol is written. |
| 9 | Finding and fix | PARTIAL | One candidate has been traced to its cause in a pinned autopilot. It is being checked privately. | Repeats across releases and wind, then a decision by the project owner. **Nothing is claimed as new, reported or fixed.** |
| 10 | Outside adoption | BLOCKED | [for-drone-teams.md](for-drone-teams.md), [CONTRIBUTING.md](../CONTRIBUTING.md), forms for results and reproductions | Real people. The [record](adoption.md) stands at 0 teams, 0 reproductions, 0 fixes. |

## A correction

Until today our autopilot analysis held ArduPilot's last position after it stopped reporting one, so a copter landing safely after losing GPS looked 80 m wrong in height.
Earlier autopilot results for GPS loss are withdrawn, including this page's former statement that a PX4 copter was unsafe on 8 of 8 routes. It
now shows what happens: the copter says it has no position after about 5 s, and lands. [Details](autopilots.md#when-the-autopilot-says-its-lost).

## Tests

- [CI at `a02463e`](https://github.com/Wavighna/deadreckon/actions/runs/52399627913): passed on Linux (x86 and Arm), Windows and one of two macOS versions. **The run as a whole is marked failed**:
  the macOS ArduPilot job used up its hour. It installed, flew, and repeated the published report before that; the last test step didn't finish. A second macOS
  job was cancelled.
- PX4 and ArduPilot flights ran on Linux in CI and on an Apple M5. Skipped by default: tests that need Docker or a simulator.
