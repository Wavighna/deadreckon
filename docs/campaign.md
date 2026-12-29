# A million runs

**1,000,000 navigation-only runs, finished on 28 December 2026. None is an autopilot flight.** Each run is one reference filter, on one simulated flight, with one
set of faults. Complete autopilot flights are counted separately, in the [benchmark](benchmark.md).

[Open the full report](campaign/report.html) (download it first; GitHub doesn't render HTML).

## What it found

"Unsafe" means the filter was over 50 m wrong across for a full second.

| | `monitored_ekf` | `loose_ekf` | `dead_reckoning` (never uses GPS) |
|---|---|---|---|
| Runs | 500,000 | 400,000 | 100,000 |
| Unsafe with nothing wrong | 0.08% | 0 of 68,500 | 99.98% |
| Unsafe with nothing wrong but an IMU worse than its datasheet | 68.9% | 20.0% | 100% |
| Unsafe with a fault | 77.4% | 54.8% | 99.99% |

- **The filter with the extra GPS check fails more often.** `monitored_ekf` refuses GPS that disagrees with its IMU. Once the IMU is worse than expected, it refuses good GPS too.
- **Small lies can be worse than big ones.** Of flights that were safe without the fault, `monitored_ekf` went unsafe on 98% with a jump of 5 to 10 m and on 76% with one of 10 to 18 m.
  So we give no "safe up to" figure for jumps.
- **IMU faults do have a threshold.** With a gyro bias under about 2 deg/h, 13 of 4,588 flights failed. Over about 110 deg/h, 99% or more did.

**Don't read the percentages as how often aircraft fail.** We chose the mix of faults, from mild to extreme, to find where these filters break. They
are simple reference filters, not products. The simulated IMU is also [far better than a small drone's](reality-check.md).

## How it was run

- 8,000 blocks. Each has 25 seeds, and flies each seed clean and with 4 sets of faults: 200,000 clean controls and 800,000 faulted runs, over 200,000 different flights.
- 60% of fault sets have one fault, 30% two and 10% three. The exact ranges and odds were fixed before the first run: [settings](campaign/settings.json).
- Each block uses one filter: 5 in 10 blocks `monitored_ekf`, 4 `loose_ekf`, 1 `dead_reckoning`.
- 95% intervals resample whole blocks, because runs that share a flight aren't independent.

| Cost | |
|---|---|
| Computer | One laptop: Apple M5, 10 cores (8 used), 16 GB, macOS, Python 3.13.16, NumPy 2.5.5 |
| Time flying | 2.51 hours, in two sessions. It was stopped at 553,750 runs and picked up from there |
| Processor time | 17.57 hours, or 0.063 s a run |
| Money | None spent. Electricity wasn't measured |

Autopilot simulations shared the computer for about ten minutes of the first session, so a repeat may be a little faster.

## Was it right?

The campaign flies many runs at once, using fast versions of the filters. Afterwards 300 failures and 100 safe runs, picked at random, were flown again one at a time, with the
ordinary filter sealed in its own process. **All 400 agreed**, to within 0.5 m or 0.1%, and the 300 recorded measurement hashes all matched. [Every replay](campaign/replayed.json).

This checks the fast code against the slow code. Both use the same simulator, so it can't show that the simulator is like the real world.

## Check it yourself

One failure, in under a minute: the [20 case files](cases/campaign) each hold one real failure from this campaign.

```
pip install git+https://github.com/Wavighna/deadreckon.git
deadreckon reproduce docs/cases/campaign/loose_ekf-gyro_bias.json
```

All of it:

```
deadreckon campaign run --out mine --runs 1000000
deadreckon campaign verify --out mine --failures 300 --safe 100
deadreckon campaign report --out mine
```

To match exactly, use commit `a0390ee`, whose code hash is `8d63e6ac…`. The runs' raw file is 61 MB, so it isn't in the repository; its SHA-256 is
`98c68f387056e1bb8ad149d6d59608e3ead437f8987efdf40e1bd2c49e911685`, and [summary.json](campaign/summary.json) has every number used here.
