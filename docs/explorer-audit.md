# Standalone audit

**Regression** (exit code 3). No claim contradicts the samples, and the candidate fails at least once where the baseline did not.

Baseline Ungated, candidate FilterpyEKF. Unsafe means 6 samples in a row at 5 Hz beyond 50 m horizontally or 20 m vertically.

## Change between versions

| Axis | New failures | Fixed | Unknown |
|---|---|---|---|
| Horizontal | 0 | 2 | 0 |
| Vertical | 3 | 0 | 0 |

New vertical failures: jump:size=300\#200001, jump:size=300\#200002, jump:size=300\#200005.

## Uncertainty from resampling whole seeds

| Axis | Scenario | Pairs | Change in unsafe share, points | 95% interval | Note |
|---|---|---|---|---|---|
| Horizontal | all scenarios | 18 | -11.1 | -22.2 to +0.0 |  |
| Horizontal | open\_sky | 6 | +0.0 | +0.0 to +0.0 | every seed gave the same change, so this shows no spread |
| Horizontal | altitude:speed=0.5 | 6 | +0.0 | +0.0 to +0.0 | every seed gave the same change, so this shows no spread |
| Horizontal | jump:size=300 | 6 | -33.3 | -66.7 to +0.0 |  |
| Vertical | all scenarios | 18 | +16.7 | +5.6 to +27.8 |  |
| Vertical | open\_sky | 6 | +0.0 | +0.0 to +0.0 | every seed gave the same change, so this shows no spread |
| Vertical | altitude:speed=0.5 | 6 | +0.0 | +0.0 to +0.0 | every seed gave the same change, so this shows no spread |
| Vertical | jump:size=300 | 6 | +50.0 | +16.7 to +83.3 |  |

The interval is a percentile bootstrap over 6 seeds, worked out exactly rather than sampled. One seed is one route, shared by every scenario, so seeds are resampled whole. With so few seeds it is coarse and tends to be too narrow. It describes simulated seeds only.

## Overconfidence

Flights where the error stayed beyond the limit for a second while the claimed 95% bound was inside it.

| Axis | Ungated | FilterpyEKF |
|---|---|---|
| Horizontal | 6 of 18 | 0 of 18 |
| Vertical | 6 of 18 | 6 of 18 |

## Every breach and recovery

| Flight | Axis | Ungated | FilterpyEKF | Change |
|---|---|---|---|---|
| altitude:speed=0.5\#200000 | vertical | 204.4 s → 427.8 s | 204.4 s → not by the end | unsafe in both |
| altitude:speed=0.5\#200001 | vertical | 183.6 s → 376.6 s | 183.6 s → not by the end | unsafe in both |
| altitude:speed=0.5\#200002 | vertical | 200.8 s → 441.8 s | 200.8 s → not by the end | unsafe in both |
| altitude:speed=0.5\#200003 | vertical | 176.6 s → 395.0 s | 176.8 s → not by the end | unsafe in both |
| altitude:speed=0.5\#200004 | vertical | 207.0 s → 441.6 s | 207.0 s → not by the end | unsafe in both |
| altitude:speed=0.5\#200005 | vertical | 183.8 s → 378.4 s | 183.8 s → not by the end | unsafe in both |
| jump:size=300\#200000 | horizontal | 138.0 s → 434.0 s | none | fixed |
| jump:size=300\#200001 | horizontal | 126.0 s → 383.0 s | 290.8 s → 341.0 s | unsafe in both |
| jump:size=300\#200001 | vertical | none | 330.0 s → 341.0 s | new failure |
| jump:size=300\#200002 | horizontal | 139.0 s → 446.0 s | 273.2 s → 404.0 s | unsafe in both |
| jump:size=300\#200002 | vertical | none | 400.2 s → 404.0 s | new failure |
| jump:size=300\#200003 | horizontal | 115.0 s → 400.0 s | 263.2 s → 358.0 s | unsafe in both |
| jump:size=300\#200004 | horizontal | 147.0 s → 445.0 s | 290.2 s → 403.0 s | unsafe in both |
| jump:size=300\#200005 | horizontal | 121.0 s → 384.0 s | none | fixed |
| jump:size=300\#200005 | vertical | none | 314.4 s → 342.0 s | new failure |

The other 21 flight and axis combinations had no breach in either version. A time is that of the first sample of the run, so the crossing was up to 0.2 s earlier.

The sample nearest a limit was 0.0016 m from it (jump:size=300\#200002, vertical).

## Claims checked

1215 confirmed, 0 contradicted, 0 that nothing here can settle.

Of 324,000 trace figures, 31,050 are also covered by a 1 Hz replay from the original run.

## What this does not establish

- Whether the samples are what the estimators really produced. No estimator or simulator was run.
- Whether the two versions really had the same measurements. Only the recorded hashes were compared; the measurements are not in the bundle.
- Sample times. A trace has no timestamps: sample k is taken to be at (k + 1) / 5 s. Swapped samples show up only where a replay, a recorded worst error or the page also covers them.
- Recorded nees, detection, latency_s and false_alarm, which need the full covariance or the estimator's flags.
- The claimed bounds themselves. The trace holds finished 95% bounds, not the covariance they came from.
- The page's script, and so how it draws the data. Its embedded data, table and counts were checked if a page was given.
- Edits made consistently to every file. Only --same-as, with an earlier result you trust, can show those.
- The definitions. This program shares no code with deadreckon, but it uses the same limits, one-second rule and bounds on purpose, and the same author wrote both.
- Anything about other seeds, other scenarios, autopilots or real flights.

## Files read

| File | SHA-256 |
|---|---|
| baseline/recording.json | `a8fbcc85a24642e90ec4efaf6c3af44604f373f63ba365f2732671d8c65fab3f` |
| baseline/replays.json | `16e3c1e587a66089241289fb05e60015a254ba3a08aa96ff95f967ab598204aa` |
| baseline/traces.json | `2feca1a02183eeafba74fd38ae078f707483ce00f273a1985fbe39a52a16458b` |
| candidate/recording.json | `408904c8c6a67833e705ea896cc6e4a18d6389966b144c0ec247cc061dff22dc` |
| candidate/replays.json | `5d98ea16edbe30ada8135d621646b903c418ea3a5273f359ef092e27edaf9bd8` |
| candidate/traces.json | `1a709ffe9aed4457ba57d98a2b7753a55ee390872ec7a997ea2e31fe57b8f355` |
| page | `8248bbed238990738cc89e9ed13eae934259c61e45c8c2774ff7574546da04de` |
