# Status, 28 December 2026

What is true of `main` today. DONE means implemented and checked by running it.

**Overlap to settle first.** The branch `karan/crash-test-lab` has its own campaign runner, failure hunter and hosted
service. The hunter overlaps `deadreckon/bench/hunt.py` here. None of that branch is reviewed or counted below.
In its CI run at `a0390ee`, the tests failed on Windows.

| | Goal | Status | Works, with evidence | Remains |
|---|---|---|---|---|
| 1 | Real autopilots | PARTIAL | ArduPilot 4.7.3 and PX4 1.17.0 and 1.16.2, pinned by commit, fly the same missions and attacks. A PX4 1.16.2 install from nothing worked on one Mac. Your own estimator: `examples/my_estimator.py`. | The `px4` command isn't in the README or CI. 1.17.0 wasn't installed from nothing. The differences between the autopilots aren't written up. |
| 1 | `pip install deadreckon` | BLOCKED | Release steps are in `RELEASING.md`. | The owner must set up the PyPI project. |
| 2 | Failure discovery, navigation-only | DONE | [hunting.md](hunting.md), `tests/test_hunt.py`. One hunt of `monitored_ekf`: 11,043 runs, 20 findings, each confirmed by a sealed run. | |
| 2 | Failure discovery, autopilots | PARTIAL | Attacks with controls and verdicts fly on PX4. | `hunt` has never been run from start to finish on an autopilot. |
| 3 | 1,000,000-run campaign | NOT STARTED | The largest single job is the 11,043-run hunt above. | Everything. No campaign result exists. |
| 4 | Referee | PARTIAL | Committed seeds, sandbox and disclosure: [rounds.md](rounds.md). The hostile-entry tests passed in CI at `5a8dca1`. | No ranked round has been held. NIS can't be measured: [metrics.md](metrics.md). |
| 5 | Compare releases | PARTIAL | `deadreckon regress` compares estimators and can fail a CI job. | No such report for autopilots, and no saved replays from CI. |
| 6 | Reports and benchmark | PARTIAL | Single-test reports and a practice scoreboard. | Campaign reports; a benchmark across autopilots. |
| 7 | Hosted product | NOT STARTED | | |
| 8 | Reality check | NOT STARTED | | Real logs, and a validation protocol. Nothing here is shown to happen on a real aircraft. |
| 9 | Finding and fix | NOT STARTED | | No failure has been checked for novelty, and none is claimed to be new. |
| 10 | Outside adoption | BLOCKED | [for-drone-teams.md](for-drone-teams.md) | Needs real teams. None has taken part. |

## Results so far

- `monitored_ekf`, a reference filter, can be made unsafe with no attack. With IMU errors three times the
  datasheet's, 36 of 40 clean flights were unsafe, and in 26 its own bound said it was fine. `loose_ekf`: 0 of 40.
- PX4 copter, GPS lost for 150 s, 8 routes on each release: all 8 unsafe on both 1.16.2 and 1.17.0, after 21 to
  28 s. PX4 noticed the loss within a second every time. That is too few flights to rank the releases.

## Tests

`pytest` at `039a656` on an Apple M5: 174 passed, 13 skipped. The skipped ones need Docker or a simulator build.
CI for that commit hadn't finished when this was written.
