# Benchmark

Two separate tests, never added together. The first flies complete autopilots. The second runs only the navigation filter, thousands of times faster,
in a much simpler simulator. A number from one says nothing about the other.

**All of it is simulation, on public seeds.** Nobody has shown these failures on a real aircraft here. These are practice results: anyone can tune to
public seeds. No ranked round has been held, so there is no ranked table.

## Real autopilots: {FLIGHTS} complete flights

Each cell is 5 routes, each flown 3 times, and counts a route by the majority of its flights. Unsafe means the autopilot's reported position was
over 50 m wrong across, or 20 m in height, for a second during the 150 s fault. "Off" is the worst error of the middle route.

{AUTOPILOTS}

How to read it:

- **Compare columns of the same autopilot, not ArduPilot with PX4.** They fly different simulated aircraft and sensors: [why](autopilots.md).
- Five routes is few. 0 of 5 still allows a true failure rate of up to about 52% (95% interval), and 5 of 5 one as low as 48%.
- "0 unsafe" after losing GPS isn't a pass. A copter that says it has no position and lands somewhere is being honest, not staying on course.
- "Said it had no position" can be temporary. Error counts again as soon as the autopilot claims a position.
- Default settings, no wind, clean sensors. Your settings can change every cell.

**Did a newer release change anything?** ArduPilot 4.6.3 to 4.7.3 and PX4 1.16.2 to 1.17.0: no route went from safe to unsafe or back in a way its repeats agreed on.
With GPS lost, the PX4 plane drifts by a different amount each time it flies the same route, from 31 to 147 m, so three routes changed verdict without
their repeats agreeing. They count as neither. One thing did change on all five routes: after 5 s, PX4 1.17.0's plane says it has no position, and 1.16.2's never does.
[Every number](data/release-comparisons.txt).

Flown on GitHub's own Linux machines on 28 December 2026 by [this run](https://github.com/Wavighna/deadreckon/actions/runs/52399628036), whose log is public.
Every flight: [data/benchmark-autopilots.json](data/benchmark-autopilots.json). Repeat one column with
`deadreckon gate record --autopilot ardupilot-copter --runs 5 --repeats 3 --seed 1 --out mine`.

## Reference filters: {RUNS}

These three are deliberately simple and exist to be measured against. The mix of faults was fixed before the runs and is not a forecast of how often
faults happen, so the percentages compare filters and don't predict anything about flying. Brackets are 95% intervals.

{REFERENCES}

Method, hardware, cost, and failure rates by fault strength: [campaign.md](campaign.md). The older 100-seed practice scoreboard, which scores accuracy rather than failures, is
[scoreboard.html](scoreboard.html).

## Put yours in

Your filter: `deadreckon gate record --estimator yours.py:Filter --out mine`. Your autopilot build: add `--autopilot ardupilot-copter@/path/to/arducopter`.
Send the results through a [Test result](https://github.com/Wavighna/deadreckon/issues/new?template=test-result.yml) issue. They'll be listed as reported by you, not verified by us.
