# deadreckon

**Ground truth for navigation that has to work when GPS lies.**

![An ArduPlane simulation. The aircraft follows its mission by its own reckoning while its true position slides hundreds of metres away.](docs/ardupilot_slow_drift.gif)

deadreckon flies the real ArduPilot software in simulation, feeds it false GPS data, and writes a
report: where the aircraft was, where it believed it was, when navigation became unsafe, and whether
the autopilot noticed.

Install from GitHub in a fresh virtual environment. A PyPI release is pending.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install git+https://github.com/Wavighna/deadreckon.git
deadreckon ardupilot
```

This flies ArduPlane through a slow GPS drift and opens the report. In the
[example report](docs/example-report.html) (download it and open it in a browser), ArduPlane 4.7.3 is
50 m off about 70 seconds after spoofing begins and 496 m off at worst, all while claiming to be accurate to
half a metre. It raises no alarm until the genuine signal comes back.

**Needs** Python 3.9+ on Linux or macOS (on Windows, use WSL). The first run fetches ArduPilot 4.7.3:

- Linux on x86-64 downloads the official simulator, 7 MB, and checks its hash.
- Anything else, including every Mac, builds it from source once. That needs git and a C++ compiler
  (`xcode-select --install` on a Mac) and about 2 GB. It took 2 minutes on an Apple M5.

After that a test takes about 30 seconds.

**PX4** gets the same tests: `pip install 'deadreckon[sitl] @ git+https://github.com/Wavighna/deadreckon.git'`, then `deadreckon px4`. The first run builds
PX4 1.17.0 from source. [How the two differ](docs/autopilots.md), and why you shouldn't rank them.

For a paired GPS-loss experiment on **ArduCopter 4.7.3 and PX4 1.17.0**, follow the
[clean build and replay guide](docs/paired-sitl.md). It includes a clean control for each
stack and reports missing position separately from position error.

## Test your own aircraft's setup

```
deadreckon ardupilot --vehicle copter --params my.param --mission my.waypoints
```

`--params` takes the file your ground station saves. Settings that decide how the aircraft navigates
and reacts (`EK3_*`, `FS_*`, `AHRS_*` and similar) are applied. Calibration, wiring and tuning are left
out, because they describe hardware the simulated airframe does not have. `--mission` takes a QGC
WPL 110 waypoint file.

Settings matter. With `--scenario altitude_drift`, ArduPlane's defaults shrug the attack off, because
height comes from the barometer. Set `EK3_SRC1_POSZ` to 3, so that height comes from GPS, and the same
attack puts it 107 m from its believed height without a warning.

| Scenario | What the GPS does | ArduPlane | ArduCopter |
|---|---|---|---|
| `slow_drift` | walks sideways, up to 3 m/s, with matching velocity | unsafe after about 70 s, 496 m off, **not noticed** | unsafe after about 70 s, 495 m off, **not noticed** |
| `jump` | moves 300 m at once | noticed at once, still unsafe after 4 s | noticed at once, still unsafe after 10 s |
| `altitude_drift` | climbs, up to 0.5 m/s | safe | safe |

ArduPilot 4.7.3, default settings. "Unsafe" means more than 50 m off horizontally or 20 m vertically for
a second; change it with `--limit` and `--limit-vertical`. Each run also flies the mission without
spoofing, as a control.

## Repeat someone else's test

A report contains the whole test. Anyone can fly it again and compare:

```
deadreckon ardupilot --repeat report.html
```

ArduPilot's simulator is not exact to the last bit, so results match closely rather than exactly. Over
eight repeats of each spoofed test, on one Mac, the time to unsafe varied by at most 0.4 s and the worst error
by at most 0.4 m. A flight in which your computer fell behind is thrown away and flown again more slowly,
so a busy machine does not change the answer.

Reports include your parameters and your mission's coordinates if you supplied them. The page says so
when it does.

## Find the edge

`--find-edge` bisects a scenario's size to find the smallest spoof that makes navigation unsafe:

```
deadreckon ardupilot --scenario jump --find-edge
```

An edge only means something if the autopilot resists below it, so deadreckon also measures how much of
the false offset was believed. ArduPlane 4.7.3 on default settings has no such edge for a sudden jump.
It hesitates for a few seconds, then takes on the whole false offset, whatever its size:

| GPS jump | 5 m | 15 m | 30 m | 47 m | 56 m | 150 m |
|---|---|---|---|---|---|---|
| Settled position error | 4.8 m | 14.8 m | 29.8 m | 46.9 m | 55.9 m | 150.0 m |

One flight each. An earlier version of this page said jumps up to about 47 m were "shrugged off". That was
wrong: they were believed in full, and only looked safe because the default limit is 50 m.

## What it does and does not tell you

The autopilot is the real, unmodified ArduPilot code. The aircraft, sensors and GPS receiver are
simulated, and the false data is well formed: position and velocity agree, and the receiver looks
healthy. So the report shows how ArduPilot's *software and settings* respond to false GPS. It does not show
whether your particular receiver could be spoofed, and a "safe" result covers only the scenario flown.

Nothing here generates or transmits a radio signal.

**Found something you did not expect?** [Tell us](docs/for-drone-teams.md).

---

# Benchmark your own estimator

The other half of deadreckon scores navigation filters you write yourself, in its own fast simulator.

![Two filters fly the same spoofed route. One drifts away while claiming metre accuracy. The other notices, admits growing doubt, and recovers.](docs/slow_drift_seed7.gif)

Both filters fly the same route while a spoofer slowly walks GPS off course. Orange follows the
lie: at its worst here it is 824 m off while claiming under 10 m. Green notices, stops listening,
says how unsure it is (the circle), and recovers when the real signal returns.

```
deadreckon bench --threat slow_drift --seed 7 --viz
```

## Plug in your estimator

```python
class Estimator(Protocol):
    def reset(self, home: GeoPoint, t0: float) -> None: ...
    def update(self, m: Measurement) -> NavSolution: ...
    # NavSolution(p, v, q, P, flags): P is required, not optional
