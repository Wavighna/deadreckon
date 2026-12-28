# Is the simulator anything like the real thing?

Status: **partial.** One real log has been compared. It is a boat's, not an aircraft's. Nothing here proves that a simulated
failure happens to a real vehicle.

## What was compared

| | |
|---|---|
| Log | `sample_log_boat_testing_2022-7-28-13-31-16.ulg`, 8 minutes, published by the PX4 project [in its source](https://github.com/PX4/PX4-Autopilot/tree/v1.17.0/docs/assets/flight_log_analysis/plot_juggler) (BSD 3-Clause) as a log-analysis example |
| SHA-256 | `304d21d591f3bf78c002eede98ae307a4674bbad76493b68ebc0639375bc9749` |
| Hardware | a real PX4 FMU v5 autopilot with its own IMU and GPS. Vehicle type 10, a surface rover. Up to 5 m/s, typically under 1 m/s |
| Reference | the receiver's own fixes, with a typical reported accuracy of 0.9 m. **There is no independent truth** |

A log can't tell you the truth, so GPS is withheld instead. Our reference filter runs on the log's IMU and fixes. Every 30 seconds a copy is cut
off from GPS, and its drift is measured against the fixes it did not see. The same code does the same to simulated flights.

```
pip install 'deadreckon[sitl]'
deadreckon real sample_log_boat_testing_2022-7-28-13-31-16.ulg --runs 6
```

## What came out

| | Good fixes refused | Median drift after 10 s | 20 s | 30 s | Drift at 30 s inside the filter's 95% radius |
|---|---|---|---|---|---|
| **Real**, filter as shipped | 96% | 2205 m | 2304 m | 2402 m | 0 of 13 |
| **Real**, with PX4's noise settings | 0% | 4.4 m | 12.9 m | 30.3 m | 12 of 13 |
| Simulated, as shipped, normal IMU | 0% | 0.7 m | 1.0 m | 1.5 m | 96% of 72 |
| Simulated, as shipped, IMU 10 times worse | 96% | 2587 m | 2725 m | 2859 m | 0% of 72 |
| Simulated, PX4's noise settings, IMU 10 times worse | 0% | 1.9 m | 5.9 m | 12.5 m | 100% of 72 |

Numbers: [data/reality-check.json](data/reality-check.json). The noise settings are the ones PX4 had in this log, converted to this filter's units.
They were chosen before looking at results.

**Agrees.** Our campaign found that a filter told its IMU is better than it is becomes so sure of itself that it rejects good GPS, permanently. The same
filter does that on this real log. Give it honest noise settings and it stops, in both. That both columns say 96% is a coincidence; the pattern is the finding.

**Disagrees.** The simulator's default IMU is a tactical-grade unit, far better than this autopilot's. Real drift after 30 s was 20 times the default
simulation's, and still more than twice that of an IMU 10 times worse. **Don't read our navigation-only drift figures as those of a hobby or
commercial autopilot.** With PX4's settings the simulated filter was too cautious (100% inside a 95% radius), and the real one was about right (92%, from 13 windows).

## What this can't tell you

- One log, one vehicle, 13 windows that share a calibration. It is not a sample of anything.
- A boat on water, not an aircraft: slow, with waves. The simulated flights are a fixed-wing at over 30 m/s. Some of the drift gap is that, not the IMU.
- The receiver's error counts as ours, about 1 m. 6% of IMU samples were missing from the log and were bridged.
- No attack is involved. This compares loss of GPS and the filter's health, not spoofing. Real spoofing logs are the open gap.
- It tests our filter on real sensors. It doesn't test PX4's own filter.

## What would settle more

Set in advance, so the result can't pick the test:

1. **Real aircraft, no attack.** [UAV-SEAD](https://huggingface.co/datasets/jzx5496/uav-flight-anomaly-dataset) (real PX4 multirotors, CC BY 4.0) has flights labelled Normal and
   Global Position. Take every outdoor flight with 5 minutes or more of 3D fixes and an IMU logged at 85 Hz or more, run the command above on each, and report all of them,
   including those that can't be read. *Agreement* means that the simulated median drift at 30 s, with the IMU multiple fixed beforehand from
   half of the flights, falls within a factor of two of the other half's.
2. **Real spoofing.** The [UAV Attack Dataset](https://ieee-dataport.org/open-access/uav-attack-dataset) (Whelan and others) has PX4 1.11.3 logs of live GPS spoofing and jamming made
   in a shielded facility. It needs a free IEEE account, and its licence has to be read first. Compare whether PX4 flagged the attack and when, with the same attack
   shape in our PX4 simulation.
3. **Hardware you control.** Log a flight with an RTK receiver as truth. Withhold or alter GPS in software, on the recorded log. **Never transmit anything.**

If you have a log to share, see [CONTRIBUTING.md](../CONTRIBUTING.md). `deadreckon real` writes no positions, names or serial numbers.
