# Offline audit of the paired filter comparison

**The candidate failed the horizontal release check.** Rejecting GPS fixes that disagree with the inertial solution resolved 12 horizontal failures and introduced 20, all in the faulty-IMU scenario. This audit covers the original horizontal-only records. It cannot evaluate altitude or establish real flight safety.

From a fresh repository checkout, extract [the original horizontal records](data/horizontal-pair.zip) into an empty `recorded/` folder with the command below. See [release gate](release-gate.md) for the workflow.

Archive SHA-256 is `99642fc3455d540594863edafed5ebaf2610562e77c4e6ab4bfa1ada2eab2ec1`.

The data are 320 synthetic, navigation-only trials: 8 scenarios, 20 seeds and 2 versions of one reference filter.
*Before* is `Ungated`, which believes every GPS fix. *After* is `FilterpyEKF`, the same filter with a rejection gate.
No autopilot or real aircraft was involved.

```
python3 -m zipfile -e docs/data/horizontal-pair.zip .
python3 examples/audit_pair.py recorded            # the tables below, then the checks
python3 examples/audit_pair.py recorded --check    # checks only, plus a test of the audit itself
```

[The script](../examples/audit_pair.py) uses only the Python 3.9 standard library, runs in one process, only reads the
recordings and does not import `deadreckon`. It exits 0 if every check passes, 1 if one fails and 2 if the files can't be read.

## What this means for an engineering team

- **The gate trades one weakness for another.** With a badly biased IMU and genuine GPS, the old filter stayed within
  4 m. The new one passed 50 m about 22 s after the fault began in every flight, and ended 21 to 41 km away.
- **It does not recover.** The fault ended 47 to 139 s before the end of these flights, yet each flight's largest error
  is its final one. Slow drift shows a similar pattern: 17 of 20 flights end more than 50 m off, up from 5.
- **It misjudges its own error.** In those 20 failures the filter's claimed 95% radius at the end was 434 to 972 m.
- **The gate does help against sudden lies.** Median peak error fell from 301 to 110 m for the 300 m jump and from 1080 to
  110 m for the replay. "Wrong and sure of it" fell from 80 flights to 49, although all 20 faulty-IMU flights joined that group.
- **The benefit is to turn a lie into a GPS outage.** After the change, the jump, replay and GPS-loss scenarios have the same
  peak error and failure time on all 20 seeds. The remaining failures there are inertial drift, which a gate can't fix.
- **Don't decide on the overall +5 points.** It averages +100 points in one scenario with -10 to -25 in three others.
  The interval includes zero, but the faulty-IMU regression is not in doubt.

A sensible next step is a way to regain GPS after a long run of rejections, tested on both the faulty-IMU and slow-drift
scenarios. Accepting GPS again too readily would bring back the spoofing failures.

## Overall result

A flight is unsafe if its true horizontal error stays above 50 m for one second.

| Version | Unsafe | Wilson 95%, flights independent | Whole seeds resampled 95% | Wrong and sure of it |
|---|---|---|---|---|
| Before | 95/160 (59.4%) | 51.6% to 66.7% | 56.9% to 61.3% | 80/160 |
| After | 103/160 (64.4%) | 56.7% to 71.4% | 56.2% to 71.2% | 49/160 |

| Direction | New failures | Fixed | Unsafe in both | Safe in both | Change |
|---|---|---|---|---|---|
| Before to after | 20 | 12 | 83 | 45 | +5.0 points |
| After to before | 12 | 20 | 83 | 45 | -5.0 points |

The whole-seed 95% interval for the change is -0.6 to +10.0 points. The exact McNemar p-value is 0.2153. It treats the 32
changed flights as independent, which they are not, because each seed flies the same route in every scenario. A sign-flip test on
whole seeds gives 0.1344. The conclusion is the same: the overall change alone is inconclusive.

By seed, the net change was +1 unsafe flight for 14 seeds, 0 for one, -1 for four and -2 for one. All 12 fixes come from
only six seeds: 200000, 200005, 200006, 200013, 200015 and 200019.

## Evidence by scenario

Each row is 20 paired flights. Intervals resample seeds.

| Scenario | Unsafe before | Unsafe after | New | Fixed | Change, points (95%) | McNemar p | Wrong and sure, before to after |
|---|---|---|---|---|---|---|---|
| Clean control | 0/20 | 0/20 | 0 | 0 | 0 (0 to 0) | 1 | 0 to 0 |
| Slow drift | 20/20 | 20/20 | 0 | 0 | 0 (0 to 0) | 1 | 20 to 19 |
| GPS lost | 15/20 | 15/20 | 0 | 0 | 0 (0 to 0) | 1 | 0 to 0 |
| 300 m jump | 20/20 | 15/20 | 0 | 5 | -25 (-45 to -10) | 0.062 | 20 to 0 |
| Faster drift, stopping at 300 m | 20/20 | 18/20 | 0 | 2 | -10 (-25 to 0) | 0.5 | 20 to 10 |
| Replay of 20 s ago | 20/20 | 15/20 | 0 | 5 | -25 (-45 to -10) | 0.062 | 20 to 0 |
| Altitude drift | 0/20 | 0/20 | 0 | 0 | 0 (0 to 0) | 1 | 0 to 0 |
| Faulty IMU | 0/20 | **20/20** | **20** | 0 | +100 (+100 to +100) | 0.0000019 | 0 to 20 |

