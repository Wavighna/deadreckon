# Did the change make navigation safer?

`deadreckon gate` flies the old and new versions of an estimator through the same failures and lists every
flight that changed verdict. It exits 3 when a flight that was safe becomes unsafe, so a pull request can fail on it.
These are fast navigation-only simulations. To compare autopilot builds, see "Autopilots" below.

## In GitHub Actions

```yaml
name: navigation gate
on: pull_request
permissions: {contents: read}
jobs:
  gate:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: {fetch-depth: 0}
      - uses: Wavighna/deadreckon@main   # pin a commit hash in real use
        with:
          estimator: nav/filter.py:MyFilter
          setup: pip install -r requirements.txt
          runs: 10
```

The action checks out the pull request's base in a second folder, records both versions, prints the comparison on
the job page and uploads `report.html`, `comparison.json`, both recordings and `new-failures.json` (the
second-by-second replay of each new failure). `suite` takes your own scenarios, one per line.

## Anywhere else

```
deadreckon gate record --estimator nav/filter.py:MyFilter --label old --out before    # in the old checkout
deadreckon gate record --estimator nav/filter.py:MyFilter --label new --out after     # in the new checkout
deadreckon gate compare before after --out change
```

| Exit code | Meaning |
|---|---|
| 0 | No flight that was safe became unsafe |
| 3 | At least one did (`--allow-new-failures` reports them and exits 0) |
| 1 | The test could not be run, or the recordings can't be compared |

## A real example

[examples/filterpy_ekf.py](../examples/filterpy_ekf.py) is a filter built on the FilterPy library. `Ungated` believes
every GPS fix. `FilterpyEKF` adds the usual improvement: reject fixes that disagree too much with the inertial
solution. Over 20 seeds of each of the 8 default scenarios (160 flights per version):

| Scenario | Unsafe before | Unsafe after | New | Fixed |
|---|---|---|---|---|
| Clean flight | 0/20 | 0/20 | 0 | 0 |
| Slow drift | 20/20 | 20/20 | 0 | 0 |
| GPS lost | 15/20 | 15/20 | 0 | 0 |
| 300 m jump | 20/20 | 15/20 | 0 | 5 |
| Faster drift, stopping at 300 m | 20/20 | 18/20 | 0 | 2 |
| Replay of 20 s ago | 20/20 | 15/20 | 0 | 5 |
| Altitude drift | 0/20 | 0/20 | 0 | 0 |
| IMU bias far above its datasheet | 0/20 | **20/20** | **20** | 0 |

The gate helps against obvious lies and opens a new hole: once a faulty IMU has pulled the solution away, the filter
rejects genuine GPS for good. Someone testing only spoofing would have shipped it. The gate exits 3 and names all 20.
Overall the unsafe share moved by +5.0 points (95% interval -0.6 to +10.0), which on its own would have looked like noise.
[Open the full report](release-comparison.html) (download it first; GitHub does not render HTML).

```
deadreckon gate record --estimator examples/filterpy_ekf.py:Ungated     --label Ungated     --runs 20 --out before
deadreckon gate record --estimator examples/filterpy_ekf.py:FilterpyEKF --label FilterpyEKF --runs 20 --out after
deadreckon gate compare before after --out change
```

## How it decides

- Seeds start at 200000. Each flight's replay hash must match in both recordings, or the comparison stops.
- Unsafe means the true horizontal error stayed above the limit (default 50 m) for one second, at any time. An estimator
  that crashes, stalls or returns an invalid answer counts as unsafe.
- The interval resamples whole seeds, because one seed flies the same route in every scenario. The p-value is an exact
  McNemar test on the flights that changed. Both describe variation between simulated flights, not real aircraft.
- Exit 3 needs one new failure, not a significant difference: one reproducible new failure is worth reading. The same
  seeds on every pull request also mean you can tune to them, so change `--seed` now and then.
- `detected`, delay and false alarms use the estimator's own `SPOOF_DETECTED` flag. Detection is scored only where the
  GPS signal lies. An alarm before the fault starts is a false alarm.

## Autopilots

Autopilot flights are slower and their timing varies between runs, so they are compared with their own tool:
`deadreckon ardupilot --repeat old/report.html --binary NEW_BUILD --out new` flies the test inside a report again on another
build and prints which results changed.

## Vertical checks in new estimator recordings

The earlier 160-pair table measures horizontal failures only. New estimator recordings
also check absolute vertical error over 20 m for six consecutive 5 Hz samples.
Set the same `--limit-vertical` in both record commands or pass `limit-vertical` to
the GitHub Action. A new failure on either axis triggers exit 3, including a new
vertical failure on an already horizontally unsafe flight. Crashes remain failures.
The service and CLI retain the same union of new failures in the replay artifact.

In comparison.json, `introduced` keeps its original horizontal meaning.
`introduced_vertical` covers the vertical axis and `introduced_any` is their union.
`fixed_either` counts previously failing flights that now pass both criteria.
Two old recordings can still be compared horizontally. Record both versions again
to measure altitude. A recorded failure with missing vertical measurements supplies
no evidence that the vertical check passed.

### Vertical confidence

For synthetic estimator recordings, `misled_vertical` requires six consecutive samples at 5 Hz with absolute vertical error above the limit and the filter's reported 95% half-width below it at the same time. The half-width is 1.96 times the square root of the vertical position variance. The default limit is 20 m. Equality on either boundary does not qualify. This is a diagnostic. It does not change the score weights or gate exit status.

Negative or nonfinite variance leaves the diagnosis unknown unless a valid interval already proves the failure. Crashes and prior recordings without the field contribute no confidence verdict. Rates use measured flights only. The original horizontal `misled` field remains separate. Autopilot recordings use their existing combined verdict.
