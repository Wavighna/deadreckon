# Checking a published practice result

`deadreckon verify` flies a published `bench --json` report again on your computer and compares the
result:

```
deadreckon verify results/slow_drift_0-99.json
```

It accepts several files. A flight that appears in more than one is flown once.

## What is checked

| Item | Agrees when |
|---|---|
| `replay_sha256`, one per seed | identical |
| `sim_version`, `weights_version` | identical |
| `score` | within 0.001 points |
| `cep50`, `cep90` in each phase | within 0.001 m or 0.001% |
| `anees` in each phase | within 0.0001 or 0.001% |
| `outside_95` in each phase | within 0.0001 |

The hash covers every measurement the estimator received, and those are generated from the seed, so
it also ties the result to its seeds. The tolerances allow for floating-point differences between
computers. They are engineering choices, not measured limits.

If either version differs from the installed one, that is reported as a difference and nothing is
flown: numbers from different versions are never compared. Install the matching version to check it.

Fields that do not affect the score, such as `diagnostics`, are optional. They are **not checked**,
and the output says so when they are present.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | every report matches |
| 1 | the audit could not be done: unreadable report, estimator that is not built in, too many flights |
| 2 | at least one item differs; each is listed with both values |

As with other commands, mistyped command-line options also exit with 2, with a usage message.

## Limits

- Only the built-in estimators (`dead_reckoning`, `loose_ekf`, `monitored_ekf`) can be checked.
  Report files are untrusted: a file that names any other estimator is refused before anything is
  flown, and nothing in a report is ever imported, executed or opened as a URL.
- A file may be up to 16 MiB. One command flies at most 300 flights, enough for three estimators over
  100 seeds. Raise that with `--max-flights`; memory use grows with the number of seeds in a report.
- `--workers` sets the number of parallel processes.
- A match means that the installed version produces the same numbers. It does not show who published
  the report, or that the simulator is realistic. Ranked results have [their own check](rounds.md).
- Sensor values are rounded before hashing, but a rare hash mismatch between different processors is
  still possible. If only the hash of a few seeds differs, try another computer before concluding
  that a report is wrong.