An interval of zero width means every seed agreed, not that the result is certain. For 0/20 the Wilson interval is 0 to 16.1%,
and for 20/20 it is 83.9 to 100%.

Horizontal error, in metres:

| Scenario | Median peak before | Median peak after | Median paired change (95%) | Median final before | Median final after | Ending over 50 m, before to after |
|---|---|---|---|---|---|---|
| Clean control | 1.8 | 1.8 | 0 (0 to 0) | 0.8 | 0.8 | 0 to 0 |
| Slow drift | 531.0 | 793.4 | +291.6 (+236.5 to +343.1) | 11.2 | 793.4 | 5 to 17 |
| GPS lost | 109.8 | 109.8 | 0 (0 to 0) | 0.8 | 0.8 | 0 to 0 |
| 300 m jump | 300.7 | 109.8 | -190.4 (-240.7 to -146.3) | 5.3 | 0.8 | 0 to 0 |
| Faster drift, stopping at 300 m | 300.6 | 211.9 | -89.0 (-172.4 to -23.3) | 5.3 | 0.9 | 0 to 2 |
| Replay of 20 s ago | 1079.9 | 109.8 | -975.8 (-1048.5 to -910.6) | 19.3 | 0.8 | 5 to 0 |
| Altitude drift | 2.4 | 10.4 | +8.6 (+1.5 to +11.3) | 1.5 | 10.4 | 0 to 0 |
| Faulty IMU | 2.5 | 28,223.6 | +28,221.4 (+27,299.7 to +32,742.5) | 0.9 | 28,223.6 | 0 to 20 |

Slow drift is unsafe in 20 of 20 flights on both sides, so the verdict count hides that its typical peak error got worse.

The five jump fixes and five replay fixes are the same five seeds with the same after-change errors. Treat them as five routes seen
twice, not ten separate confirmations.

### The answer depends on the limit

This counts flights whose peak error passed each limit, without the one-second rule.

| Limit, m | Before | After | New | Fixed | Change, points |
|---|---|---|---|---|---|
| 25 | 100 | 122 | 22 | 0 | +13.8 |
| 40 | 98 | 114 | 21 | 5 | +10.0 |
| **50** | 95 | 103 | 20 | 12 | +5.0 |
| 60 | 93 | 97 | 20 | 16 | +2.5 |
| 75 | 93 | 97 | 20 | 16 | +2.5 |
| 100 | 90 | 85 | 20 | 25 | -3.1 |
| 200 | 82 | 55 | 20 | 47 | -16.9 |
| 500 | 31 | 40 | 31 | 22 | +5.6 |

The overall change switches sign, but there are at least 20 new failures at every limit.

## What was checked

All 16 checks passed.

| Check | Result |
|---|---|
| Same settings | Same simulator version, 50 m limit, scenarios and seeds |
| Missing or repeated flights | None: 160 + 160 = 320, one per scenario, seed and version |
| Grouping by seed | All 20 seeds have all 8 scenarios on both sides |
| Identical inputs | The SHA-256 input hashes match in 160 of 160 pairs |
| Reused inputs | None: 160 distinct hashes per side |
| Verdicts against recorded peak error | All 320 agree, and all 320 trials were flown without a crash |
| Clean controls | 40 of 40 safe, no alarms, largest error 2.93 m; before and after identical on all 20 seeds |
| Failed-flight replays | Exactly the 95 and 103 unsafe flights, with none missing or extra |
| Replays against verdicts | All 198 agree with their failure time, phase peaks and final error |
| Same route in both versions | True position and fault times match in all 83 flights replayed on both sides |
| Same route across scenarios | One route for each of the 20 seeds, which supports resampling by seed |
| `new-failures.json` | Exactly the 20 new failures, each identical to its copy in `after/replays.json` |
| `comparison.json`, recomputed | All 424 values match |
| `comparison.json`, resampled intervals | All 18 agree within sampling error |
| Both directions | Mirror images, and 95 + 20 - 12 = 103 |
| The audit itself | Caught 10 of 10 kinds of damage made to copies held in memory |

Notes on the arithmetic:

- The first run of this audit failed one check. The package rounds the normal quantile to 1.959964 and the audit uses the
  exact value, so Wilson bounds differ by about 2 in a billion. The audit now allows 1 in 100 million on those bounds.
