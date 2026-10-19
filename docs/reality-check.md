# What changed on recorded flight sensors?

A retuned reference filter finished 30 seconds without GPS a median **20.11 m** from the withheld receiver fix, versus **0.13 m** for the branch that kept receiving GPS. This comparison covers the ten windows in which the filter accepted the fix at cutoff, from three recordings. Two additional windows from a fourth recording started with a rejected fix. They remain in the full results below.

This is an offline test of deadreckon's loose EKF. The onboard PX4 estimator did not run this experiment. The reference is a receiver measurement with error of its own. Neither this test nor the simulator establishes a failure in an aircraft.

## Reproduce it

From a checkout containing this report, use Python 3.9 or later with the SITL extra. The command fetches the four original public recordings from PX4 into a temporary directory. Only the summary is saved. If you already have the files named by their log IDs, replace `--download` with `--cache DIRECTORY`.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install '.[sitl]'
python examples/flight_check.py --download --out checked.json
```

[Reproduction script](../examples/flight_check.py) · [Source IDs, checksums and exclusions](data/flight-sources.json) · [All measurements and per-log results](data/flight-comparison.json) · [Analysis code](../deadreckon/bench/real.py)

The script checks file length and SHA-256 before parsing. The checker compares each recording in both modes, the pooled summaries and the simulated summaries. Recording IDs and order, derived settings, seeds, window counts, rejected fix counts and starting state counts must match exactly. For published distances the tolerance is the larger of 5 cm and 0.1%. For fractions and timing it is 0.001. A mismatch exits nonzero. Keep raw logs private because they can contain locations and hardware identifiers.

## Data selection

The recordings come from [PX4 Flight Review](https://review.px4.io/browse), credited to PX4 under the CC BY licence linked there. Analysis and summaries are ours. We used the public index as retrieved on 28 December 2026. Exact log IDs in the manifest freeze the sample even as the index changes. We do not redistribute raw logs.

An initial feasibility check on shorter logs found missing GPS topics, large logging gaps and very little time beyond the 90 s warm-up. We therefore took the first ten distinct vehicle identifiers in index order with hardware PX4_FMU_V6X, quadrotor, release v1.16.x, duration 165–300 s, flight modes [2] and no logged errors. This convenience sample favours flights with quieter logs. Three exceeded the 70 MB per-file download limit. Three more had no vehicle GPS position topic. All four remaining recordings had MAV type 2, hardware-in-the-loop disabled in the log, 161–251 s reported airborne and median IMU rates near 200 Hz. These indicators support a hardware origin without independently authenticating the uploader. One log had an estimated 7.1% of IMU integration time missing even though its longest sample interval was only 12.5 ms.

## Method

1. Start from the first valid receiver position and velocity and nearby logged attitude. Convert [PX4 GPS fields](https://github.com/PX4/PX4-Autopilot/blob/v1.16.0/msg/SensorGps.msg) to local NED coordinates. Use the logged GPS delay. Check fix type, timestamps, velocity, accuracy and finite sensor readings. Bridge short IMU gaps with the next sample. Reject IMU gaps over 200 ms.
2. Run the reference filter for 90 s. Copy its state. One branch keeps GPS and the other receives only IMU readings for 30 s. At each endpoint compare both predictions to the same receiver fix before the uncut branch consumes it. Restart each window from the continuously updated branch. Require a fix within 0.5 s of **each** endpoint. Land status is a provenance check, not a filter on windows.
3. Run again with a second noise model using the recorded PX4 parameters, a 10 ms mapping assumption and the receiver's reported speed uncertainty. This is a sensitivity test. It does not reproduce PX4's filter. The check found the same six derived noise settings in all four recordings. We refuse to pool different settings.
4. Repeat the withholding experiment on eight simulated 450 s routes, seeds 1–8, both at the default IMU quality and with tenfold IMU errors. Simulated fixes are estimated from pseudoranges. The simulation has different motion, fix rate, receiver and IMU. Windows from the same log are correlated.

## Results including every complete window

| Source and reference filter | Windows | Already rejecting GPS | Fixes rejected | 10 s | 20 s | 30 s | Uncut at 30 s |
|---|---:|---:|---:|---:|---:|---:|---:|
| Recorded, default | 12 | 12 | 97.8% | 3,786.9 m | 4,701.4 m | 5,720.4 m | 5,720.4 m |
| Recorded, retuned | 12 | 2 | 16.4% | 1.9 m | 11.9 m | 25.3 m | 0.15 m |
| Simulated, default IMU | 96 | 0 | 0.0% | 0.6 m | 0.9 m | 1.4 m | 0.67 m |
| Simulated, IMU ×10 | 96 | 89 | 89.8% | 2,059.4 m | 2,306.0 m | 2,569.2 m | 2,569.2 m |
| Simulated, retuned, IMU ×10 | 96 | 0 | 0.0% | 1.9 m | 5.9 m | 13.1 m | 0.54 m |

Distances are horizontal only. The data files match recordings by SHA-256 regardless of row order. Distances are medians across windows and include pre-existing error. Rejection rates pool fix epochs. An accepted fix at cutoff does not guarantee an accurate initial state. In the retuned branch the fourth recording still rejected 93.3% of eligible fixes. Its median at 30 s was 12,302 m even with continuing GPS. Short IMU gaps, frame alignment, imperfect timing and a noise model mismatch are all possible contributors. We did not infer a cause.

**Agreement.** Giving this filter an overly optimistic noise model can coincide with repeated rejection of GPS in both the simulator and recordings. Changing the model reduced rejections in both.

**Disagreement.** Retuning did not restore the fourth log, and the simulated tenfold-error model gave shorter 30 s distances than the accepted-start recorded sample. Even the ten accepted-start recorded windows had a median reported 95% radius of 79.36 m. All ten were inside it. This sample is too small for calibration or population claims.

## Independent validation still needed

A future check needs permissioned aircraft logs and a separately time-synchronised reference such as survey-grade position with documented accuracy. Record firmware IDs, antenna and IMU lever arms, clock offsets, dropouts, mode and sensor calibration. Declare routes and tolerances in advance. Compare clean and software-withheld branches on the same records with a reserved set of vehicles. Report per-aircraft outcomes, uncertainty, exclusions and disagreement. Keep all changes to recorded data offline. No transmission or real interference is required.

The earlier [surface-vehicle pilot](data/reality-check.json) used [a PX4 example recording](https://github.com/PX4/PX4-Autopilot/tree/v1.17.0/docs/assets/flight_log_analysis/plot_juggler). It is a separate historical result and is excluded from the aircraft comparison.

## Check the published arithmetic

From the repository root, run `python3 examples/check_flight_summary.py --check`. This checks the summary tables and exercises deliberately corrupted inputs. It does not rerun the estimator on raw flight logs.
