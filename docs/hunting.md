# Hunting for failures

```
deadreckon hunt monitored_ekf --attacks 400 --out hunt
deadreckon reproduce hunt/01-misled-accel_bias.json
```

`hunt` starts from random attacks, shrinks each kind of failure to its simplest and weakest form, checks it
again, and estimates how strong the attack must be. The target is a reference filter, your own class
(`your.module:Class`) or a real autopilot (`px4-copter`, `ardupilot-plane`, `px4-copter@/your/PX4-Autopilot`).
Your own class runs in this process, so only hunt code you trust. Everything is simulated; nothing transmits.

## What it does

1. **Explore.** Draws attacks from every family in `deadreckon attacks`, a third of them two at once, and more
   than half in unusual conditions: turbulence, airspeed, IMU quality or attack length; on ArduPilot also wind.
   Autopilots are also tried with some navigation settings changed. Every attack is flown beside a control: the
   same seed, conditions and settings with nothing wrong.
2. **Shrink.** Takes the mildest failure of each family. Removes every part, condition and setting that isn't
   needed, then weakens what is left until it only just fails. The seed never changes.
3. **Confirm.** A navigation-only case is flown again by the sealed path that rounds use, in a separate process
   that never sees the truth, and must agree. An autopilot case is flown five more times, and the
   count is reported.
4. **Boundary.** Flies a range of strengths on seeds the search never used, so the result isn't biased by having
   been picked for failing.

If a control fails, the attack isn't blamed. Conditions that cause a failure with no attack are a finding of
their own, compared with normal conditions.

**If an autopilot hunt is interrupted**, run the same command again. Every flight's result is written to `flights.jsonl` as it lands, so the hunt continues
where it stopped and only flies again the controls it still needs. It refuses to continue with other settings or another version of deadreckon.
A simulator that is killed from outside stops the hunt without leaving a result, so that flight is flown again too.

## What counts as failing

| | |
|---|---|
| `unsafe` | Error over 50 m across, or 20 m up or down, for at least a second during the attack. `--limit` and `--limit-vertical` change this. |
| `misled` | The same, while the system's own 95% bound said it was within the limit. Worse: nothing downstream could know. |
| `stuck` | Still over the limit in the last ten seconds, after genuine GPS came back. Counted, not hunted. |
| `false_alarm` | Spoofing declared before there was any. Estimators only. |

The limits are ours, not a standard. Losing GPS for minutes makes any inertial system `unsafe` sooner or later;
that is physics, not a defect. `misled` is the one to look at first.

## When a boundary is given

For each strength we count failing flights and give a 95% Wilson interval.

| Verdict | Means |
|---|---|
| `sharp` | Half of flights fail somewhere between `safe_up_to` and `unsafe_from`. Going from under 10% to over 90% failing takes less than a factor of 1.5 in strength. |
| `gradual` | As above, but the change is spread out. **Not a safe limit:** flights fail well below it. Read the rates. |
| `non-monotonic` | A stronger attack failed significantly less often (99% intervals that don't overlap). No boundary is given, because there isn't a single one. |
| `no boundary found`, `no safe strength found`, `undetermined` | The flights don't support a claim. |

`safe_up_to` means "fewer than half of flights failed here, with 95% confidence". It never means safe to fly.
`seeds_that_fail_then_survive_a_stronger_attack` counts single flights that behave non-monotonically, even
if the average doesn't.

The intervals are for each strength alone, and the refinement picks strengths after seeing results, so
treat the ends as estimates. They cover the simulator's own variation, not its difference from a real aircraft.

## Reproducing a case

A case file holds the attack, seed, settings, limits, software versions, result and control. A navigation-only
case also has the SHA-256 of every measurement, and `reproduce` refuses to call it a match if they differ.

| Simulator | Must agree | Allowed difference |
|---|---|---|
| Navigation-only | `unsafe`, `misled`, replay hash | 1 cm, 0.2 s |
| Autopilot | `unsafe`, `misled` | 15 m + 15% of the error, 5 s + 15% of the time |

Autopilots run several threads that your computer schedules, so no two flights are identical. The seed fixes the route
and, on PX4, the GPS noise. A case near its boundary may flip; its `confirmed` line says how often it failed
in repeats. `reproduce` exits with 0 for a match and 2 for a difference.

## Hunts of real autopilots

Two complete hunts on 28 December 2026, each with `--attacks 25 --flights 5`, on an Apple M5. No control failed in either.

| | ArduCopter 4.7.3 | PX4 copter 1.17.0 |
|---|---|---|
| Autopilot flights | 224 | 800 |
| Time | 20 min | 100 min |
| Random attacks that were unsafe | 3 of 25 | 8 of 25 |
| Findings | 2 | 6 |
| Flights that couldn't be flown | 1 | 2 |
| Simulator stalls discarded and flown again | 0 | 42 |

`unsafe` and `misled` are hunted separately, so one weakness is often counted twice. These are the simplest forms that were published, and each was
flown again on its own afterwards and matched:

| Case | What happens | Repeats | Boundary |
|---|---|---|---|
| [ArduCopter, GPS from 5.2 s ago](cases/autopilot/arducopter-replay.json) | 55 m wrong, while its 95% bound said 0.4 m | 5 of 5 fail | not given, see below |
| [PX4 copter, GPS height climbing 0.16 m/s](cases/autopilot/px4-copter-altitude.json) | 22 m wrong in height after 150 s | 5 of 5 fail | between 0.13 and 0.16 m/s |
| [PX4 copter, GPS drifting to 52 m](cases/autopilot/px4-copter-drift.json) | follows it all the way | 5 of 5 fail | between 42 and 52 m |

None of these is a new kind of weakness: the [benchmark](benchmark.md) shows all three, stronger. Both boundaries sit where the lie itself passes our 20 m or 50 m
limit. In other words, the PX4 copter followed a slow enough lie completely.

Replay boundaries aren't given because the results at short delays don't behave as expected, and we haven't worked out whether the autopilots or our simulation
cause that. The full outputs are withheld until we have.

With the autopilot installed: `deadreckon reproduce docs/cases/autopilot/arducopter-replay.json`.

### Fixed-wing hunts: not finished

We stopped on 29 December 2026 for lack of time. Nobody has run these to the end, so there are no fixed-wing findings here.

- **ArduPlane 4.7.3:** the first pass finished: 5 of 25 random attacks were unsafe, and none of its 21 controls. The hunt was stopped while it was
  shrinking and repeating those failures, with 326 results saved. Until that is done they are leads, not findings.
- **PX4 plane 1.17.0:** never started.

To run them yourself, with nothing heavy running alongside:

```bash
deadreckon hunt ardupilot-plane --attacks 25 --flights 5 --workers 4 --out hunt-arduplane
deadreckon hunt px4-plane --attacks 15 --flights 5 --workers 4 --out hunt-px4-plane
```

An earlier ArduPlane attempt the same day was thrown away: our own script killed its simulators, which blanked some results.

## PX4's simulator sometimes stalls

PX4's simulated timers occasionally stop, which silences the barometer, the compass or our GPS receiver. The receiver
module watches for this. Such a flight is discarded for that reason alone, flown again, and counted in
`simulator_stalls_discarded`. We saw it in both releases we test, more often on a busy computer. It is a
fault of the simulation on a desktop, not evidence about PX4 in flight.
