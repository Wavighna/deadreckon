# Stepping through a release comparison

`deadreckon gate compare` says which flights changed verdict. The release explorer shows how: one HTML file, no network,
with both versions of a flight on one clock, the true error beside the 95% bound the estimator claimed, and filters for
horizontal and vertical regressions.

## Rebuild the published sample

From a checkout of the altitude-evaluation branch, install the project in a fresh virtual environment. The [sample archive](data/explorer-pairs.zip) contains 18 synthetic pairs from the Ungated and FilterpyEKF examples. Six seeds each cover open sky, a simulated altitude fault and a position jump. It also includes older recordings without vertical measurements.

```sh
python -m pip install .
python -m zipfile -e docs/data/explorer-pairs.zip pairs
deadreckon explore build pairs/traced/Ungated pairs/traced/FilterpyEKF --out sample.html
deadreckon explore build pairs/legacy/Ungated pairs/legacy/FilterpyEKF --out historical.html
```

Open sample.html in a browser. Set the Vertical filter to **New failure**. The three position jump pairs with seeds 200001, 200002 and 200005 should appear. The historical page should report vertical outcomes as unknown. Building a page reads saved data without executing estimator code. Its consistency checks cannot authenticate the person who made the recordings.

## Compare your own versions

Use trusted local estimators and a fresh output filename. The trace step executes the estimator.

```
deadreckon gate record --estimator nav/filter.py:Old --label old --out before
deadreckon gate record --estimator nav/filter.py:New --label new --out after
deadreckon explore trace before --estimator nav/filter.py:Old
deadreckon explore trace after  --estimator nav/filter.py:New
deadreckon explore build before after --out explorer.html
```

`trace` is optional. A recording keeps verdicts judged at 5 Hz but only a 1 Hz replay, and only of flights that failed.
`trace` flies the same flights again, one at a time, and writes every 5 Hz sample to `traces.json`. It stops if the
estimator's source, the simulator, a measurement hash or any recorded figure differs, and never changes the recording.
`build` runs no simulation: the same folders always give the same bytes.

| | Without traces | With traces |
|---|---|---|
| First breach | exact: the gate recorded it at 5 Hz | the same, and checked against the samples |
| Recovery | unknown | exact, to one 0.2 s sample |
| Claimed horizontal bound | drawn at 1 Hz, failed flights only | 5 Hz |
| Claimed vertical bound | unknown | 5 Hz |
| Flights that passed | no samples | 5 Hz |

A breach is the first of six samples in a row beyond the limit, as the gate judges it. A recovery is the first of the
next six in a row back within it; the gate does not judge recovery, so it affects no verdict. A missing sample makes an
event unknown whenever the sample could change the answer. An unknown is never shown or filtered as safe.

Times are those of the 5 Hz samples, so the true crossing can be up to 0.2 s earlier. These are navigation-only
simulations, and a page describes the seeds in it, not a failure rate.

## Check the verdicts separately

[Run the standalone audit](../tools/standalone-audit/README.md) without installing deadreckon. The [sample audit](explorer-audit.md) checks both releases against the saved 5 Hz traces. It found three new vertical failures and two horizontal fixes. In six other pairs both versions exceeded the altitude limit. Only the baseline returned within the limit for a full second before the recording ended. The ordinary gate treats these as unchanged failures. The [recovery check](recovery-gate.md) flags all six. The sample has just six distinct route seeds.
