# Comparability rules

What `paired_evidence.py` checks before two archived releases may be compared, and what each result allows. The tool
and its tests were written separately from this page.

## Words

- **Pair**: two recordings of one product, older and newer, in a folder named `<older>-to-<newer>`.
- **Route key**: a scenario and a route number, such as `loss#1`. It matches a row of one release to a row of the other.
- **Track**: one representative flight at one sample a second: true position, believed position, claimed radius, and
  the times the fault started and ended. The archive holds tracks only for rows where most repeats breached.
- **All breached**: every repeat of the row breached.
- **Fault window**: 150 s after the fault starts.

## Rejected: the tool stops and writes nothing

If it is unclear what is being compared, there is no partial result. Exit code 3, one line on stderr:
`rejected [code]: reason`. One bad pair rejects the whole archive.

| Code | When |
|---|---|
| `unpinned` | The archive's SHA-256 is not the pinned one, and `--any-archive` was not given |
| `archive` | Not a readable zip, a damaged, encrypted, oversized (over 16 MiB) or unexpected member, a recording folder not in plain form, text that is not UTF-8 JSON, a number that is not finite |
| `ambiguous-key` | Two zip members with one name, or names that differ only in case. A repeated JSON key. A pair folder that splits into two recorded releases in more than one way. A recording in more than one pair. Two rows with one route key. A repeated scenario or route in a header. A scenario or route not in plain form, including a route written as a number (`1`, not `"1"`) |
| `identity` | A label that does not name its folder. A pair of two products, or of a release that has no recording. A recording in no pair. One binary hash on both sides. A `comparison.json` that names other builds. A missing `recording.json`, `replays.json` or `comparison.json` |
| `swapped` | A pair folder that runs from newer to older. A recording labelled as the other release of its pair. A `comparison.json`, set of rows or set of tracks that fits only with the two releases exchanged |
| `inconsistent` | Rows that are not exactly the header's scenarios × routes. A majority that does not follow from the repeats. A `comparison.json` that does not follow from the rows. A track with no breached row, or one with a larger error than its row allows |
| `format` | `format` is not 1 or `kind` is not `autopilot`. A needed field is absent or has the wrong type or range. That includes `position_lost_after_s`, which recordings made before the GPS-loss correction do not have |

**Plain form.** A recording folder is `product-version`: lower-case letters, digits and hyphens, then a dotted number
(`px4-plane-1.16.2`). Its label is the same text in lower case with spaces as hyphens. A scenario is a lower-case name,
optionally `:key=value` pairs in alphabetical order separated by commas, with no spaces. A value is a lower-case word or
a number written shortest (`0.1`, `3`, not `.1`, `3.0` or `03`). A route is a string of digits without a leading zero.

**Exchanged or inconsistent.** Each side of `comparison.json` states, overall and per scenario, the number of
majority-breached rows (`unsafe.count`) and the median of `worst_m` (`median_worst_m`, to within 0.0051). If these match the
rows, fine. If they match only with the sides exchanged, `swapped`. Otherwise `inconsistent`. `flights`, `introduced`,
`fixed`, `still_unsafe` and `uncertain` must also follow from the rows. All are taken over the rows both releases flew.
`uncertain` lists the keys whose majority differs while either side's repeats disagree. `introduced` and `fixed` list
the other keys whose majority differs, and `still_unsafe` counts rows breached by majority on both sides. No other value
in `comparison.json` is checked. A set of tracks that does not fit its own
rows, by its keys or its errors, is `swapped` if both sets fit the other release, else `inconsistent`. A track's largest error across,
from the fault's start to its end or to the first position loss, may exceed the row's `worst_m` by at most 0.15 m.

## Checks

Status is `ok`, `differs` or `missing`. `missing` means the archive does not hold it. Checks marked *pair* apply to
every route of the pair.

