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

Knowing a 300 m jump breaks navigation is less useful than knowing the smallest jump that does. Add
`--find-edge` and deadreckon bisects the spoof's size down to that boundary and writes a report for it:

```
deadreckon ardupilot --scenario jump --find-edge
```

On ArduPlane 4.7.3 with default settings, this finds that a sudden GPS jump of **about 47 m is shrugged
off, but by about 56 m navigation becomes unsafe** — the point where a glitch stops being rejected and
starts being believed. `--find-edge` works on `jump`, `slow_drift` (drift speed) and `altitude_drift`,
and takes about ten flights. The boundary is reported as a bracket, since the simulator is not bit-exact.

Run it with `--params` to find the edge for your own aircraft's settings, and compare it with a teammate's.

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
is a complete one in 20 lines:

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

100 flights, practice seeds 0-99, 450 s each. The spoofer starts between 90 and 150 s, pulls the
position away for 210-270 s, then lets go.

`slow_drift`

| | Score | Before: CEP50/90 | NEES | Spoofed: CEP50/90 | NEES | After: CEP50/90 | NEES |
|---|---|---|---|---|---|---|---|
| `monitored_ekf` | 34.9 | 0.7 / 1.3 m | 1.05x | 176.0 / 473.0 m | 2,514x | 0.8 / 483.9 m | 247x |
| `dead_reckoning` | 33.3 | 98.3 / 182.6 m | 1.07x | 828.9 / 1398.7 m | 1.06x | 1258.4 / 2186.5 m | 1.04x |
| `loose_ekf` | 32.8 | 0.7 / 1.3 m | 1.05x | 451.1 / 682.9 m | 46,616x | 721.2 / 1181.0 m | 58,906x |

`open_sky`, the control: same flights, nobody interferes

| | Score | Before: CEP50/90 | NEES | Spoofed: CEP50/90 | NEES | After: CEP50/90 | NEES |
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

## Search many flights

Each seed is a different route, wind and spoof timing, so a sweep of seeds measures how often a filter
fails, and on which conditions. Point it at a spoof (`slow_drift`) or at a dead-stop outage (`gps_loss`):

```
deadreckon search --threat slow_drift --estimator monitored_ekf --runs 1000
```

It flies each seed, flags the ones where true horizontal error passes the limit (50 m) for at least a
second during the spoof, and writes the failing seeds and the compute cost. Measured on a 10-core laptop:
**240 flights of the monitored EKF took 49 s on 5 workers — about 1 flight per core-second**, and 95% of
them went transiently unsafe as the slow drift pulled them off course before the filter reacted. At that
rate a million flights is **a few hundred core-hours** — roughly 280-420 in our runs, depending on worker
count and machine load; the workload is memory-bound, so more cores finish sooner but cost more core-hours.
That is tens of wall-hours on a laptop. deadreckon does not run a full million for you — it reports the
measured rate so you can size a sweep to your own hardware and budget.

"Unsafe" here is the same moment-to-moment test as the ArduPilot report — the error crosses the limit —
which is not the same as never recovering; many of these filters do recover once the real signal returns.
Over `gps_loss`, for instance, the monitored EKF drifts past the limit while the satellites are gone but
snaps back to under a metre once they return, where plain dead-reckoning keeps drifting for good.

## Run it on every change

Connect your own estimator (`package.module:Class` or `file.py:Class`) and diff a new build against the
one before it — the same seeds through both, reporting which flights the change broke and which it fixed:

```
deadreckon regress --threat slow_drift \
  --baseline you.nav:ReleasedFilter --candidate you.nav:CandidateFilter --runs 1000 --fail-on-regression
```

```
Baseline unsafe: 118/1000   Candidate unsafe: 109/1000
Introduced 3 new failure(s); fixed 12; net -9.
  newly failing seeds: 100411, 100750, 100932
```

With `--fail-on-regression` it exits non-zero the moment a flight that used to be safe starts failing, so
it drops straight into CI: run it on every commit and the build goes red when a change makes navigation
worse, with the exact seeds to replay.

## A scoreboard you can host

```
deadreckon scoreboard --threat slow_drift --runs 100 --out scoreboard.html
```

generates one self-contained HTML page — a leaderboard of the reference estimators, the measured compute
cost, the methodology, the limitations, and the replay hashes to reproduce every row. Nothing on it is
hand-entered; it is built from the runs themselves, so it can't drift from the numbers. Drop it on any
static host (GitHub Pages, say) to make it a live board. A generated example is in
[docs/scoreboard.html](docs/scoreboard.html).

## Why trust the number

- Your estimator runs in its own process and gets one measurement at a time. It never receives
  truth, the seed or the threat name, and can't look ahead.
- A run is identified by the SHA-256 of its measurements. The scorer recomputes truth from the seed
  and refuses a submission whose hash differs.
- `--backend http` sends the same request to a remote scorer (`deadreckon serve`) running the same code.

**These are practice results.** The simulator is open, so anyone with a public seed can work out the
truth. A ranked table needs secret seeds, revealed after each round. That isn't built yet.
[CONSTRAINTS.md](CONSTRAINTS.md) has the full rules, the reasoning and the schedule.

## Status

The ArduPilot test covers three spoofing scenarios on plane and copter, and can bisect each to the edge
where navigation breaks. The benchmark covers
`slow_drift`, a `gps_loss` outage and an `open_sky` control, with CEP and NEES scoring, a `search`
sweep that measures how often a filter fails and at what compute cost, and a `regress` diff that gates
CI on newly introduced failures, and a `scoreboard` page you can host. Jamming, other sensors, a tight EKF, a terrain particle
filter, an oracle, PX4 and a gymnasium env are not here yet.

## Development

```
pip install -e ".[dev]"
pytest                      # DEADRECKON_SITL=1 pytest also flies ArduPilot
deadreckon bench --seed 7 --estimator loose_ekf --estimator monitored_ekf --gif out.gif  # needs Chrome
```

MIT. Bundles [three.js](https://threejs.org) r170, also MIT, and two parameter files from
[ArduPilot](https://ardupilot.org), which stay under the GPL ([NOTICE](deadreckon/ardupilot/data/NOTICE)).
ArduPilot itself is downloaded or built on your machine, not bundled.
