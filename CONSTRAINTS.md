# Constraints

deadreckon is a referee. A change that makes the simulator nicer but the score easier to
fake, harder to reproduce, or harder to plug into is a bad change.

Each rule below is either enforced by a test or marked **not yet enforced**.

## 1. Invariants

| # | Rule | Enforced by |
|---|------|-------------|
| 1 | The estimator never sees truth. `bench` runs it in its own process and sends it one measurement at a time, waiting for each answer. It cannot reach truth or look ahead. | `test_seal.py` |
| 2 | The estimator is never told the seed or the threat. | `test_seal.py` |
| 3 | `truth/`, `sensors/`, `threats/` import nothing from `nav/`, and `nav/` imports nothing from them. Both may use `geo.py` and `types.py`. | `test_seal.py` (AST walk) |
| 4 | Truth does not depend on the estimator. `bench` is open loop: the aircraft flies its route whatever the estimator believes. Closed loop belongs in `env/`, never on the leaderboard. | by construction |
| 5 | Same seed, same bytes. A run is identified by the SHA-256 of its measurement log. | `test_replay.py` |
| 6 | A seed gives the same log alone or inside a batch. | `test_replay.py` |
| 7 | `P` is required. A missing, non-finite or non-positive-definite `P` voids the run. | `test_score.py` |
| 8 | On the same trail, an honest `P` outscores an overconfident one. | `test_score.py` |
| 9 | Threat timing is drawn per seed, so an estimator can't hard-code when to stop trusting GNSS. | `test_sensors.py` |
| 10 | Every report carries the sim version, weights version and replay hashes. | `test_score.py` |

## 2. The interface

```python
class Estimator(Protocol):
    def reset(self, home: GeoPoint, t0: float) -> None: ...
    def update(self, m: Measurement) -> NavSolution: ...
```

It does not grow. New sensors become new `Measurement` types, which an estimator may ignore.

- **Frame:** north-east-down, metres, tangent plane fixed to the Earth at `home`.
- **`q`:** body to NED, `[w, x, y, z]`. Body axes are forward-right-down.
- **`P`:** 3x3, 6x6 or 9x9 covariance, ordered position, velocity, attitude (NED). Only the
  position block is scored, so a stack that exposes position variance alone can still play.
- **IMU:** delta-angle and delta-velocity over `dt`, the form autopilots already use.
- **Starting state:** `reset` gives only home and time. Initial position, velocity and attitude
  arrive as the first measurement (`Align`), with realistic error and its covariance.

## 3. Where the spec conflicted with itself

**Public seeds vs. an unfakeable score.** The simulator is open and deterministic, so anyone
holding a seed can recompute truth. Hiding truth at runtime does not fix that. So there are two
kinds of seed:
- *Practice seeds* are public (0-99). Results are reproducible, self-reported and never ranked.
- *Ranked seeds* are secret 256-bit strings. Publish their hash before a round, have the
  maintainers run submitted **code** on them, then reveal them when the round closes. Anyone can
  then re-check the whole board.

Seeds are therefore hashed strings, not small integers: a 32-bit seed could be brute-forced from
the first few measurements. *The seed format is in place; the commit-reveal round is
**not yet enforced** and has to exist before the first ranked table.*

**Process isolation is not a sandbox.** It stops mistakes and casual peeking. Hostile code can still
read the disk or the process list, so ranked rounds must also run submissions in a container with no
network. **Not yet enforced.**

**The oracle vs. the protocol.** An oracle needs truth, so it can't be an `Estimator`. It will live
inside the scorer.

**"Nothing else" in week one vs. "one recovering".** A trail can only recover if a filter detects
the spoof, so the loose-coupled EKF and a monitored version of it move into week one.

**CEP vs. `--seed 7`.** CEP is a statistic over many flights. One seed gives one miss distance, and
the CLI labels it that way. Use `--runs 100` for a CEP.

**Time-to-hazard can be gamed.** If the hazard is only "the reported bound leaves the corridor", a
filter that reports a tiny bound never reaches it. Definition: the earlier of the *true error* or
the *reported 95% bound* leaving 500 m.

**NEES can be gamed the other way.** Reporting a huge `P` gives a low NEES. Underconfidence is
penalised too, just less.

## 4. Reproducibility

- Random numbers: Philox raw bits, keyed by SHA-256 of (sim version, seed, channel), turned into
  normals by our own code. NumPy does not promise a stable stream for its own normals.
- One stream per sensor channel, so adding a sensor does not change the existing ones.
- Sensor outputs are rounded to integer steps before hashing, which absorbs last-bit differences
  between CPUs. Mismatches remain possible but should be rare; the published log is the reference.
  *So far checked only on Apple silicon; CI covers Linux, Windows and Intel once it runs.*
- Reference estimators are tuned on seeds 1000 and up, never on the published 0-99.
- Any change to generated numbers bumps `SIM_VERSION`. Any change to scoring bumps the version in
  `weights.yaml`. Old numbers are never compared with new ones.

## 5. The ArduPilot test

