# Deadreckon practice benchmark

Both experiments used public seeds. They measure simulated behavior under specific conditions. There are no independently ranked entries.

## Full autopilot simulations · {FLIGHTS} flights

Eight builds each flew five routes three times under eight conditions. A route counts as unsafe if a majority of repeats exceeded 50 m horizontal or 20 m vertical error for a full second during the 150 s test window. Each cell counts routes. Distances are medians of the larger peak axis error among representative unsafe runs. Position loss times are medians among representative runs that lost position.

{AUTOPILOTS}

Position loss can prevent error measurement. A zero breach count does not guarantee continued navigation. The simulators use different dynamics and sensor models. Compare releases of the same vehicle and stack. Five routes provide limited evidence about performance elsewhere.

[Release changes, split votes and verification](sitl-releases.md) · [Original recordings and representative replays](data/sitl-releases.zip) · [Mission differences](autopilots.md)

## Navigation only · {RUNS} runs

Each of {SEEDS} route seeds contributed one control and four fault runs, giving {FAULTS} fault runs. Across the whole simulation window, {BREACHES} runs breached the horizontal limit for one second. This includes {CONTROLS} controls across both nominal and degraded IMU settings.

{AUDIT}

{REFERENCES}

Overconfident breaches require the reported 95% horizontal radius to stay below 50 m while the actual error stays above 50 m for a full second. The denominator is all fault runs for that filter. The last column excludes degraded IMUs. The sample mixes differ across filters, so these rates do not establish a ranking. See the [two-axis audit](axis-audit.md) for a separate assessment of altitude on the initial subset.

### Method and resources

- The campaign ran in {BLOCKS} blocks of 125 on {MACHINES}.
- Recorded worker CPU time was {CPU} hours. Saved sessions recorded {WALL} active wall hours, excluding the pause between sessions. Failed block attempts recorded by the runner totaled {ERRORS}. These figures exclude the separate scalar verification.
- The run used local hardware with no metered cloud job. Electricity and hardware costs were not measured.
- Parentheses show 95% intervals estimated by resampling entire blocks, with Wilson bounds at the extremes. The simulation mix is a test design, not a real-world prevalence estimate.

[Machine-readable campaign summary](data/million-summary.json) · [Campaign methodology](campaign.md) · [Verification status](status.md)

The result fingerprint excludes timing and orders blocks by ID.

```
{FINGERPRINT}
```

### Reproduce

Download [the practice ledger and checksum](https://github.com/Wavighna/deadreckon/releases/tag/practice-deadreckon-1). The archive contains the manifest, 8,000 checksummed blocks and the aggregate summary. Run the following from the checkout to compare the ledger against the published fingerprint without installing the simulator.

```sh
shasum -a 256 -c million-records.sha256
python3 -m zipfile -e million-records.zip .
python3 -I -S tools/check_campaign.py million --summary docs/data/million-summary.json
```

These checks verify recorded counts and consistency. They do not prove independent execution or authenticate the operator.

Run `python examples/benchmark.py` from an installed checkout to regenerate this page from the archived evidence. Run `python examples/check_sitl_releases.py --check` to check the autopilot comparison arithmetic. To repeat the entire navigation simulation, use a separate checkout of revision `7fca21f` with the pinned environment above.

```sh
deadreckon campaign run --name deadreckon-1 --runs 1000000 --workers 5 --out big
deadreckon campaign verify --out big --failures 300 --safe 100 --workers 4
deadreckon campaign report --out big
```
