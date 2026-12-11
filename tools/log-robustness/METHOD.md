# Method

How `robustness.py` turns the published four-recording summary into statements about small-sample uncertainty. Inputs come from the two [published summaries](../../docs/data/). The CLI checks the bytes it parses against the archived digests.

## Units

- A **recording** is one flight log. It is the sampling unit. Independence between recordings is assumed, not shown.
- A **window** is one 30 s stretch without GPS inside a recording. Windows from one recording share a vehicle, sensors and a continuously updated filter, so they are not independent.
- Groups: `all` uses every complete window. `accepted` uses windows whose latest GPS fix was accepted at cutoff.
- Filters: `default` (`as_shipped` per log, `as shipped` pooled) and `retuned` (`retuned` per log, `with PX4's noise settings` pooled).
- Horizons: `"5"`, `"10"`, `"20"`, `"30"` seconds.
- A recording's ID is the first eight characters of its `log_id`, found by matching SHA-256 between the two input files.
- Recordings keep the order of `logs` in `flight-comparison.json`. That order carries no meaning.

## What the summary supports

| Quantity | Support |
|---|---|
| Rejection rate for any set of recordings | Exact: refused and offered fixes are published per recording and add up |
| Any statistic of the per-recording published medians | Exact, to the published 0.01 m |
| Median over the pooled windows of a subset of recordings | **Conditional bounds only**, because no window rows are published |

## Calculations

1. **Leave one recording out.** Each quantity again without each recording in turn.
2. **Exact recording-level resampling.** Draw n recordings with replacement from the n available. All n^n equally likely ordered draws are enumerated through the distinct multisets, each weighted by its number of orderings. Nothing is random. The result describes sensitivity to which of these recordings were drawn. It does not give a population confidence interval. With three or four units, bootstrap intervals are usually too narrow to serve as one.
3. **Exact range coverage.** If n recordings were independent draws from one continuous population, the range from the smallest to the largest recording median would contain the population's median recording value with probability 1 − 2/2^n. That is the most confidence any interval between two of the observed values can give without a distribution assumption. Reaching 95% takes six recordings.
4. **Paired sign test.** For each recording, does retuning lower the value? Ties are dropped. The two-sided p-value is the exact binomial, min(1, 2·P(X ≥ max(k, n − k))) with X ~ Bin(n, ½). Four recordings can never give less than 1/8.
5. **All-inside lower limit.** When k of k units are inside the reported radius, the two-sided 95% Clopper-Pearson lower limit is 0.025^(1/k). It is given for windows and for recordings side by side to show how much the choice of unit matters.

## Conditional bounds