| # | Rule | Enforced by |
|---|------|-------------|
| 11 | The autopilot is unmodified and pinned to one commit. Downloaded binaries must match a known SHA-256. | `install.py` |
| 12 | The autopilot sees a healthy receiver: a fix every 200 ms, with position and velocity that agree. A flight with over 0.5% late fixes, or any lost log record, is discarded and flown again at half speed. | `test_ardupilot.py` |
| 13 | Every spoofed flight has a control: the same test with the spoofer off. | `run.py` |
| 14 | A report contains everything needed to fly it again, and never the computer's name. | `test_ardupilot.py` |
| 15 | deadreckon's own log messages never count as the autopilot noticing. | `test_ardupilot.py` |

- **Repeatable, not identical.** ArduPilot's simulator runs threads against the wall clock, so rule 5
  (same seed, same bytes) can't hold here. `--repeat` passes when time to unsafe is within 3 s, first doubt
  within 5 s, and worst error within 3 m or 3%. Eight repeats of each test on one Mac stayed within 0.4 s
  and 0.4 m. *Not yet compared between Mac and Linux builds.*
- **Unsafe** is the true error, never the claimed one: over 50 m horizontally or 20 m vertically for one
  second. The user can change the limits, and the report states them.
- **Noticed** means a message expressing doubt, or a GPS innovation test ratio of 1 or more for one second.
- **Closed loop.** The aircraft steers by the false position, so this is never mixed with the benchmark's
  open-loop scores (rule 4).
- The three scenarios differ in kind, not severity. None is tuned to stay just under ArduPilot's
  checks.
- **The edge** (`--find-edge`) bisects one scenario's size knob between a safe 0 and its full strength,
  to the smallest spoof that becomes unsafe. The boundary is reported as a bracket no finer than the
  simulator's own jitter (jump 10 m, drift 0.1 m/s), so it is never claimed more precisely than it is
  known. The predicate is the same `unsafe` as everywhere else, read from true error, never the claim.

## 6. Engineering

- MIT, one package. Runtime dependencies: NumPy and PyYAML. Pillow is optional, for GIFs.
- Python 3.9+, so it installs on a stock Mac. No compiler and no JavaScript build step.
- three.js is vendored, so the viewer works offline.
- Truth, sensors and threats are written over a batch of runs from the start, so 10k parallel
  runs later is a bigger array rather than a rewrite.
- The scorer has `--backend local|http` from day one. Both execute the same function, and the
  server recomputes truth itself, so a request never carries truth.
- `search` sweeps many seeds and reports its own compute cost — wall time, worker count, core-seconds and
  flights per core-second — so a sweep's cost is measured, not guessed, and a sweep to a million is sized
  from the measured rate rather than claimed. It runs the estimator in-process, not through the sealed
  pipe (invariants 1-2), because the code under search is deadreckon's own reference filter, not an
  untrusted entry; it is never used to score a submission. Its "unsafe" is the same true-error test as the
  ArduPilot report, so the two read the same way.
- `regress` diffs two estimator builds over one seed set and names the flights whose safety flipped, so a
  team runs it on every change and fails CI the moment a previously safe flight breaks. `scoreboard`
  renders a self-contained results page — leaderboard, measured cost, methodology, limitations and the
  per-seed replay hashes — entirely from the runs themselves, so a published board carries its own
  reproducible evidence and cannot drift from the numbers it reports.

## 7. Out of scope

- Anything that transmits. Threats are arithmetic on simulated pseudoranges. No RF, no signal
  generation, no SDR support, no receiver-specific attack recipes.
- Gravity beyond J2. The missing J4 term is worth up to 1.2e-4 m/s^2, about 1% of the
  simulated accelerometer bias. Truth and the reference filters share the formula, so the benchmark
  does not test gravity modelling.
- An aerodynamics model. Truth is a consistent 6-DoF trajectory with matching ideal IMU
  increments; estimators can't see forces and moments, so modelling them buys nothing here.

## 8. Schedule

| Week | Ships | Done when |
|---|---|---|
| 1 | strapdown, `slow_drift`, CEP, NEES, GIF | the GIF needs no caption |
| 2 | broadband and pulsed jamming, baro/mag/radalt, drift growth, time-to-hazard | dead reckoning and EKF separate cleanly under jamming |
| 3 | tight EKF, terrain particle filter, oracle, ranked seeds, published table | a stranger reproduces the table from its hashes |
| 4 | ~~ArduPilot SITL~~ shipped early, as a test of the whole autopilot. Still to do: score its EKF3 | its EKF3 has a row in the table |
| 5 | `carry_off`, `altitude_ladder`, `jump`, `replay`, detection latency | each threat breaks at least one reference stack |
| 6 | gymnasium env, 10k+ batch, launch | the four builds in the spec each have a working example |

`open_sky` ships in week one as the control: without it, spoofing error can't be told apart from
the filter's own. `gps_loss` — a total outage, the aircraft coasting on inertial — ships alongside the
`search` sweep as a second failure mode: no false signal to detect, only the question of how far the
navigation drifts before the fix returns and whether the filter admits its growing uncertainty.
