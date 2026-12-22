# Method

How the report counts, compares and proposes. The program and its tests were written separately from this text.

## Inputs, all read-only

- `--campaign DIR`: `campaign.json`, `blocks.jsonl` (the ledger, one block a line), `replayed.json`. Any other file there is ignored.
- `--acceptance DIR`: `receipts/BBBB-S-II.json` and `journal.jsonl`. Any other file there is ignored.
- `--out DIR`: where the five outputs go. It must not be, or be inside, either input folder.
- `--target N`: checked runs wanted in each cell, 1 to 100, default 3. `--label TEXT`: names the draw, letters, digits and hyphens only, default `coverage-gap-1`.

Nothing is flown, downloaded or deleted. deadreckon is not imported. Python 3.9 or later, standard library only.

## Words

- **Block**: 25 seeds x 5 slots = 125 runs that share an estimator, weather and fault settings. `run = slot * 25 + index`. Slot 0 is the flight without a fault (**control**). Slots 1 to 4 are faults. 25, 4 and the estimator order come from `campaign.json` (`seeds_per_block`, `faults_per_seed`, `filters`; a block's estimator is `filters[block % len(filters)]`).
- **Seed**: a (block, index) pair, written `NAME/BLOCK/INDEX`. Its five runs share the route and the noise.
- **Published case**: one of the runs in `replayed.json`, written `BLOCK-SLOT-INDEX`.
- **Clean twin**: slot 0 of the same block and index. A receipt for a faulty case also holds a flight of its clean twin.
- **Paired check**: that flight of the clean twin. It is a real run that was checked, but nobody drew it, so it is never part of the sample.
- **Repeated input**: a run whose `replay_sha256` equals that of another run.

## Checks before anything is counted

Every problem found is listed on standard error, at most 40 lines, one per line, each naming the file and the block or case. With any problem the exit code is 1 and nothing is written, not even over an old report.

JSON is strict: a repeated key, `NaN`, `Infinity`, invalid UTF-8 or text that does not parse is a problem.

**campaign.json**: `kind` is `navigation-only`, `state` is `complete`, and `target_blocks * (faults_per_seed + 1) * seeds_per_block` equals `target_runs`.

**Ledger**, for every line:
- `row_sha256` equals the SHA-256 of `json.dumps(row without row_sha256, sort_keys=True, separators=(",", ":"))` in UTF-8. The default `ensure_ascii` applies.
- `block` is a whole number from 0 to `target_blocks - 1`, seen once. After the last line, every block must have been seen.
- `filter` is the block's estimator. `scenarios` holds 5 texts. `unsafe`, `misled`, `false_alarm` are strings of 125 characters 0 or 1. `detection` is 125 characters 0 to 3. `replay_sha256` is 125 strings of 64 lowercase hex digits. `vertical_at_s` is 125 values, each null or a finite number.
- Slot 0 has no fault. Slots 1 to 4 have one to three different fault families. All five share the same `flight` part.

**replayed.json**: every run is listed once and is in the ledger with the same `filter`, `scenario`, `seed`, `replay_sha256`, `unsafe[0]` and `misled[0]`. `code_sha256` equals the campaign's. `failures_replayed` and `safe_runs_replayed` equal the counts of the listed runs that did and did not cross sideways.

**Receipts**, for every `*.json` in `receipts`:
- The name is `{block:04d}-{slot}-{index:02d}.json` for the case inside, and that case is published.
- `sha256` equals the SHA-256 of the receipt without that key, in the same canonical form as a ledger row.
- `format` is 1. In `case`, the `id`, `block`, `slot`, `index`, `run`, `estimator`, `seed` and `scenario` are the ledger's.
- `bound_to` names the SHA-256 of these very input files, under `blocks.jsonl SHA-256`, `campaign.json SHA-256` and `replayed.json SHA-256`.
- `outcome` is `agrees`, `disagrees` or `did not finish`. When it is `agrees`: `error` is null, `problems` is empty, `flights` holds exactly `control`, and also `fault` for a faulty case, each with the right `run`; in each flight `recorded` has the ledger's `replay_sha256`, `unsafe`, `misled`, `false_alarm`, `detection` and `vertical_at_s`, and `command` has that same `replay_sha256`. In receipts the flags are true or false and `detection` is one of `none`, `detected`, `missed`, `alarmed_before_onset`, which are 0, 1, 2 and 3 in the ledger.
- The last `finished` line for that case in `journal.jsonl` has the receipt's `sha256` as `receipt_sha256` and the same `outcome`.

A line in the journal that does not parse, or a `finished` line for a case that is not published, is a problem. A published case with no receipt is not a problem: it is counted as missing.

When `replayed.json` includes `blocks_sha256`, the tool also checks that fingerprint. In block order it hashes the concatenated canonical JSON records after dropping `row_sha256`, `wall_s` and `cpu_s`. It checks that every line is unchanged between passes.

## Strata

A scenario is parts joined by `+`. A part is `family` or `family:setting=value,setting=value`. The last part is always `flight`. A setting that is left out has its default: drift speed 3, jump size 100, replay delay 30, loss lost 5, altitude accel 0.01, gyro_bias size 20, accel_bias size 5, gyro_scale size 1000, gyro_stuck lasts 1, imu_noise times 10, flight gust 1, flight speed 0, flight imu 1. `start` and `length` are never left out. An unknown or repeated family, an unknown or repeated setting, or a value that is not a plain finite number is a problem. The settings of a fault are those that `mix` in `campaign.json` lists for it; those of `flight` are gust, speed, imu, start and length.

- **estimator**: `monitored_ekf`, `loose_ekf`, `dead_reckoning`.
- **condition**, 14 levels: `control` (no fault, imu 1 or less), `control_poor_imu` (no fault, imu above 1), one level for each family flown alone (`drift`, `jump`, `replay`, `loss`, `altitude`, `gyro_bias`, `accel_bias`, `gyro_scale`, `gyro_stuck`, `imu_noise`), `two_faults`, `three_faults`.
- **outcome**, 4 levels: `neither`, `sideways` (`unsafe` only), `height` (`vertical_at_s` is not null, only), `both`.
- **family**: each family in the scenario, alone or not. A run with two families counts in both, so shares add up to more than 1.
- **strength**, 30 levels `FAMILY:low`, `FAMILY:middle`, `FAMILY:high`: runs with that one family only, by thirds of the range the campaign drew from (`mix` in `campaign.json`), on the drawn scale. The settings are drift speed, jump size, replay delay, loss lost, altitude accel, gyro_bias size, accel_bias size, gyro_scale size, gyro_stuck lasts, imu_noise times. With position `p = log(v/lo) / log(hi/lo)` for `log`, `(v-lo)/(hi-lo)` for `even`, the third is `min(2, max(0, floor(3p)))`. A value outside the range is moved to its nearest end first.
- **overconfident**: `yes`, `no` (`misled`). **false_alarm**: `yes`, `no`. **detection**: the four words above.
- **airspeed** (m/s): `by_seed` (exactly 0), `30-45` (any other speed below 45), `45-60`, `60-75`. **imu**: `datasheet` (1 or less), `to_3x` (up to and including 3), `over_3x`. **gust**: `under_0.65`, `0.65-1.4`, `over_1.4`. **start** (s): `60-100`, `100-140`, `140-180`. **length** (s): `20-75`, `75-130`, `130-185`, `185-240`. A value on an inner edge belongs to the upper level, except where "up to and including" says otherwise. Values below or above the listed range go to the first or last level.

Every level is always listed, in this order. One with no run in the campaign has `population` 0 and is **not in the campaign**, which is not a gap.

## Matrix

168 cells: estimator x condition x outcome. Each has `population` (runs in the ledger), `sampled` (published cases whose receipt agrees), `paired` (distinct clean twins checked by an agreeing receipt that are not themselves such published cases), `expected` (see below), `proposed` and `status`:

- `absent`: population 0. `gap`: sampled 0 and paired 0. `paired_only`: sampled 0, paired at least 1. `thin`: sampled + paired below the target. `covered`: the rest.
- When the whole population of a cell is checked, by sampled cases or by twins, it is `covered` even below the target.

## Selection bias

The analysis assumes uniform sampling without replacement **within each outcome**. The published draw includes 300 of the runs that crossed 50 m sideways and 100 of those that did not. Weights adjust for this design. When receipts are missing or disagree, the calculations describe only the agreeing subset and cannot correct selection effects from missing evidence.

T = all runs, U = those that crossed sideways, S = T - U. u and s are the published cases of each kind with an agreeing receipt, n = u + s. For a level with U_l and S_l runs and u_l + s_l = n_l such cases:

- `population_share` = (U_l + S_l) / T; `sample_share` = n_l / n.
- `expected` = u U_l / U + s S_l / S, the count this rule gives on average; `expected_share` = expected / n.
- `design_shift` = expected_share - population_share: bias built into the rule. `chance_shift` = sample_share - expected_share: the luck of this draw.
- `representation` = sample_share / population_share, null when the population is 0.
- `interval` = [lo, hi], from the exact distribution of n_l under the rule: the sum of two independent hypergeometric counts, (U, U_l, u) and (S, S_l, s). lo is the smallest k with P(X <= k) >= 0.025, hi the smallest k with P(X <= k) >= 0.975. `unusual` is true when n_l is outside. These are individual intervals under the sampling design. They do not establish the cause of any discrepancy.
- `weighted_share` = (u_l U / u + s_l S / s) / T: the sample with the rule undone.

For each dimension except family: `distance` = half the sum of |sample_share - population_share|, `design_distance` = half the sum of |expected_share - population_share|. For family and strength the levels do not cover every run, so for strength one more term counts all other runs together, and family has null.

**Rates** compare four measures (`sideways`, `height`, `overconfident`, `false_alarm`) for all runs and for each estimator: `population`, `raw` (the plain share in the sample) and `weighted` (each case weighs U/u or S/s). Null when there is nothing to divide by.

**Effective size** = (sum of weights)^2 / (sum of squared weights) over the n cases.

A quantity that would divide by u = 0 while U > 0, or by s = 0 while S > 0, is null. That includes the weighted rates and the effective size. With no receipts, `interval` is [0, 0].

In the rates, `sideways` and `height` mean every run that crossed that limit, whether or not it crossed the other. `interval` counts cases, not shares.

## Proposed next sample

A list only. It is chosen to fill cells, with the outcome already known from the ledger, so it cannot be used to estimate a rate.

1. **Taken**: every published case and its clean twin, whether or not a receipt exists; their seeds; their inputs' hashes; and the blocks of the published cases.
2. **Eligible**: a run that is not taken, whose seed is not taken, whose hash is not taken, and which is the first of its hash. The first is the lowest (block, run).
3. A cell **needs** `min(target, population) - (sampled + paired)` runs, if that is above 0.
4. Cells that need runs are served from the fewest eligible runs to the most; ties in the order of the matrix (estimator, condition, outcome).
5. In a cell, eligible runs are put in order of the SHA-256 (hex) of `LABEL/BLOCK/RUN`. First those whose block is not yet used by a published case or an earlier choice are taken, in that order. If the cell still needs runs, the others follow in the same order, marked `shares_block`. A seed is never used twice.
6. What a cell still lacks is its **shortfall**. The clean twins that the proposed faulty runs would also fly are not counted here, so flying the proposal can leave less missing than the shortfall says.

The rows are then sorted by block, slot and index.

## Outputs

Written only after every check, each to a new file that then takes the place of the old one. The same inputs, target and label give the same bytes. No time, path or name of a computer is written. Floats are rounded to 9 decimals; -0.0 is written as 0.0. JSON files use `indent=1, sort_keys=True` and end with a newline. CSV files use `\n`.

- `coverage.json`: everything below.
- `coverage-matrix.csv`: the 168 cells, in order, with the columns `estimator,condition,outcome,population,sampled,paired,expected,proposed,status`.
- `next-sample.json` and `next-sample.csv`.
- `report.html`: one file that loads nothing.

```
coverage.json
{format: 1, kind: "coverage-gap", campaign: NAME, target, label,
 inputs: {"campaign.json": SHA, "blocks.jsonl": SHA, "replayed.json": SHA, "journal.jsonl": SHA,
          "receipts": SHA of the lines "NAME SHA-OF-FILE\n" in order of name},
 limits_m: {horizontal, vertical},
 identity: {
   population: {runs, blocks, controls, faulty, seeds, fault_settings, distinct_inputs, repeated_inputs},
   evidence: {published, published_controls, published_faulty, receipts_agree, receipts_disagree, receipts_unfinished,
              receipts_missing, paired_checks, paired_also_published, paired_shared, distinct_runs_checked,
              distinct_inputs_checked, distinct_seeds, distinct_blocks, blocks_with_several, published_with_repeated_inputs,
              already_replayed_by_campaign, effective_size}},
 design: {failures: {population: U, sampled: u, weight: U/u}, others: {population: S, sampled: s, weight: S/s},
          oversampling: (u/U) / (s/S)},
 matrix: {estimators: [...], conditions: [...], outcomes: [...],
          cells: [{estimator, condition, outcome, population, sampled, paired, expected, proposed, status}],
          counts: {absent, gap, paired_only, thin, covered}, runs_in: {gap, paired_only, thin, covered}},
 strata: [{dimension, distance, design_distance,
           levels: [{level, population, sampled, population_share, sample_share, expected, expected_share, design_shift,
                     chance_shift, representation, interval, unusual, weighted_share}]}],
 rates: [{measure, estimator: "all" or an estimator, population, raw, weighted, sampled: how many cases}],
 cases: [{case, block, slot, index, run, estimator, condition, outcome, scenario, seed, receipt, repeated_input}],
 next_sample: {count, rows, shortfalls}}
```

`repeated_inputs` is runs minus distinct inputs. `fault_settings` is blocks times 4. `eligible_in_cell` is counted before anything is chosen. `published_controls`, `published_faulty` and `published_with_repeated_inputs` count all published cases. Counts of runs, seeds, blocks and inputs checked are over agreeing receipts; `paired_checks` counts their clean-twin flights; `paired_also_published` is how many distinct twins are published cases with an agreeing receipt too; `paired_shared` is paired checks minus distinct twins. `already_replayed_by_campaign` is how many of the distinct runs checked are listed in `replayed.json`. In `cases`, `receipt` is `agrees`, `disagrees`, `did not finish` or `missing`, and the order is block, slot, index. `strata` holds, in order: estimator, condition, outcome, family, strength, overconfident, false_alarm, detection, airspeed, imu, gust, start, length.

```
next-sample.json
{format: 1, kind: "proposed-sample", status: "proposal: nothing here has been run", campaign, label, target,
 inputs: as above, count,
 rows: [{case, block, slot, index, run, estimator, condition, outcome, seed, scenario, replay_sha256, clean_twin_run,
         eligible_in_cell, reason, shares_block}],
 shortfalls: [{estimator, condition, outcome, population, checked, wanted, proposed, short}]}
```

`clean_twin_run` is `index` for a fault and null for a control. `reason` is `"P sampled, Q paired, W wanted"`, where W is `min(target, population)`. A shortfall is listed for each cell whose `short` is above 0, in the order of the matrix. `next-sample.csv` has the same columns as `rows`, in that order, with `true`, `false` and an empty cell for null.

An input that is missing or cannot be read is a problem in the inputs. When `campaign.json` or `replayed.json` cannot be used at all, the files after it are not checked in that run.

Exit codes: 0, written, and every published case has an agreeing receipt. 1, a problem in the inputs, nothing written. 2, wrong usage. 3, written, but some published cases have no agreeing receipt; standard output says how many.
