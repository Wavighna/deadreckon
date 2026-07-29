# Did the change make recovery worse?

The regular release gate checks each axis for new failures. When both versions breach the same limit, the recovery check can still distinguish a return inside the limit from a failure lasting until the recording ends.

## Reproduce the saved example

From an installed checkout, run the following in a fresh directory at the repository root or adjust the archive path.

```sh
python -m zipfile -e docs/data/explorer-pairs.zip pairs
deadreckon recovery pairs/traced/Ungated pairs/traced/FilterpyEKF --out result --ci
```

Expect exit 5. The [sample report](recovery.html) shows six lost vertical recoveries across 18 pairs. Reversing the comparison gives exit 0 on recovery, but the ordinary gate detects two new horizontal failures in that direction. Comparing either version to itself gives exit 0. Substituting `legacy` for `traced` gives exit 6 because none of the 36 axis comparisons has the required trace. These are six distinct route seeds.

## Run on your own recorded releases

```
deadreckon explore trace before --estimator nav/filter.py:Old
deadreckon explore trace after  --estimator nav/filter.py:New
deadreckon recovery before after --out recovery --ci
```

`before` and `after` come from `deadreckon gate record`. It writes `recovery.json` and `recovery.html`, an offline page with
a timeline for every flight that left the limit.

| Exit code with `--ci` | Meaning |
|---|---|
| 0 | No recovery is worse, and every pair could be judged |
| 5 | At least one recovery is worse |
| 6 | None is known to be worse, but at least one pair cannot be judged |
| 1 | The files are damaged, or are not a pair |

Without `--ci` it only reports, and exits 0 (or 1 for damaged files). It never uses 3, which stays the release gate's code for
a new failure. **It does not replace `gate compare`:** a flight that newly fails and then recovers passes here. In CI, run both.

## How it decides

Each axis is judged alone. A flight goes out, and comes back in, only on six 5 Hz samples in a row. An error exactly at the
limit is inside. A return shorter than that is not a recovery. Endings, best first:

1. Inside the limit: it never left, or left once and came back.
2. Inside, but only after leaving a second time: a relapse.
3. Outside when the recording stops.

A pair is worse if the candidate's ending is lower on this list. A slower recovery is reported, not failed: how much slower is
acceptable depends on the aircraft.

- **End of the recording.** "Outside at the end" does not mean the flight would never have recovered. Delays are then given as
  "at least". If both versions end outside, the pair is the same, and which would have recovered first is unknown.
- **Missing samples** are followed both ways. A pair is judged only if every way of filling the gaps gives the same answer.
  A crash or a missing trace is unknown, and so is every flight in a recording without 5 Hz traces.
- **Time outside** counts samples beyond the limit, brief ones included, within the recording. Missing samples give a range.
- **Intervals** resample whole seeds with the release gate's own bootstrap (2,000 draws, fixed seed). When every seed changed
  alike there is no spread to show, and the report says so instead of printing a zero-width interval.

These are navigation-only simulations. The result describes the recorded seeds, not a failure rate.
