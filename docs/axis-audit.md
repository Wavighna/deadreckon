# Where horizontal checks miss altitude failures

In a fixed snapshot of **650,000 navigation-only simulations**, 434,488 fault runs had a paired control that stayed within both limits. **5,998 of those runs failed only the vertical check.** The horizontal check alone missed those failures.

These are the first 5,200 block IDs (0 through 5,199) of the ongoing `deadreckon-1` campaign. They include 130,000 controls and 520,000 fault runs. This interim snapshot excludes later blocks and all autopilot flights. It is a descriptive analysis of a synthetic mix. It does not estimate real flight risk.

## A case you can repeat

The monitored EKF on seed `deadreckon-1/0/9` had a peak vertical error of 4.69 m on its control. With simulated drift, its vertical error reached 33.06 m. The sustained breach began at 158.4 s, while the peak horizontal error over the whole run was 26.76 m. The original horizontal-only report labeled this flight safe. The revised report separates the two axes.

From the lab-evidence branch in a fresh virtual environment, run

```sh
python -m pip install . numpy==2.0.2
deadreckon campaign run --out one-block --name deadreckon-1 --runs 125 --workers 1
deadreckon campaign replay --out one-block --block 0 --slot 3 --index 9 --save axis-replay
```

Open `axis-replay/report.html` or download the [example replay](axis-replay.html). Check the [export tolerances](campaign-export.md) and receipt hashes. This repeats one block and checks one selected pair using a separately executed scalar implementation. It is a same-team reproduction.

## Fault outcomes conditional on the control passing both limits

| Estimator | Both pass | Horizontal only failed | Vertical only failed | Both failed |
| --- | ---: | ---: | ---: | ---: |
| Loose EKF | 90,853 | 37,864 | 3,711 | 70,016 |
| Monitored EKF | 56,130 | 54,040 | 2,287 | 119,587 |

All 13,000 dead-reckoning controls breached at least one limit. There are no eligible pairs for that estimator. Each eligible route contributes four fault runs. Filters received different blocks, so these counts cannot rank them.

## Change from controls across all blocks

For each block, subtract the fraction of 25 controls failing either axis from the fraction of 100 fault runs failing either axis. This includes controls that failed. Average these paired differences within each filter. Approximate 95% intervals use the sample standard deviation of the block differences divided by the square root of the block count, times 1.96. They assume independent block draws, account for shared routes within a block and omit simulator model uncertainty.

| Estimator | Blocks | Difference in percentage points | Approximate 95% interval |
| --- | ---: | ---: | ---: |
| Loose EKF | 2,080 | +53.64 | +52.46 to +54.82 |
| Monitored EKF | 2,600 | +67.60 | +66.45 to +68.74 |
| Dead reckoning | 520 | 0.00 | No variation. All controls and fault runs failed. |

## Check the counts

Use `python examples/axis_audit.py docs/data/axis-5200.csv` with the standard library. The [block table](data/axis-5200.csv) is derived from the ledger. It supports arithmetic checks only. The columns labeled paired count fault runs after filtering by the same route's control. The [campaign method](campaign.md) defines the limits and scenario draws.

To recompute from scratch on the lab-evidence branch, use fresh destinations and allow several hours. The original simulation revision was de4f7ea, Python 3.9.6, NumPy 2.0.2 on Apple M5. The extractor checks the campaign code fingerprint, ledger checksums and draw plan. Keep any later version with changed verdict code in a separate environment.

```sh
deadreckon campaign run --name deadreckon-1 --out snapshot --runs 650000 --workers 5
python examples/axis_audit.py fresh.csv --campaign snapshot --blocks 5200
python -c "from pathlib import Path
assert Path('fresh.csv').read_text() == Path('docs/data/axis-5200.csv').read_text()"
```
