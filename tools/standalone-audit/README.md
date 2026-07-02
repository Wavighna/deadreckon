# Standalone audit

Checks a saved release-explorer bundle without deadreckon. `audit.py` is one file, needs only Python 3.9 or later, and
never opens a network connection. It works out every breach, recovery, overconfidence and regression again from the 5 Hz
samples, then compares what the recordings, traces and page say about themselves with that.

## Reproduce the published findings

Run from the project root or the extracted offline bundle with Python 3.9 or later. No pip install is needed.

```sh
python3 -I -S tools/standalone-audit/check_sample.py
python3 -I -S tools/standalone-audit/check_sample.py --tests
```

The first command checks the published JSON and Markdown against a fresh calculation, then checks the legacy recordings. The second also tests deliberately changed files in a temporary folder. Success means the [published findings](../../docs/explorer-audit.md) reproduced. The candidate still fails the comparison. This is a separately implemented calculation by the same project, with no independent organization involved.

## Audit a release

Run the checker directly for CI. Replace the two paths with directories from `deadreckon gate record` plus `deadreckon explore trace`. Give it a saved page to compare the figures and an earlier trusted audit with `--same-as` to check file identity. Choose new output paths. Existing output files are replaced.

```sh
python3 -m zipfile -e docs/data/explorer-pairs.zip pairs
python3 -I -S tools/standalone-audit/audit.py pairs/traced/Ungated pairs/traced/FilterpyEKF --sample docs/release-explorer-sample.html --json result.json --markdown result.md
```

The example exits 3. With the legacy folders and no page it exits 4, since the original measurements at 5 Hz are missing. These codes distinguish a reproduced regression from an inconclusive comparison.

| Exit code | Outcome | Meaning |
|---|---|---|
| 0 | pass | Everything asked could be worked out, the claims agree, and there is no new failure |
| 1 | invalid | Malformed files, or two folders that are not the same flights on the same measurements |
| 2 | | Wrong usage |
| 3 | regression | The evidence holds together, and the candidate has at least one new failure |
| 4 | unknown | No new failure found, but something is missing. Not a pass |
| 5 | contradicted | A claim does not follow from the samples |
| 70 | | A bug in the checker |

When several apply, the order is 1, 5, 3, 4, 0. A regression can therefore come with unknowns, which are listed too.

## Rules it applies

- **Breach:** the first of six samples in a row beyond the limit, 50 m horizontally or 20 m vertically. **Recovery:** the
  first of the next six in a row back within it. All later breaches are found too. The limits are the auditor's; the
  recording's own are only compared with them.
- **Overconfident:** six samples in a row with the error beyond the limit and the claimed 95% bound inside it.
- **Missing samples** are read both ways. An answer is given only if both readings agree; otherwise it is unknown, with the
  range it could lie in. A missing bound matters only where the error is beyond the limit.
- **A 1 Hz replay** never produces an event. It is used only as a second witness against the trace.
- **Uncertainty:** whole seeds are resampled with replacement and the 95% percentile interval of the change in unsafe share
  is worked out exactly, with no random numbers. Unknown verdicts are tried both ways, which widens it.

## Limits of verification

A result says the files agree with each other and with these rules. It does not say the samples are genuine: no estimator
or simulator is run. Every audit ends with the full list. The ones that matter most:

- Samples swapped within a flight that passed go unnoticed unless the page or `--same-as` is given, because the bundle
  covers those samples only once and traces carry no timestamps.
- A change made consistently to every file goes unnoticed without `--same-as` and an earlier result you trust.
- With 6 seeds the intervals are coarse and probably too narrow, and they describe these simulated seeds only.
- The checker shares no code with deadreckon, but the same author wrote both and the definitions match on purpose.

[altered-results.md](altered-results.md) shows 19 deliberate alterations and which ones each mode catches.
