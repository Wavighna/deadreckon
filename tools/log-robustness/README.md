# How far do four recordings go?

The [recording comparison](../../docs/reality-check.md) reports a median distance of 20.11 m from the withheld GPS fix at 30 seconds. Ten windows contributed to that figure, but they came from only three recordings. This tool checks how the result changes when each recording is left out and when recordings are drawn again with replacement.

The analysis reads [flight-comparison.json](../../docs/data/flight-comparison.json) and [flight-sources.json](../../docs/data/flight-sources.json) from the checkout. It verifies both against their SHA-256 digests at commit `6586c0a`. It runs offline, uses no raw logs, and provides no evidence of safety in flight, behaviour under interference or true position.

## Rebuild the dashboard

From the repository root, use Python 3.9 or later with the standard library.

```bash
out=$(mktemp -d)
python3 -B tools/log-robustness/robustness.py --json "$out/results.json" --html "$out/dashboard.html"
echo "$out/dashboard.html"
python3 -B tools/log-robustness/run_tests.py
```

Open the printed dashboard path in a browser. The JSON file contains the full results. [METHOD.md](METHOD.md) explains the calculations.

Use `--data DIR` to inspect another copy of the two files. Exit 0 means all consistency checks passed. Exit 1 flags inconsistencies, including changed file digests. Exit 2 means an input or output could not be used. The tool writes a dashboard only on success. Use fresh output paths to avoid confusing a stale report with a successful run.

## What the numbers show

The published comparison counts 12 windows from 4 recordings. Its headline of 20.11 m uses 10 windows from only 3 recordings, because e2a04d76 had no accepted window. A window is one 30 s stretch without GPS, and the recording is the sampling unit.

**Leaving out one recording, retuned filter**

| Left out | Fixes rejected | Median over accepted windows, 30 s | Median of recording medians, 30 s |
|---|---|---|---|
| none | 16.4% | 20.11 m (published) | 25.08 m |
| 88a2456e | 31.6% | 13.24 to 15.16 m | 16.16 m |
| c691c7f9 | 18.3% | 13.24 to 15.16 m | 16.39 m |
| e2a04d76 | 2.0% | not in this group | not in this group |
| f9399258 | 19.7% | 25.30 to 25.32 m | 25.31 m |

The ranges are conditional bounds. No window rows are published, so a median over fewer recordings can be bounded but not computed. The bounds concern ranks by size. They are not observed distances and say nothing about when a window happened.

**Redrawing recordings with replacement, every ordered draw counted**

- Rejection: 81 of 256 draws contain no e2a04d76, and those reject at most 8.4% of fixes. Every other draw rejects at least 9.3%.
- Distance at 30 s, 3 recordings: the median recording is 7.23 m in 7 of 27 draws, 25.08 m in 13 and 25.54 m in 7.

Resampling these four recordings describes sensitivity to which of them were drawn. It does not give a population confidence interval.

**Small-sample limits under the assumption of independent draws from a common continuous population**

- The range of 3 recording medians would hold the population's median recording value with probability 75%, and the range of 4 with 87.5%. Reaching 95% takes 6.
- Retuning lowered rejection in 4 of 4 recordings (exact two-sided p = 0.125, the smallest 4 can give). It lowered the 30 s median in 3 of 4 (p = 0.625). In e2a04d76 the median rose from 4,732.68 to 12,302.08 m.
- At 30 s all 10 accepted windows were inside the reported radius. Treating windows as independent gives a lower 95% limit of 69.2% on the share of windows inside the radius. Counting the three recordings gives 29.2% for a different event, in which every accepted window of a recording is inside the radius.

## Flags

The archived data has no inconsistencies. It has five gaps and three cautions.

- **Missing:** 6 of 10 candidate recordings were excluded, window rows are not published, the default filter has no accepted window, e2a04d76 has none after retuning, and f9399258 has time for 3 windows but reports 2.
- **Caution:** 88a2456e supplies 48.5% of all fixes, 88a2456e and f9399258 share a firmware build, and the two files list the recordings in different orders.

## Tests

The test suite checks hand calculations, exhaustive draws against a brute-force count, bounds on synthetic examples with known answers, invalid inputs, output collisions, and the numbers and wording on the dashboard. The dashboard tests also check for external dependencies.

## Limits

- The four recordings were chosen for convenience. Their independence is assumed, not shown, and the shared firmware is a reason for doubt.
- The reference is the same receiver that feeds the filter. Distances are disagreement with it, not position error.
- Every result assumes the published figures are right. The checks here can find figures that contradict each other, not figures that are wrong together.
- Bounds are rounded outwards. The [historical review](../real-log-review/README.md) rounded to the nearest centimetre, so it prints 13.25 where this prints 13.24. The two agree.
