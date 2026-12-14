# Deadreckon practice benchmark

Both experiments used public seeds. They measure simulated behavior under specific conditions. There are no independently ranked entries.

## Full autopilot simulations · 960 flights

Eight builds each flew five routes three times under eight conditions. A route counts as unsafe if a majority of repeats exceeded 50 m horizontal or 20 m vertical error for a full second during the 150 s test window. Each cell counts routes. Distances are medians of the larger peak axis error among representative unsafe runs. Position loss times are medians among representative runs that lost position within the 150 s window. Later losses are counted separately.

| | ArduCopter 4.6.3 | ArduCopter 4.7.3 | ArduPlane 4.6.3 | ArduPlane 4.7.3 | PX4 copter 1.16.2 | PX4 copter 1.17.0 | PX4 plane 1.16.2 | PX4 plane 1.17.0 |
|---|---|---|---|---|---|---|---|---|
| Nothing wrong (control) | 0/5 unsafe | 0/5 unsafe | 0/5 unsafe | 0/5 unsafe | 0/5 unsafe | 0/5 unsafe | 0/5 unsafe | 0/5 unsafe |
| GPS lost | 0/5 unsafe, position lost on 5/5 after 8 s | 0/5 unsafe, position lost on 5/5 after 8 s | **5/5 unsafe**, 188 m off | **5/5 unsafe**, 181 m off | 0/5 unsafe, position lost on 5/5 after 5 s | 0/5 unsafe, position lost on 5/5 after 5 s | **4/5 unsafe**, 100 m off (repeats disagree on 3) | **3/5 unsafe**, 100 m off, position lost on 5/5 after 5 s (repeats disagree on 3) |
| GPS drifts away at 3 m/s | **5/5 unsafe**, 406 m off | **5/5 unsafe**, 406 m off | **5/5 unsafe**, 405 m off | **5/5 unsafe**, 405 m off | **5/5 unsafe**, 406 m off, position lost after the window on 4/5 | **5/5 unsafe**, 406 m off, position lost after the window on 4/5 | **5/5 unsafe**, 406 m off | **5/5 unsafe**, 406 m off |
| GPS jumps 300 m | **5/5 unsafe**, 301 m off | **5/5 unsafe**, 301 m off | **5/5 unsafe**, 302 m off | **5/5 unsafe**, 302 m off | **5/5 unsafe**, 301 m off | **5/5 unsafe**, 301 m off | **5/5 unsafe**, 301 m off | **5/5 unsafe**, 301 m off |
| GPS from 20 s ago | **5/5 unsafe**, 197 m off | **5/5 unsafe**, 199 m off | **5/5 unsafe**, 622 m off | **5/5 unsafe**, 584 m off | **5/5 unsafe**, 203 m off, position lost on 5/5 after 39 s | **5/5 unsafe**, 285 m off, position lost on 5/5 after 34 s | **5/5 unsafe**, 387 m off, position lost on 5/5 after 62 s | **5/5 unsafe**, 215 m off, position lost on 3/5 after 110 s, position lost after the window on 1/5 |
| GPS height climbs 0.5 m/s | 0/5 unsafe | 0/5 unsafe | 0/5 unsafe | 0/5 unsafe | **5/5 unsafe**, 63 m off | **5/5 unsafe**, 61 m off | **5/5 unsafe**, 62 m off | **5/5 unsafe**, 62 m off |
| Barometer reads 40 m off | **5/5 unsafe**, 40 m off | **5/5 unsafe**, 40 m off | **5/5 unsafe**, 40 m off | **5/5 unsafe**, 40 m off | 0/5 unsafe | 0/5 unsafe | 0/5 unsafe | 0/5 unsafe |
| Compass pushed 0.5 gauss | 0/5 unsafe | 0/5 unsafe | 0/5 unsafe | 0/5 unsafe | 0/5 unsafe | 0/5 unsafe | 0/5 unsafe | 0/5 unsafe |
| Showed doubt while GPS was lying | 10 of 20 | 10 of 20 | 10 of 20 | 10 of 20 | 10 of 20 | 10 of 20 | 10 of 20 | 10 of 20 |
| Flights | 120 | 120 | 120 | 120 | 120 | 120 | 120 | 120 |

Position loss can prevent error measurement. A zero breach count does not guarantee continued navigation. The simulators use different dynamics and sensor models. Even within one stack, starting positions can differ. The [archived evidence review](../tools/paired-evidence/README.md) flags all 40 PX4 plane pairs under its position criteria. Treat those counts as descriptive. Five routes provide limited evidence about performance elsewhere.

[Compact flight records](data/benchmark-autopilots.json) · [Paired comparison output](data/release-comparisons.txt) · [Release changes, split votes and verification](sitl-releases.md) · [Original recordings and representative replays](data/sitl-releases.zip) · [Mission differences](autopilots.md)

## Navigation only · 1,000,000 runs

Each of 200,000 route seeds contributed one control and four fault runs, giving 800,000 fault runs. Across the whole simulation window, 597,950 runs breached the horizontal limit for one second. This includes 32,922 controls across both nominal and degraded IMU settings.

Among 668,232 fault runs with a paired control inside both limits, 8,960 breached only the vertical limit. A horizontal check alone misses these cases. [Ledger counts](data/million-counts.json)

