# Deadreckon practice benchmark

Both experiments used public seeds. They measure simulated behavior under specific conditions. There are no independently ranked entries.

## Full autopilot simulations · {FLIGHTS} flights

Eight builds each flew five routes three times under eight conditions. A route counts as unsafe if a majority of repeats exceeded 50 m horizontal or 20 m vertical error for a full second during the 150 s test window. Each cell counts routes. Distances are medians of the larger peak axis error among representative unsafe runs. Position loss times are medians among representative runs that lost position within the 150 s window. Later losses are counted separately.

{AUTOPILOTS}

Position loss can prevent error measurement. A zero breach count does not guarantee continued navigation. The simulators use different dynamics and sensor models. Even within one stack, starting positions can differ. The [archived evidence review](../tools/paired-evidence/README.md) flags all 40 PX4 plane pairs under its position criteria. Treat those counts as descriptive. Five routes provide limited evidence about performance elsewhere.

[Compact flight records](data/benchmark-autopilots.json) · [Paired comparison output](data/release-comparisons.txt) · [Release changes, split votes and verification](sitl-releases.md) · [Original recordings and representative replays](data/sitl-releases.zip) · [Mission differences](autopilots.md)

## Navigation only · {RUNS} runs

Each of {SEEDS} route seeds contributed one control and four fault runs, giving {FAULTS} fault runs. Across the whole simulation window, {BREACHES} runs breached the horizontal limit for one second. This includes {CONTROLS} controls across both nominal and degraded IMU settings.

{AUDIT}

{REFERENCES}

Overconfident breaches require the reported 95% horizontal radius to stay below 50 m while the actual error stays above 50 m for a full second. The denominator is all fault runs for that filter. The last column excludes degraded IMUs. The sample mixes differ across filters, so these rates do not establish a ranking. See the [two-axis audit](axis-audit.md) for a separate assessment of altitude on the initial subset.

### Method and resources

- The campaign ran in {BLOCKS} blocks of 125 on {MACHINES}.
- Recorded worker CPU time was {CPU} hours. Saved sessions recorded {WALL} active wall hours. This is a lower bound. The session checkpoints cover 7,994 of 8,000 blocks after an interruption. All 8,000 are in the ledger and contribute to CPU time. The pause between sessions is excluded. Failed block attempts recorded by the runner totaled {ERRORS}. These figures exclude the separate scalar verification.
- The run used local hardware with no metered cloud job. Electricity and hardware costs were not measured.
- Parentheses show 95% intervals estimated by resampling entire blocks, with Wilson bounds at the extremes. The simulation mix is a test design, not a real-world prevalence estimate.

[Machine-readable campaign summary](data/million-summary.json) · [Campaign methodology](campaign.md) · [Verification status](status.md)

[Open the offline atlas](https://github.com/Wavighna/deadreckon/releases/download/practice-deadreckon-1/atlas.html) · [Rebuild it and repeat a case](../tools/atlas/README.md)

The ledger contains 1,000,000 executions and 995,550 distinct measurement hashes. Within blocks, 178 additional scenario slots repeated another slot's inputs across all 25 seeds. The 4,450 repeats remain in the execution counts. A configured fault can leave the measurements unchanged.

The result fingerprint excludes timing and orders blocks by ID.

```
{FINGERPRINT}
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