```

`m` is an `Align` (once, first), an `Imu` (50 Hz) or a `Gnss` (1 Hz pseudoranges and range rates).
Positions are north-east-down metres from `home`. [examples/my_estimator.py](examples/my_estimator.py)
is a complete one in 20 lines, and [examples/filterpy_ekf.py](examples/filterpy_ekf.py) connects a third-party library, FilterPy:

```
deadreckon bench --seed 7 --estimator examples/my_estimator.py:ConstantVelocity
```

To debug, step through a run yourself. Truth opens only once the run is over:

```python
from deadreckon.env import Env

env = Env("slow_drift", seed=7)
est.reset(env.home, 0.0)
for m in env:
    solution = est.update(m)
env.truth_log["p"]
```

## Results

[Practice benchmark](docs/benchmark.md) · [Download the offline atlas](https://github.com/Wavighna/deadreckon/releases/download/practice-deadreckon-1/atlas.html) · 1,000,000 navigation-only runs across 200,000 seeds, with a separate full autopilot comparison.

Recheck the evidence locally with the [practice score audit](tools/score-audit/README.md),
[recording review](tools/real-log-review/README.md), [paired release viewer](tools/paired-viewer/README.md)
and [resumable replay runner](tools/acceptance/README.md).

The [coverage review](tools/coverage-gap/README.md) found that the 400 replays left 56 groups containing 39,499 runs unchecked. Explore [how weights affect the practice scores](tools/score-sensitivity/README.md) and [how much individual recordings affect the GPS comparison](tools/log-robustness/README.md).

[Compare eight autopilot builds](docs/sitl-releases.md) across 960 recorded simulator flights. Repeats disagreed on three routes. The [comparability review](tools/paired-evidence/README.md) also flags all 40 PX4 plane pairs because their starting positions differ.

[Compare both practice scenarios and the separate ArduCopter and PX4 hover trials](docs/practice.md).

100 flights, practice seeds 0-99, 450 s each. The spoofer starts between 90 and 150 s, pulls the
position away for 210-270 s, then lets go.

`slow_drift`

| | Score | Before: CEP50/90 | NEES | Spoofed: CEP50/90 | NEES | After: CEP50/90 | NEES |
|---|---|---|---|---|---|---|---|
| `monitored_ekf` | 34.9 | 0.7 / 1.3 m | 1.05x | 176.0 / 473.0 m | 2,514x | 0.8 / 483.9 m | 247x |
| `dead_reckoning` | 33.3 | 98.3 / 182.6 m | 1.07x | 828.9 / 1398.7 m | 1.06x | 1258.4 / 2186.5 m | 1.04x |
| `loose_ekf` | 32.8 | 0.7 / 1.3 m | 1.05x | 451.1 / 682.9 m | 46,616x | 721.2 / 1181.0 m | 58,906x |

`open_sky`, the control: same flights, nobody interferes

| | Score | Before: CEP50/90 | NEES | Middle: CEP50/90 | NEES | After: CEP50/90 | NEES |
|---|---|---|---|---|---|---|---|
| `loose_ekf` | 97.1 | 0.7 / 1.3 m | 1.05x | 0.7 / 1.3 m | 1.09x | 0.7 / 1.3 m | 0.95x |
| `monitored_ekf` | 97.1 | 0.7 / 1.3 m | 1.05x | 0.7 / 1.3 m | 1.09x | 0.7 / 1.3 m | 0.95x |
| `dead_reckoning` | 33.3 | 98.3 / 182.6 m | 1.07x | 828.9 / 1398.7 m | 1.06x | 1258.4 / 2186.5 m | 1.04x |

- **CEP50 / CEP90**: the radius holding 50% / 90% of horizontal misses at the end of the phase.
- **NEES**: actual squared error over claimed. 1x is honest; 100x means errors ten times larger
  than claimed.
- **Score**: accuracy times honesty, so neither can buy the other. Weights are in
  [weights.yaml](deadreckon/score/weights.yaml).

What this shows:

- **The standard EKF is fooled on nearly every flight and keeps reporting metre accuracy.** When the real signal
  returns, its own outlier gate rejects it.
- **The monitored EKF usually recovers, but not always.** It raised no false alarms in 100 clean
  flights and caught every spoof, in 14 s at the median. The gentlest ones took minutes, and by then
  its fallback was contaminated: in 12 of 100 flights it never got back, and was confidently wrong.
- **The single score hardly separates the three under `slow_drift`.** Those 12 flights dominate the
  monitored filter's average NEES. Read the columns, not just the score; the formula may change
  before the first ranked table.

Reproduce it with `deadreckon bench --seed 0 --runs 100`. Full reports with replay hashes are in
[results/](results).

## Look for failures nobody described

```
deadreckon hunt monitored_ekf --attacks 400 --out hunt
deadreckon reproduce hunt/01-misled-accel_bias.json
```

It tries random combinations of faults beside clean controls, shrinks each failure to its weakest form, and gives a boundary only when
the flights support one. It works on your own filter, ArduPilot and PX4. [How it works](docs/hunting.md).

## Fly a very large campaign

```
deadreckon campaign run --out big --runs 1000000      # stop and start it as you like
deadreckon campaign verify --out big                  # replays a random sample the slow, sealed way
deadreckon campaign report --out big
```

[docs/campaign.md](docs/campaign.md) has our own run: what it found, what it cost and how to check it.

## Search many flights

Each seed is a different route, wind and timing, so a sweep shows how often a filter fails:

```
deadreckon search --threat gps_loss --estimator monitored_ekf --runs 100
```

It counts a flight as unsafe if the true horizontal error passes the limit (50 m) for a second while the
threat is active. That is not the same as never recovering, which `bench` shows in its "After" columns.
These are fast navigation-only simulations, not autopilot flights.

## Compare two versions of your estimator

```
deadreckon regress --threat slow_drift --baseline loose_ekf --candidate monitored_ekf --runs 200
```

```
Baseline unsafe: 200/200   Candidate unsafe: 191/200
Introduced 0 new failure(s); fixed 9; net -9.
  newly passing seeds: 100001, 100032, 100113, 100121, 100144, 100161, 100169, 100179, 100194
