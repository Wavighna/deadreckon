# Paired release viewer

This offline page shows breach counts and representative tracks for two releases of each autopilot. Build the page below, then open `paired-releases.html` in a browser. It needs no server, network or install.

The evidence is `docs/data/sitl-releases.zip` as committed at `6586c0a`: 8 releases in 4 pairs, 8 scenarios, 5 routes
and 3 repeats, so 960 flights. No new flights were made.

## What the recordings show

The viewer pairs recordings by planned route and scenario. **All 40 PX4 plane combinations fail the
[starting-position check](../paired-evidence/README.md).** Starting positions differ by about 417–811 m
horizontally and 117–118 m vertically. Both releases have recorded positions for 22 combinations. The other
18 use at least one estimate from other tracks on the same route.

Across the 160 route and scenario combinations, the repeat-vote rule found no confirmed new or resolved breaches.
In three PX4 plane GPS loss cases (routes 1, 2 and 3), the majority changed and at least one build had a split vote.
The counts below describe the recordings. None of the four pairs isolates the effect of flight code changes.

| Release | Flights that breached | Routes where most repeats breached | Split votes | Position lost in the fault window | Lost after it |
|---|---|---|---|---|---|
| ArduCopter 4.6.3 | 60/120 | 20/40 | 0 | 5/40 | 0 |
| ArduCopter 4.7.3 | 60/120 | 20/40 | 0 | 5/40 | 0 |
| ArduPlane 4.6.3 | 75/120 | 25/40 | 0 | 0/40 | 0 |
| ArduPlane 4.7.3 | 75/120 | 25/40 | 0 | 0/40 | 0 |
| PX4 copter 1.16.2 | 60/120 | 20/40 | 0 | 10/40 | 4 |
| PX4 copter 1.17.0 | 60/120 | 20/40 | 0 | 10/40 | 4 |
| PX4 plane 1.16.2 | 71/120 | 24/40 | 3 | 5/40 | 0 |
| PX4 plane 1.17.0 | 70/120 | 23/40 | 3 | 8/40 | 1 |

- None of the 120 control flights recorded a breach.
- In the representative PX4 plane recordings with GPS lost, 1.17.0 reported position loss after 5.2 s on
  all five routes. Version 1.16.2 recorded no position loss on those routes. With 20-second-old GPS data,
  only 1.16.2 reported position loss **within the window** on routes 3 and 4. Version 1.17.0 recorded
  a loss on route 3 at 151.6 s, after the window ended.
- The share of PX4 plane combinations with a majority breach was 24/40 and 23/40. The viewer's interval
  for the difference resamples five routes. Resampling cannot correct for the different starting positions.

## Reading it correctly

- **A breach** is more than 50 m across, or 20 m up or down, for a full second. A higher peak alone is not a breach.
- **A lost position is not a safe flight.** While an autopilot said it had no position, its error across was not scored.
  The page marks 20 rows with no breach but a lost position as "position unavailable", not as safe.
- **Errors after a loss are withheld.** The recorder kept repeating the last known position, so the final error is
  withheld on 52 rows, and repeated positions are left out of the tracks.
- **Position loss is known for one flight in three.** Only the representative flight's first loss was archived.
- **No flight or release dates were archived.** The page shows versions, plus commit and packing dates labelled as such.

Recordings made before the GPS-loss correction (`f842a27`) lack the field that marks a loss, and are rejected.

## Run it again

You need Python 3.9 or later, with nothing installed, and a deadreckon checkout. From this folder, run the following commands. Replace OUTPUT with a directory outside the checkout.

```bash
python3 -I -S -B paired_viewer.py --out OUTPUT
python3 -I -S -B paired_viewer.py --out OUTPUT --check
```

Run the tests:

```bash
python3 -I -S -B tests/test_paired_viewer.py
```

```bash
python3 -I -S -B tests/test_edge_cases.py
```

Recount the flights with separate code, then compare the counts with deadreckon's published tables:

```bash
python3 -I -S -B validation/independent_counts.py --out validation/independent_counts.json
```

```bash
python3 -I -S -B validation/compare_published.py
```

Without the variable, every script looks for `docs/data/sitl-releases.zip` in the current folder, then in the folders
above the script. If it finds none, it says what to set. You can also name the archive as the first argument, or the
checkout for `compare_published.py`.

If a later checkout has a different archive, get this one back with:

```bash
git cat-file blob 6586c0a:docs/data/sitl-releases.zip > sitl-releases.zip
```

`paired_viewer.py` exits with 0 when done, 1 when `--check` finds a difference, 2 for a usage or write error or no
archive, and 3 when the evidence is rejected. A rejection leaves the output folder untouched.

## What was checked

| Check | Result |
|---|---|
| Separate recount of the archive, sharing no code with the generator | 960 flights, 531 breaches and 6 split votes, all the same |
| Counts and rows against deadreckon's published tables at `6586c0a` | 7,061 values match |
| Mission hashes recomputed from each route and scenario | 320 of 320 match |
| Archived comparison values recomputed | 2,146 match |
| One-second tracks checked against their rows | 177 tracks, 48,622 samples, all consistent |
| `tests/test_paired_viewer.py` | 25 passed |
| `tests/test_edge_cases.py` | 41 passed |
| Every command above from a fresh copy, outside and inside a checkout | Passed, and the rebuilt files were identical |
| Every script with no archive, and with a wrong path | Stops and says what to set |

The altered copies cover damaged archives, extra and missing files, changed counts, votes, peaks, breach times, release
versions, hashes and tracks, invented new or resolved routes, and recordings from before the GPS-loss correction. Each is
rejected even with the hash pin off, apart from the edits listed under Limits. With the pin on, any changed byte is
rejected.

The page's own script drew all 160 routes without a bad value. The page was also looked at in a browser at 1280 and 390
pixels wide, in light and dark. It was not tried in Firefox or Safari, or with a screen reader.

Two tests skip themselves where they cannot run. The commit-date test needs the archive to sit in a git checkout, and
the no-archive test needs the script to sit outside one. A third needs macOS, whose script engine it uses.

**Rounding in deadreckon's own table:** `docs/data/release-comparisons.txt` rounds halves down. It prints 62% for 25/40
(62.5%) and 57% for 23/40 (57.5%). The counts beside them are right.

## Limits

- **The hash pin does real work.** The tool accepts only the archive with SHA-256 `81b2bc6a…f444f1`. With
  `--any-archive`, every other check still runs and the page says the archive is not the pinned one. These edits would
  then pass, because nothing else in the archive repeats the number: a peak from a flight that is not the
  representative one, the vertical peak of a route with no breach, the time of a loss on a route with no track, a split
  vote that stays inconclusive, the time an autopilot first showed doubt, a track moved by about a metre, and a binary
  hash or the recorder's platform and software versions changed everywhere they appear.
- **These are simulator results.** They say nothing about real aircraft.

## Files

| File | What it is |
|---|---|
| `paired-releases.html` | The page. Everything is inside it, and its security policy blocks network requests. |
| `paired-releases.json` | The same evidence as data. |
| `paired_viewer.py` | The generator, in one file. |
| `tests/` | Tests on the real archive and on altered copies of it. |
| `validation/` | The separate recount, its result, and the comparison with the published tables. |
