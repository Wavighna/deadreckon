# Navigation practice results

**Ranked entries: none.** All scenarios and seeds are public. These are simulated outcomes.

## Navigation only

Each row covers the same 100 seeds (0–99). The six rows represent 600 estimator runs.
Scores use weights 0.1.0. Higher scores are better. Distances in metres are horizontal
errors at the end of the drift interval or its matching control interval.
Relative NEES is the mean squared position error normalized by the reported covariance
over that interval, divided by three for the three position axes.
Large values indicate overconfidence. These are sample summaries without confidence
intervals. Small score differences do not establish a winner.

| Scenario | Estimator | Score | CEP50 | CEP90 | Relative NEES |
|---|---|---:|---:|---:|---:|
| [open_sky](../results/open_sky_0-99.json) | loose_ekf | 97.11 | 0.71 | 1.32 | 1.09× |
| [open_sky](../results/open_sky_0-99.json) | monitored_ekf | 97.11 | 0.71 | 1.32 | 1.09× |
| [open_sky](../results/open_sky_0-99.json) | dead_reckoning | 33.31 | 828.86 | 1398.67 | 1.06× |
| [slow_drift](../results/slow_drift_0-99.json) | monitored_ekf | 34.94 | 176.05 | 473.00 | 2514.15× |
| [slow_drift](../results/slow_drift_0-99.json) | dead_reckoning | 33.31 | 828.86 | 1398.67 | 1.06× |
| [slow_drift](../results/slow_drift_0-99.json) | loose_ekf | 32.80 | 451.11 | 682.94 | 46616.21× |

[Replay the benchmark](verify.md) with the following command from the repository root.

~~~sh
deadreckon verify results/open_sky_0-99.json results/slow_drift_0-99.json --max-flights 600
~~~

## Full autopilot simulations

Each cell pools five hover trials from [the initial run](data/hover.json) and five from
[a repeat](data/hover-repeat.json). Seconds without position are shown as median and range.
Missing position prevents measurement of error during that time. A zero breach count
does not establish safety. Different vehicle models and sensor simulations preclude ranking.

| Stack | Condition | Flights | Unavailable (s) | Observed breaches |
|---|---|---:|---:|---:|
| ArduCopter 4.7.3 | control | 10 | 0.0 (0.0–0.0) | 0 |
| ArduCopter 4.7.3 | gps_loss | 10 | 5.4 (5.4–5.4) | 0 |
| PX4 1.17.0 | control | 10 | 0.0 (0.0–0.0) | 0 |
| PX4 1.17.0 | gps_loss | 10 | 8.4 (7.6–8.6) | 0 |

[Mission, exclusions, repeat tolerances and replay](paired-sitl.md).
Regenerate this page with `python3 examples/practice_board.py`.