`rank_bounds` bounds each ranked window value inside each recording from the published medians and 90th percentiles. It assumes those figures are right, were rounded to 0.01 m, and used linear interpolation between order statistics (NumPy's default). A pooled quantile never decreases when any one value grows. So the quantile of all the lower bounds and the quantile of all the upper bounds enclose the true pooled quantile. Bounds are rounded outwards to 0.01 m. They describe ranks by size. They are not observed distances and say nothing about when a window happened. If leaving out one recording leaves exactly the accepted windows, their published median replaces the bound, give or take its rounding.

## Interface

`robustness.py`, standard library only, Python 3.9 or later:

- `InputError(Exception)`: unusable input. `Impossible(Exception)`: no values fit the published figures.
- `load(folder) -> (comparison, sources)`: strict JSON (duplicate keys and NaN/Infinity refused). Raises `InputError`.
- `quantile(values, fraction) -> float`: linear interpolation between order statistics.
- `resamples(n) -> list[(counts, ways)]`: every tuple of n non-negative integers summing to n, once each, with `ways` the integer number of orderings. The `ways` sum to n**n.
- `range_coverage(n) -> Fraction`: 1 − 2/2^n for n ≥ 1.
- `sign_test(k, n) -> Fraction`: as above. `sign_test(0, 0)` is 1.
- `all_inside_lower(k) -> float`: 0.025^(1/k).
- `rank_bounds(sizes, facts) -> {id: [[low, high], ...]}`: `sizes` is `{id: window count}`, `facts` is `[(ids, fraction, published value)]`. Ascending ranks. An unbounded top is `math.inf`. Raises `Impossible`.
- `analyse(comparison, sources, pinned=True) -> dict`: the result below. Raises `InputError` if the structure is unusable.
- `main(argv=None) -> int`: `robustness.py [--data DIR] [--json FILE] [--html FILE]`. Prints a short summary. Exit 0 when nothing is inconsistent, 1 when any flag is `inconsistent`, 2 for `InputError` (message on stderr, no traceback). `--data` defaults to the checkout’s `docs/data` directory. More than six recordings are refused to bound the cost of exhaustive resampling. Input paths and output paths must be distinct. No HTML is written when the exit code is not 0. HTML comes from `dashboard.render(result) -> str`, imported only when asked for.

## Result

Rates are fractions rounded to 6 places. Distances are metres rounded to 2 places, with an exact half rounded up. `null` means the input needed is missing. Everything is deterministic and JSON-serialisable.

```
source      {commit, pinned}
units       {all: {recordings, windows}, accepted: {recordings, windows}}        # accepted: retuned filter
recordings  [{id, windows, accepted_windows, fixes, fix_share, window_share, software,
              rejection: {default: {refused, rate}, retuned: {refused, rate}},
              distance:  {default: {"5": {median_m, p90_m}, ...}, retuned: {...}}}]
leave_one_out
  rejection {default|retuned: {all: {refused, fixes, pooled_rate, mean_rate},
                               without: {id: {refused, fixes, pooled_rate, mean_rate}}}}
  distance  {default|retuned: {all|accepted: {"5".."30": {
               recordings: [id...],                      # those with windows in this group
               published_pooled_median_m,
               pooled_window_median_bounds_m: {id: [low, high]},     # without that recording
               recording_median_m: {all, without: {id: value}},
               recording_range_m: [min, max]}}}}
resampling
  rejection {default|retuned: {outcomes, draws: [{counts: {id: n}, ways, pooled_rate, mean_rate}]}}
  distance  {default|retuned: {all|accepted: {"5".."30": {outcomes,
               draws: [{counts, ways, recording_median_m, pooled_window_median_bounds_m}],
               recording_median_distribution: [{value_m, ways}]}}}}        # ascending, equal values merged
small_sample
  all|accepted {recordings, windows, coverage_by_recordings, coverage_if_windows_were_independent}
  recordings_needed_for_95_percent
  all_inside_radius {seconds: 30, windows: {inside, of, lower}, recordings: {inside, of, lower}}   # retuned, accepted
paired
  rejection {lower_after_retuning, of, p_two_sided}
  distance  {"5".."30": {lower_after_retuning, of, p_two_sided, higher: [id...]}}   # recording medians, group all
flags       [{kind, where, detail}]                       # kind: missing | inconsistent | caution
limits      [str]
```

`mean_rate` gives every recording equal weight. `pooled_rate` gives every fix equal weight. In `resampling`, both are recomputed for the drawn multiset. A group with no windows (the default filter has no `accepted` windows) is left out of `distance` and flagged as missing. In `all_inside_radius`, a recording counts as inside only if all of its windows are, and `lower` is `null` unless every unit is inside.

## Flags

`inconsistent`, each checked separately:

- a published rejection rate differs from refused/offered by more than 0.00005
- a pooled count (windows, fixes, refused, already rejecting) or `windows_per_log` differs from the recordings
- accepted windows differ from windows minus already rejecting
- an inside fraction is not a whole count over its windows, within 0.0005
- a median exceeds its 90th percentile
- a published pooled median or 90th percentile cannot come from the per-recording figures
- the recordings in the two files are not the same set, or one appears twice
- `pinned` is false: the input files are not the archived ones

`missing`:

- a recording lacks a distance figure (affected results become `null`, the rest are still computed)
- a recording has no windows in a group
- candidates excluded before analysis, with their recorded reasons
- no window rows are published
- more whole 30 s slots after the 90 s warm-up than windows reported

`caution`:

- one recording supplies more than 40% of all offered fixes
- recordings share a firmware ID
- the two files list the recordings in different orders
