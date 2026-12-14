# Compare archived release evidence

This tool checks which questions the [paired viewer](../paired-viewer/README.md) can answer using the archived simulator recordings.
The pinned [archive](../../docs/data/sitl-releases.zip) has four pairs of releases, eight scenarios per pair, five routes per scenario
and three repeats per release. [RULES.md](RULES.md) defines the checks and what each one blocks.

## What the archive supports

**All 40 PX4 plane comparisons are blocked under the position criteria.** At the last archived sample at or before the fault starts,
the two releases differ by 417–811 m horizontally and 116.8–118.1 m in height relative to the recorded origin.
Both sides have a direct sample for 22 scenario and route combinations. The remaining 18 comparisons use at least one
position inferred from the same release’s other tracks on that route. A matching mission hash cannot establish comparable
starting positions. The recordings do not explain why they differ.

For the other three pairs, measured or inferred positions differ by at most 17 m horizontally and 1.6 m vertically.
The corresponding fault start times differ by at most 0.12 s.

Each cell counts routes as **can be answered / with limits / blocked**, out of 40.

| Pair | Did the breach verdict change? | Did the largest error change? | Did it notice sooner? | Do the two flights differ second by second? |
|---|---|---|---|---|
| ArduCopter 4.6.3 to 4.7.3 | 20 / 15 / 5 | 0 / 30 / 10 | 0 / 17 / 23 | 15 / 5 / 20 |
| ArduPlane 4.6.3 to 4.7.3 | 25 / 15 / 0 | 0 / 40 / 0 | 0 / 14 / 26 | 25 / 0 / 15 |
| PX4 copter 1.16.2 to 1.17.0 | 20 / 15 / 5 | 0 / 30 / 10 | 0 / 15 / 25 | 15 / 5 / 20 |
| PX4 plane 1.16.2 to 1.17.0 | 0 / 0 / 40 | 0 / 0 / 40 | 0 / 0 / 40 | 0 / 0 / 40 |

"Can be answered" means nothing in the archive stands in the way. It does not say what the answer is.

**No pair can show that a difference comes from the flight code.** Every recording names its simulator only as
"ardupilot's own" or "px4's own", with no version, and none holds the release's default settings.

### What blocks or limits the other three pairs

| Difference | Where | Effect |
|---|---|---|
| Position lost during the fault | ArduCopter 5 routes, PX4 copter 10 | A missing position can hide a breach. The verdict is blocked on 5 routes in each pair, the largest error on all 15 |
| Fault lasted 4 to 23 s longer on one side | ArduCopter "GPS from 20 s ago", all 5 routes | The largest errors cannot be compared |
| No track | 20, 15 and 20 routes, none with a majority breach | No second-by-second comparison, and the fault's length is unknown |
| No notice time on one or both sides | 23, 26 and 25 routes | A blank can mean it never noticed, so nothing can be said |
| Only one flight in three archived in detail | Every route | Limits the largest error and the notice time |

Within each pair the recorder version, Python, NumPy, platform, vehicle target, breach limits, repeat count and
simulation speed match. Neither side records changed settings. The binary hashes differ, as they should.

## Run it

Use Python 3.9 or newer from the repository root. No installation or simulator is required.
The following commands write results to a temporary folder. Open `comparability.html` there for the matrix
and use `comparability.json` for the machine-readable results.

```sh
out=$(mktemp -d)
python3 -I -S -B tools/paired-evidence/paired_evidence.py --out "$out"
python3 -I -S -B tools/paired-evidence/paired_evidence.py --out "$out" --check
python3 -I -S -B tools/paired-evidence/tests/test_paired_evidence.py
```

The tool uses `DEADRECKON_SITL_ARCHIVE` if set. Otherwise it searches for `docs/data/sitl-releases.zip`
under the working directory and then each ancestor of the script. A missing or changed archive prevents a
pinned build. The tests generate their own temporary synthetic archives.

To inspect a synthetic example, run the following commands with the same output folder.
The last command should exit 3 and leave the output untouched. Use `--any-archive` only for unpinned input.

```sh
python3 -I -S -B tools/paired-evidence/tests/make_fixtures.py --out "$out/fixtures"
python3 -I -S -B tools/paired-evidence/tests/make_fixtures.py --out "$out/fixtures" --check
python3 -I -S -B tools/paired-evidence/paired_evidence.py "$out/fixtures/swapped-recordings.zip" --any-archive --out "$out/swapped"
```

Exit codes are 0 for done, 1 when `--check` finds a difference, 2 for a usage or write error or no archive, and 3 when
the evidence is rejected.

## When it refuses to answer

Mismatched metadata is reported, and blocks only the questions it affects. If it is unclear what is being compared, the
whole archive is rejected. That covers two rows for one route, a route or scenario written in more than one way, a
repeated name or JSON key, a recording in two pairs, a label that does not match its folder, and swapped releases.

## Test coverage

The tests independently recalculate the checks and reasons for all 160 scenario and route combinations.
They also exercise 88 synthetic archives. Of these, 34 should produce a report with differences and 54 should
be rejected. The tests exchange recording components in the archived pairs to check whether the tool detects a swap.

## Limits

- **The distance limits are a choice.** They are deadreckon's own breach limits, 50 m across and 20 m in height. Those cutoffs are evaluation criteria for this archive.
- **Inferred positions.** A route without a track borrows its position at the fault's start from the same release's other
  tracks on that route. Those agree with each other to within 9 m, except on PX4 plane, where they vary by up to 46 m.
- **Some swaps cannot be seen without the hash pin.** They pass with `--any-archive`: both releases exchanged everywhere
  with the comparison rewritten to match, one route's row and track exchanged where the totals barely move (66 of the 160
  real routes), and one release's data copied over the other's. Nothing in the archive ties a binary hash to a release.
- The tool compares stored mission hashes without recomputing them. It checks only the documented fields in `comparison.json`.
- **These are simulator results.** They say nothing about real aircraft.
- **Other archives are left out.** `horizontal-pair.zip` and `explorer-pairs.zip` compare reference filters, not releases.
