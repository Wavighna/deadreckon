# Metrics

Current scoring reports include the score, its per-phase inputs and a `diagnostics` object. The six archived practice reports predate this field. Diagnostics explain a
result. They never change the score, so `weights.yaml` keeps its version.

**Conventions**

- Samples are at 1 Hz: `t = 1, 2, 3... 450` s. Every time is therefore known to one second, and an
  event that comes and goes between two samples is not seen.
- `null` means unknown or not determined by the data. It never means zero.
- A whole section is `null` when it does not apply to the threat.
- Horizontal means north-east. Error is estimate minus truth.

## Score inputs: `phases`

| Field | Meaning |
|---|---|
| `cep50`, `cep90` | Percentile of the horizontal miss over flights, at the last second of the phase |
| `anees` | Mean 3D position NEES over every second of the phase; 3 is honest |
| `outside_95` | Share of seconds with 3D NEES above the 95% chi-square limit; 0.05 is honest |

## Sending flags

`make_request` takes `(hash, p, P)` or `(hash, p, P, flags)` for each flight, and the two can be mixed.
`flags` is one integer per second, using the bits in `deadreckon.Flags`. Only `SPOOF_DETECTED` is an alarm;
`COASTING` alone is not.

Leave flags out, or pass `None`, if you don't have them. That flight counts as `flags_unknown` and is
left out of the alarm denominators. A partly filled list is refused. Check `flags_unknown` before
comparing two entries, since withholding flags could hide missed detections.

## `drift_rate`

The least-squares slope, in m/s, of horizontal error against time during a GPS outage. An outage is the
longest unbroken run of epochs with fewer than 4 satellites, and must last at least 30 s. It is read from
the measurements themselves, not the threat's name. The section is `null` if no flight has one.

- `per_flight`: outage start and end, `slope_mps`, and `r2`.
- `mean_mps`, `mean_ci95_mps`: mean over `flights_fitted`, with a Student-t interval. One flight has no
  interval.

Inertial error usually grows faster than linearly, so the slope depends on how long the outage was. A low
`r2` says a straight line is a poor summary. Don't extrapolate it.

## `corridor`

When the aircraft can no longer be trusted to be inside a 500 m corridor. For each flight:

- `true_error_s`: first second with horizontal error over 500 m.
- `reported_bound_s`: first second when the major radius of the reported horizontal 95% ellipse,
  `sqrt(5.991 * largest eigenvalue of P_NE)`, is over 500 m.
- `earlier_s`: the earlier of the two. This is the time-to-hazard in CONSTRAINTS.md. Using both means a
  filter can't avoid the hazard by reporting a tiny bound.

Times count from the start of the flight, not from the onset of the threat. `null` means it did not happen
by `censored_at_s`, the end of the flight. For each of the three, `left` is the share of flights that
left the corridor and `time` is the time to do so, with the other flights right-censored.

## `spoof_detection`

The full navigation benchmark measures detection on `slow_drift`. The window starts immediately
after the last clean sample and includes the final second of the impaired phase. Latency is
measured from the end of the clean phase. The first affected 1 Hz sample has latency one second.

| Outcome | Meaning |
|---|---|
| `detected` | The alarm was raised (went from off to on) inside the window. `latency_s` is the time from onset. |
| `missed` | No alarm in the window. An alarm after the spoofer let go is still a miss. |
| `alarmed_before_onset` | The alarm was already on at the onset and was never raised again. It is a false alarm, not a detection, and has no latency. |
| `unknown` | No flags were supplied. |

The first three are given as rates over the flights with known flags, and add up to 1.

`latency` covers detected and missed flights. A missed flight is right-censored at the length of its
window: all we know is that detection would have taken longer. An average over detected flights alone would
flatter a filter that catches only the easy ones, so the summary is a Kaplan-Meier median. It is `null`
when too few flights were detected to know the median.

Onset is when the threat starts, not when its effect becomes noticeable. `slow_drift` begins with zero
offset, so some of its latency is unavoidable.

## `false_alarms`

Reported for `open_sky`, where every spoof alarm is false.

- `flights_with_alarm`: share of flights with at least one alarm. This is the figure to compare.
- `alarms_raised`, `per_hour`: off-to-on changes, per hour of `exposure_hours`. Exposure leaves out time when
  the alarm was already on, because it can't be raised again then.
- `time_in_alarm`: mean share of the flight spent in alarm. It exposes an alarm that is raised once and
  never cleared.

## `calibration`

For each phase, how often the truth lies inside the reported horizontal ellipse at nominal levels of 50, 90,
95 and 99%. `observed` well below `nominal` is overconfident; well above is underconfident. The share is
taken within each flight, then averaged over flights. `outside_95` above differs: it is 3D and pools every
second.

## 95% intervals

The flight is the independent unit. Seconds within one flight are strongly correlated, so treating them as
separate samples would give intervals that are far too narrow.

| Quantity | Interval |
|---|---|
| Share of flights | Wilson |
| Calibration | Wilson on the number of flights, treating each flight as one trial; conservative |
| Mean drift rate | Student-t over flights |
| Median time | Kaplan-Meier with a log-log interval; an end that the data don't determine is `null` |
| Alarms per hour | Poisson (Byar's approximation); too narrow if alarms come in bursts |

They describe variation between seeds of this simulator, not between the simulator and a real aircraft. They are
pointwise: with many of them, expect some to miss.

## Not available: NIS

Normalised innovation squared needs the innovation (measurement minus prediction) and its covariance at
each update. `NavSolution` has only position, velocity, attitude, `P` and flags, and the interface does not grow
(CONSTRAINTS.md section 2). Recomputing innovations from the outputs would mean guessing the filter's
measurement model and noise, so the report says `"nis": {"available": false}` instead of giving an estimate.
NEES and calibration test the same honesty, against truth.

## What is refused

A run is void if `p`, `P` or `flags` has the wrong shape or type, `P` is not symmetric or positive definite,
any value is not finite, a flag is negative, a replay hash differs, or a seed appears twice.