- `comparison.json` estimates its intervals from 2,000 random resamples. For the unsafe share the audit computes the exact
  resampling distribution instead. For median error it draws 4,000 resamples of its own. Stored ends must fall within five
  standard errors of these, so a very small alteration to an interval could go unnoticed.

## Limitations

- **This checks the records, not the simulator.** Nothing was flown again. Matching hashes show that the two versions were
  recorded against the same input, provided the hashes were written honestly. The raw inputs are not in the folder, so
  the hashes can't be recomputed. The files are not signed.
- **Safe flights have less evidence.** Replays exist only for unsafe flights. The 122 safe verdicts rest on the
  recorded peak error, which was at or below 50 m in every case.
- **Replays are coarser than the verdicts.** They are at 1 Hz and rounded to 0.1 m, while verdicts use 5 Hz. The recorded peak is up to 13.61 m
  above the replay's. Claimed radius was checked only for consistency, and NEES could not be recomputed.
- **Altitude is not judged.** The verdict is horizontal only, so "0 unsafe" for altitude drift says nothing about height error.
- **Spoof detection was not tested.** Both versions score 0 of 100, but neither [filter](../examples/filterpy_ekf.py) ever
  sets the spoofing flag. For the same reason, "no false alarms" is not an achievement.
- **The overall share depends on the scenario mix.** Eight chosen scenarios count equally. That is not how often such faults
  happen in service.
- **Twenty seeds, one severity per scenario.** The intervals cover variation between simulated routes only, not other faults,
  tuning, vehicles or the gap between simulation and flight. They are not corrected for making many comparisons.
- **The cause is inferred.** The code and the errors fit a filter that keeps rejecting good GPS, but the recordings do not log
  which fixes were rejected.
- **The definitions are shared.** The arithmetic is independent, but the meaning of each field and the 50 m, one-second rule
  come from the project's own code and documents. The three `report.html` files were not audited.

## The 20 new failures

All are `gyro_bias:size=200+accel_bias:size=20`. Peak error after the change equals the final error in every row.

| Seed | Fault on, s | Fault off, s | Unsafe at, s | Peak before, m | Peak and final after, m | Claimed 95% radius at end, m |
|---|---|---|---|---|---|---|
| 200000 | 134 | 390 | 156.6 | 2.50 | 30,947 | 502 |
| 200001 | 122 | 340 | 144.2 | 2.44 | 27,822 | 515 |
| 200002 | 135 | 403 | 156.8 | 3.01 | 27,068 | 472 |
| 200003 | 111 | 357 | 132.8 | 2.86 | 38,816 | 606 |
| 200004 | 143 | 402 | 164.8 | 2.82 | 24,186 | 440 |
| 200005 | 117 | 341 | 139.0 | 3.25 | 27,754 | 556 |
| 200006 | 128 | 392 | 149.8 | 2.96 | 35,263 | 553 |
| 200007 | 132 | 372 | 153.8 | 1.64 | 29,205 | 493 |
| 200008 | 108 | 334 | 130.0 | 2.09 | 35,111 | 632 |
| 200009 | 94 | 333 | 115.8 | 2.03 | 41,040 | 689 |
| 200010 | 100 | 353 | 121.8 | 2.05 | 28,625 | 614 |
| 200011 | 125 | 353 | 146.8 | 3.00 | 26,507 | 518 |
| 200012 | 114 | 352 | 136.2 | 2.46 | 26,220 | 541 |
| 200013 | 97 | 312 | 119.0 | 2.07 | 29,379 | 649 |
| 200014 | 94 | 311 | 116.2 | 2.41 | 37,684 | 972 |
| 200015 | 147 | 400 | 169.4 | 2.54 | 21,034 | 434 |
| 200016 | 116 | 366 | 138.2 | 1.54 | 25,258 | 519 |
| 200017 | 106 | 351 | 128.4 | 3.94 | 27,712 | 674 |
| 200018 | 132 | 345 | 153.8 | 3.28 | 27,537 | 487 |
| 200019 | 93 | 312 | 115.2 | 2.93 | 34,543 | 697 |

## Files audited

SHA-256 of each file, as read:

```
f2e896d4c3e72e2e2fae08f4d7264830c8d9bf80f152f79c588e2ab769e1b1b3  before/recording.json
c2f5d3abea9e7c0c627068565b633c3d10aba5cff47214c47c038ec06e1f2dd7  after/recording.json
48e544069e9ae52c8514a951b378ec25722a63a450be31374933a7cd88f2463a  before/replays.json
dcc115c17c5c4b929c17cba52632819ddb254b382b02446ca79cdfff4a4eec0e  after/replays.json
cd81bdd811fabd85b6a9a69f1397c107261c54595307c754340ac380b4a97a40  forward/comparison.json
4876dba305e55e2bd2ae92235930624d4b578181dbaed693321997623a80a78b  forward/new-failures.json
```