```

Both sides accept your own code as `package.module:Class` or `file.py:Class`. With
`--fail-on-regression` the command exits non-zero when a flight that used to be safe fails, for CI.

Use the [offline release explorer](docs/release-explorer.md) to step through two versions on the same clock and inspect altitude, horizontal error and confidence bounds. The included sample has 18 paired simulations. Run the [recovery check](docs/recovery-gate.md) to find cases where both versions fail but only one recovers. Use [deadreckon decision](docs/release-decision.md) to combine both checks with an offline audit and get one CI exit code.

To stop a pull request that makes navigation worse, use the [release gate](docs/release-gate.md). It is a GitHub Action, keeps a replay of
every new failure, and also compares two ArduPilot or PX4 builds.

## Is any of this like a real aircraft?

We tested a reference filter on four recorded quadrotor flights. The [recorded-sensor comparison](docs/reality-check.md) covers 12 windows and explains where simulation disagreed. An earlier surface-vehicle pilot is separate. Run `deadreckon real your.ulg` to check a PX4 log of your own.

## Host it for a team

An optional web page with a queue, stored results and access control, using the same scoring code: [docs/hosting.md](docs/hosting.md). There is no public copy.

## A results page you can host

`deadreckon scoreboard --runs 100 --out scoreboard.html` writes the reference results, method, limits and
replay hashes as one HTML file. [docs/scoreboard.html](docs/scoreboard.html) is an example.

## Why trust the number

- Your estimator runs in its own process and gets one measurement at a time. It never receives
  truth, the seed or the threat name, and can't look ahead.
- A run is identified by the SHA-256 of its measurements. The scorer recomputes truth from the seed
  and refuses a submission whose hash differs.
- `--backend http` sends the same request to a remote scorer (`deadreckon serve`) running the same code.

**These are practice results.** The simulator is open, so anyone with a public seed can work out the
truth. Ranked rounds use secret seeds, revealed afterwards, and a sandbox: [docs/rounds.md](docs/rounds.md). They are built and
rehearsed, but no public round has been held. [The threat model](docs/threat-model.md) says what cheating is still possible.
[CONSTRAINTS.md](CONSTRAINTS.md) has the full rules, the reasoning and the schedule.

## Status

Early. [docs/status.md](docs/status.md) lists what is done, partial, blocked and not started, with evidence. Nobody outside the project
has reproduced a result yet: [be the first](docs/adoption.md).

## Development

```
pip install -e ".[dev]"
pytest                      # DEADRECKON_SITL=1 pytest also flies ArduPilot
deadreckon bench --seed 7 --estimator loose_ekf --estimator monitored_ekf --gif out.gif  # needs Chrome
```

MIT. Bundles [three.js](https://threejs.org) r170, also MIT, and two parameter files from
[ArduPilot](https://ardupilot.org), which stay under the GPL ([NOTICE](deadreckon/ardupilot/data/NOTICE)).
ArduPilot itself is downloaded or built on your machine, not bundled.