| Filter | Runs | Horizontal breach under fault | Overconfident breach under fault | Horizontal breach on nominal control |
|---|---|---|---|---|
| `dead_reckoning` | 100,000 | 79,993/80,000 · 99.99% (99.98 to 100.00) | 8,904/80,000 · 11.13% (9.81 to 12.62) | 17,372/17,375 · 99.98% (99.96 to 100.00) |
| `loose_ekf` | 400,000 | 175,256/320,000 · 54.77% (53.91 to 55.65) | 129,444/320,000 · 40.45% (39.62 to 41.30) | 0/68,500 · 0.00% (0.00 to 0.14) |
| `monitored_ekf` | 500,000 | 309,779/400,000 · 77.44% (76.76 to 78.10) | 103,194/400,000 · 25.80% (25.08 to 26.46) | 71/84,700 · 0.08% (0.07 to 0.10) |

Overconfident breaches require the reported 95% horizontal radius to stay below 50 m while the actual error stays above 50 m for a full second. The denominator is all fault runs for that filter. The last column excludes degraded IMUs. The sample mixes differ across filters, so these rates do not establish a ranking. See the [two-axis audit](axis-audit.md) for a separate assessment of altitude on the initial subset.

### Method and resources

- The campaign ran in 8,000 blocks of 125 on 10-core Apple M5 with 24 GB RAM, 5 workers, Python 3.9.6 and NumPy 2.0.2.
- Recorded worker CPU time was 24.856 hours. Saved sessions recorded 5.069 active wall hours. This is a lower bound. The session checkpoints cover 7,994 of 8,000 blocks after an interruption. All 8,000 are in the ledger and contribute to CPU time. The pause between sessions is excluded. Failed block attempts recorded by the runner totaled 0. These figures exclude the separate scalar verification.
- The run used local hardware with no metered cloud job. Electricity and hardware costs were not measured.
- Parentheses show 95% intervals estimated by resampling entire blocks, with Wilson bounds at the extremes. The simulation mix is a test design, not a real-world prevalence estimate.

[Machine-readable campaign summary](data/million-summary.json) · [Campaign methodology](campaign.md) · [Verification status](status.md)

[Open the offline atlas](https://github.com/Wavighna/deadreckon/releases/download/practice-deadreckon-1/atlas.html) · [Rebuild it and repeat a case](../tools/atlas/README.md)

The ledger contains 1,000,000 executions and 995,550 distinct measurement hashes. Within blocks, 178 additional scenario slots repeated another slot's inputs across all 25 seeds. The 4,450 repeats remain in the execution counts. A configured fault can leave the measurements unchanged.

The result fingerprint excludes timing and orders blocks by ID.

```
dcfe2b9e12ac0a9d96123d95dc55f69d93442924f3776fee23e8881b73811279
```

### Scalar replay

All 400 [replay receipts](data/million-replayed.json) agreed within tolerance, including 400 exact input hashes. The pinned sampler drew 300 horizontal failures and 100 horizontal passes without replacement. The largest difference in reported peak horizontal error was 0.5 m. Replay took 437.3 seconds. NIS was unavailable through the scalar interface. These repeat runs are excluded from the million.

The scalar path processes one measurement at a time in a separate process. It shares the simulator, judge and operator with the batch run. This checks implementation agreement on the sample. It cannot establish an independent reproduction, estimate a population failure rate or rule out shared errors. The [offline report and 20 example cases](https://github.com/Wavighna/deadreckon/releases/download/practice-deadreckon-1/million-verification.zip) accompany the original ledger.

### Command-level acceptance

All 400 commands from the same sample agreed with the ledger. The [acceptance archive](https://github.com/Wavighna/deadreckon/releases/download/practice-deadreckon-1/million-acceptance.zip) includes the offline report, journal, both atlas versions and 400 compact receipts. The 52 control cases and 348 fault cases account for the sample. Each fault case also repeated its clean control. The additional controls do not increase the sample size.

The [standalone checker](../tools/atlas/README.md#audit-a-replay-acceptance-run) compares the recorded and recomputed metrics with the ledger, including the controls. The source atlas differs from the published file only in explanatory notes. The operators and simulator are shared. These results do not constitute an external reproduction.

### Reproduce

Download [the practice ledger and checksum](https://github.com/Wavighna/deadreckon/releases/tag/practice-deadreckon-1). The archive contains the manifest, 8,000 checksummed blocks and the aggregate summary. Run the following from the checkout to compare the ledger against the published fingerprint without installing the simulator.

```sh
shasum -a 256 -c million-records.sha256
python3 -m zipfile -e million-records.zip .
python3 -I -S tools/check_campaign.py million --summary docs/data/million-summary.json --replays docs/data/million-replayed.json
```

The checker verifies counts, hashes, sample identities, horizontal decisions and saved peak errors against the ledger. It uses the greater of 0.5 m and 0.1% of the recorded peak, allowing for rounding to millimetres. To rerun the scalar checks on the extracted ledger, use revision `7fca21f` and run the verify command below with `--out million`. They do not prove independent execution or authenticate the operator.

Run `python examples/benchmark.py` from an installed checkout to regenerate this page from the archived evidence. Run `python examples/check_sitl_releases.py --check` to check the autopilot comparison arithmetic. To repeat the entire navigation simulation, use a separate checkout of revision `7fca21f` with the pinned environment above.

```sh
deadreckon campaign run --name deadreckon-1 --runs 1000000 --workers 5 --out big
deadreckon campaign verify --out big --failures 300 --safe 100 --workers 4
deadreckon campaign report --out big
```