| Check | Group | `ok` when | If it differs | If it is missing |
|---|---|---|---|---|
| `recorder` *pair* | provenance | same `deadreckon` version | blocks verdict, peak, notice, track | |
| `environment` *pair* | provenance | same `python`, `numpy` and `platform` | limits verdict, peak, notice, track | |
| `simulator` *pair* | provenance | same `sim_version`, and it holds a version like `1.2` | blocks everything and cause | same text but no version: blocks cause |
| `target` *pair* | provenance | same `estimator` once `-<own version>` is removed | blocks verdict, peak, notice, track | |
| `defaults` *pair* | provenance | never: format 1 does not hold a release's default settings | | always: blocks cause |
| `dates` *pair* | provenance | never: format 1 holds no flight dates | | always: noted only |
| `overrides` *pair* | settings | same `params` | blocks everything and cause | |
| `limits` *pair* | settings | same `limit_m` and `limit_vertical_m` | blocks verdict | |
| `repeats` *pair* | settings | same `repeats` | blocks verdict, limits peak | |
| `speedup` *pair* | settings | same `speedup` | limits verdict, peak, notice, track | |
| `matched` | settings | both releases have the row | | blocks verdict, peak, notice, track. No other route check is made |
| `mission` | settings | same `replay_sha256` | blocks verdict, peak, notice, track | |
| `flown` | settings | both `flown`, with every repeat | | blocks verdict, peak, notice, track |
| `fault_start` | timeline | fault starts at most 1 s apart | blocks verdict, peak, notice, track | limits verdict, peak, notice, track |
| `place` | timeline | at the fault's start the aircraft are at most 50 m apart across and 20 m in height | blocks verdict, peak, notice, track | limits verdict, peak, notice, track |
| `window` | timeline | the fault lasts equally long, to 1 s | blocks peak, limits track, blocks verdict unless both all breached | limits peak, limits verdict unless both all breached |
| `clock` | timeline | same first sample and same steps over the shorter track | blocks track | nothing more: `tracks` covers it |
| `tracks` | channels | both have a track | | blocks track |
| `position` | channels | neither representative lost its position within the fault window | | blocks peak, limits track, blocks verdict unless both all breached |
| `notice` | channels | both have `noticed_after_s` | | blocks notice |
| `other_flights` | channels | `repeats` is 1 on both sides | | limits peak and notice |
| `agreement` | channels | on each side, all repeats breached or none did | blocks verdict | |

**Where the aircraft was.** `place` uses the true position in the last sample at or before the fault's start. A row
without a track borrows from its release's other tracks on the same route: the median of each coordinate, and of the
fault's start time. This assumes pre-fault trajectories on the same route are comparable.
The archive cannot confirm that assumption for missing tracks. The basis is then `inferred`, else `measured`. With no track on that route the check is `missing` and the basis is null.

**Edges.** A position lost exactly 150 s after the fault starts is inside the fault window. For a row that was not flown,
`position` and `agreement` are `missing`. `flown` already blocks every question there.

## Questions

| Question | Asked of | Meaning |
|---|---|---|
| `verdict` | route | Did the breach verdict change? |
| `peak` | route | Did the largest error across change? |
| `notice` | route | Did it notice the fault sooner? |
| `track` | route | Do the two archived flights differ second by second? |
| `cause` | pair | Is a difference due to the flight code? |

The answer is `blocked` if any check blocks it, else `limited` if any check limits it, else `supported`. `supported`
means the archive can answer the question. It does not say what the answer is.

## Interface

```
paired_evidence.py [ARCHIVE] --out DIR [--check] [--any-archive]
```

ARCHIVE defaults to `DEADRECKON_SITL_ARCHIVE`, then `docs/data/sitl-releases.zip` in the current folder or a folder
above the script. Exit codes: 0 done, 1 `--check` found a difference, 2 usage, write error or no archive, 3 rejected.
Outputs: `comparability.json` and `comparability.html`. As a module: `assess(data, any_archive=False)` takes the zip's
bytes and returns the JSON's content, or raises `Rejected` with `.code`. `render(model)` returns the page.
`find_archive()` returns the default archive or raises `FileNotFoundError`. `main(argv)` returns the exit code.

```
{"format": 1, "tool": "paired-evidence 1",
 "archive": {"sha256", "bytes", "pinned"},
 "thresholds": {"fault_window_s", "start_s", "window_s", "across_m", "height_m", "peak_slack_m"},
 "checks": [{"id", "group", "scope": "pair"|"route", "meaning"}],
 "questions": [{"id", "scope", "text"}],
 "pairs": [{"id", "older", "newer",                 each {"folder", "label", "version", "binary_sha256"}
   "checks": {check: {"status", "older", "newer", "note"}},
   "cause": {"answer", "because": [check]},
   "channels": [{"name", "older", "newer", "of", "note"}],   rows holding the channel; null if format 1 never holds it
   "routes": [{"key", "scenario", "route",
     "checks": {check: {"status", "older", "newer", "note"}},   fault_start and place also have "basis";
                                                                place also has "across_m" and "height_m"
     "questions": {question: {"answer", "because": [check]}}}],
   "summary": {question: {"supported", "limited", "blocked", "blocked_by": {check: routes}, "limited_by": {check: routes}}},
   "route_checks": {check: {"ok", "differs", "missing"}}}]}
```

`because` lists the checks that set the answer, in the order of the table above, and is empty when `supported`.
Pairs are sorted by id. Routes follow the older header's scenario order, then route number, then rows only the newer has.
