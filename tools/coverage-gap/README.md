# Coverage gap

This compares the 400 acceptance receipts with the million-run practice campaign they were drawn from. It shows the coverage and selection bias of these navigation-only simulations. It also proposes which flights to check next.

It reads archived files only. It never imports deadreckon, runs a flight or uses the network, and it needs only Python 3.9 or newer.

## Results

A cell is one estimator, one condition and one outcome. There are 168.

| Cell | Meaning | Cells | Runs |
|---|---|---:|---:|
| gap | no check of any kind | 56 | 39,499 |
| paired only | only clean twins were checked | 2 | 373 |
| thin | checked, but fewer than 3 times | 28 | 116,456 |
| covered | checked 3 times or more, or every run there is | 51 | 843,672 |
| absent | the campaign has no such flight | 31 | 0 |

- **The largest gap** is `loose_ekf`, accelerometer bias, inside both limits: 5,041 runs, none checked. The draw would pick 1.25 of them on average, so a miss is no surprise.
- **By design the draw favors failures.** It took 300 of the 597,950 runs that strayed over 50 m sideways and 100 of the 402,050 others, so a strayed run was 2.02 times as likely to be picked. Plain shares of the 400 are therefore not campaign rates.
- **One of 86 levels falls outside its individual 95% interval.** The sample includes just one weak accelerometer bias case. These intervals describe the draw, with no adjustment for multiple comparisons.
- **The sample size is 400.** That is 52 controls and 348 faulty flights, all agreeing with the record. The 348 paired checks of clean twins are extra flights that the draw did not pick, so they are never counted as sampled. Because of the uneven draw, the 400 are worth roughly 356 drawn evenly.
- **Nothing is counted twice.** The checks flew 748 different runs with 748 different inputs. All 400 published cases had already been replayed by the campaign itself, so they repeat that evidence. In the campaign, 4,450 runs repeat the input of another run.

## Proposed next sample

`next-sample.csv` lists 207 flights that would bring almost every cell to 3 checks. **The proposal has not been replayed.** No row repeats a published case, a clean twin already flown, a seed or an input. Two rows share a block with another case and are marked.

Three cells stay short, all `dead_reckoning` with only the height limit crossed: 3 controls, 1 altitude spoof and 2 two-fault flights. The 3 controls are the clean twins of proposed cases 829-2-23, 1219-4-23 and 6779-3-8, so flying those would check them too, as paired checks.

Do not estimate a rate from this list. It was chosen by known outcome.

## Run it

From the repository root, follow the atlas instructions to [rebuild the public ledger view](../atlas/README.md#rebuild-from-the-public-ledger) and [verify the 400 receipts](../atlas/README.md#audit-a-replay-acceptance-run). Stay in that shell to reuse the extracted inputs. `CAMPAIGN` holds `blocks.jsonl`, `campaign.json` and `replayed.json`. `ACCEPTANCE` holds `receipts/` and `journal.jsonl`.

```bash
export ACCEPTANCE="$work/acceptance"
python3 -B tools/coverage-gap/coverage_gap.py --campaign "$CAMPAIGN" --acceptance "$ACCEPTANCE" --out "$work/coverage"
```

Open `$work/coverage/report.html` locally. Rerunning replaces the five generated files in that directory. Add `--target N` for another number of checks per cell, or `--label NAME` for another draw. The same inputs and options give the same bytes.

| Exit | Meaning |
|---:|---|
| 0 | written, and every published case has an agreeing receipt |
| 1 | an input is missing, damaged or does not fit the others; nothing written |
| 2 | wrong usage |
| 3 | written, but some published case has no agreeing receipt |

## Test it

```bash
python3 -B tools/coverage-gap/test_coverage_gap.py
```

This uses made-up campaigns. To compare the real files as well:

```bash
GAP_CAMPAIGN="$CAMPAIGN" GAP_ACCEPTANCE="$ACCEPTANCE" python3 -B tools/coverage-gap/test_coverage_gap.py
```

The archive test independently recounts the raw files using the rules in [METHOD.md](METHOD.md).

## Files

- `report.html`: the interactive report. Open it in a browser; it needs nothing else.
- `coverage.json`: every number.
- `coverage-matrix.csv`: the 168 cells.
- `next-sample.json`, `next-sample.csv`: the proposal.
- `METHOD.md`: every term and rule.
- `coverage_gap.py`, `gap_page.py`: the program and its page.
- `test_coverage_gap.py` contains the synthetic tests and the optional archive recount.

## Limits

- The campaign is a simulation of navigation only. Its mix of faults was chosen, so no share here says how often faults happen.
- Agreement checks repeatability. It cannot establish simulator accuracy.
- The cells are one way to cut the campaign. A covered cell can still hold untested settings.
- Runs in one block share weather and fault settings, so they are not fully separate situations.
- Checksums catch damage. They cannot catch someone who changes a record and its checksum together.
- The tool checks the published ledger fingerprint when present. It reads receipt outcomes and checks their identities. Use the separate atlas receipt checker above for numerical agreement.
- The five files are written one after another. If the program is stopped in between, run it again.
- The tests check report contents but do not run browser controls.
