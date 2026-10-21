# Practice score audit

Recomputes the six published practice totals in `results/` from their own CEP90, ANEES and the public
weights, and checks every other published field as far as the committed files allow. It reads one pinned
commit, `6586c0a`, from a repository you name. It does not import the project or its scorer.

At that commit all six totals recompute, with no discrepancy in the supported checks. CEP90 and ANEES
themselves are taken as published, because the per-flight data is not committed. This checks arithmetic. It
says nothing about real-world safety, flight performance or how realistic the simulator is.

## Files

| File | Purpose |
|---|---|
| `score_audit.py` | the verifier |
| `test_score_audit.py` | its tests |
| `README.md` | this page |

Nothing else is needed. The inputs are not copied here; they come from the repository's own history.

## Run

Needs Python 3.9 or later and `git`. There is nothing to install and no network access. Run these from the
folder that holds the files. On Windows, use `python` in place of `python3`.

```sh
python3 -I -S -B score_audit.py --repo /path/to/deadreckon
```

```sh
python3 -I -S -B test_score_audit.py --repo /path/to/deadreckon
```

Add `--json PATH` or `--text PATH` to save the report. Paths inside the audited repository are refused.

| Exit code | Meaning |
|---|---|
| 0 | every supported check agrees |
| 1 | the audit could not run |
| 2 | at least one mismatch, or a mistyped option |
| 3 | no mismatch, but an input was missing, so the audit is incomplete |

## From the repository root

```sh
python3 -I -S -B tools/score-audit/test_score_audit.py --repo .
```

```sh
python3 -I -S -B tools/score-audit/score_audit.py --repo .
```

- **History:** the pinned commit must be present. A shallow clone fails with exit 1. With `actions/checkout`,
  set `fetch-depth: 0`.
- **Pytest:** the project's `testpaths` covers `tests/` only, so plain `pytest` does not collect these. Run
  them with the command above.
- **Later revisions:** `--commit HEAD --no-pins` audits current files. The rules and the 0.1.0 weights are
  fixed in the tool, so review them first if scoring has changed.

## What the tests cover

Corruptions are made in memory with the pinned file hashes off, so the checks themselves have to notice them.

| Case | Expected result |
|---|---|
| Missing phase: each phase of each report, with the rest averaged into a new total | exit 2; no total recomputed for that report |
| Non-finite number: NaN, infinity and `1e999` in each metric and each total | exit 2; the JSON report stays valid |
| Identical score, changed inputs: swapped phases, a changed measurement hash, rescaled weights, or CEP90 and ANEES changed so they cancel out | total still agrees; exit 2 from another check |
| Mismatched weight version: in a report, in `weights.yaml`, or in both | exit 2; a total is never recomputed with another version's weights |

**Known gap:** if CEP90 and ANEES are changed so they cancel out in `open_sky` for `loose_ekf` or
`monitored_ekf`, only the pinned file hash notices. The same goes for a component, its total and every copy
changed together. A hash shows a file is the one at the pinned commit, not that its numbers are true.
