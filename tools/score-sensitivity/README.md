# Score sensitivity

How the six published Deadreckon practice scores change when the weights in the score formula change.

The inputs are the archived reports at commit `6586c0a63dbc9de1da2c0958c5058ec7946d4caa`, read offline. Everything
here is arithmetic on published simulator numbers. It says nothing about real aircraft or safety.

## Results

**Official weights.** All six totals are reproduced to within 1e-9 points before anything else is computed.

| Condition | dead_reckoning | loose_ekf | monitored_ekf |
|---|---|---|---|
| open_sky | 33.311740 | 97.108155 | 97.108155 |
| slow_drift | 33.311740 | 32.798537 | 34.940270 |

**Other weights: exploratory, not a ranking.** The grid has 9,405 weightings. 2,835 of them keep accuracy, honesty and
all three phases. The rest set at least one of these to zero.

| Condition | Order | Weightings | Keeping every component |
|---|---|---|---|
| open_sky | loose_ekf = monitored_ekf > dead_reckoning (official) | 8,895 | 2,835 |
| open_sky | dead_reckoning > loose_ekf = monitored_ekf | 510 | 0 |
| slow_drift | monitored_ekf > loose_ekf > dead_reckoning | 4,221 | 1,620 |
| slow_drift | dead_reckoning > monitored_ekf > loose_ekf | 4,140 | 1,095 |
| slow_drift | monitored_ekf > dead_reckoning > loose_ekf (official) | 549 | 120 |
| slow_drift | loose_ekf = monitored_ekf > dead_reckoning | 495 | 0 |

- **Reversals.** Every reversal involves dead_reckoning. No weights of this form put loose_ekf ahead of monitored_ekf.
- **Ties.** In open_sky the two EKFs have identical inputs, so they always tie. In slow_drift they tie only when the
  clean phase is the only one counted.
- **Small changes matter in slow_drift.** With the other weights official, these values swap a pair:

  | Weight | Official | dead_reckoning / loose_ekf | dead_reckoning / monitored_ekf |
  |---|---|---|---|
  | Accuracy exponent | 0.4 | 0.406193 | 0.381445 |
  | Half-score distance (m) | 50 | 47.734044 | 58.321076 |
  | Overconfidence penalty | 0.6 | 0.473946 | 0.885585 |
  | Clean phase | 1 | 1.034738 | 0.889766 |
  | Drift phase | 1 | 0.937918 | 1.210780 |
  | Release phase | 1 | 0.926894 | 1.300544 |

  The overcaution penalty changes nothing in slow_drift, because every ANEES there is above 3.
- **Rounding.** With one decimal, unequal slow_drift totals print the same at 18 weightings for dead_reckoning and
  loose_ekf, 9 for dead_reckoning and monitored_ekf, and 315 for the two EKFs. With two decimals the counts are 3, 0
  and 33. Working from the project README's rounded inputs keeps both official orders, but changes who is ahead at 3, 6
  and 0 slow_drift weightings, and at 170 in open_sky for dead_reckoning against either EKF.

## Files

| File | Purpose |
|---|---|
| `sensitivity.py` | Command-line tool |
| `template.html` | Page layout. The tool needs it beside it when `--out` is used |
| `test_sensitivity.py` | Tests that recompute every result with their own 40-digit arithmetic. About 20 seconds |
| `out/report.html` | The page. One file, no network; open it in a browser |
| `out/report.json` | Every result, with definitions and labels |
| `out/grid.csv` | One row per weighting |

The files in `out/` are generated. Only the first three are needed to make them again.

## Commands

Needs Python 3.9 or later and, for `--repo`, Git. There is nothing to install. `/path/to/deadreckon` is any clone that
contains the commit; its working tree is ignored and nothing in it is written.

```bash
python3 -I -S -B sensitivity.py --repo /path/to/deadreckon
```

```bash
python3 -I -S -B sensitivity.py --repo /path/to/deadreckon --out /path/outside/checkout/out
```

```bash
python3 -I -S -B test_sensitivity.py --repo /path/to/deadreckon
```

Without Git, use `--dir /path/to/folder` in place of `--repo`. The folder must hold `deadreckon/score/weights.yaml`,
`results/open_sky_0-99.json` and `results/slow_drift_0-99.json` from that commit.

Exit codes: 0 success; 1 invalid input or cannot run; 2 official totals not reproduced, or a usage error. Validation errors occur before output is written. Files are replaced individually. The tool refuses to write inside its source.

## Definitions

- **Score.** For each phase, accuracy = 1 / (1 + CEP90 / half-score distance), and honesty = exp(-k · |ln(ANEES / 3)|),
  where k is the overconfidence penalty above 3 and the overcaution penalty otherwise. The total is 100 times the
  weighted mean over phases of accuracy^a · honesty^(1-a).
- **Grid.** Accuracy exponent 0 to 1 in steps of 0.1; half-score distance 12.5, 25, 50, 100, 200; overconfidence
  penalty 0.3, 0.6, 1.2; overcaution penalty 0.1, 0.2, 0.4; phase weights 0, 1 or 2 each, with proportional sets
  counted once (19 sets).
- **Tie.** Two totals within 1e-9 points.
- **Reversal.** A pair is strictly in the opposite order from the official one.
- **Flags in `grid.csv`.** The sum of 1 (a gap is hidden at two decimals), 2 (hidden at one decimal) and 4 (the rounded
  inputs change who is ahead).

## Unsupported comparisons

Of the 15 pairs of reports, 9 cross conditions and are labeled unsupported. One is indistinguishable: the two EKFs in
open_sky. The other 5 are arithmetic only: the order is a fact about these numbers, but no per-flight spread is
published, so nobody can tell from them whether a gap is meaningful.

Also unsupported: comparing totals between weightings, reading a share of the grid as a probability, and calling an
exploratory order a rank.

## Limits

- CEP90 and ANEES are taken as published. They cannot be recomputed from the archived files.
- The grid is a choice, and it sets every count above. Another grid would give other counts.
- Only the weights move. The metric definitions and the value 3 for ANEES stay fixed.
- There are six reports, all from the same 100 public seeds.
- Crossovers are searched only along lines that move one weight from its official value.
