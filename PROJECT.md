# Project

**Mission.** An open, independent crash-test lab for navigation when GPS lies. A drone team connects its
autopilot, runs many simulated GPS and sensor failures, and gets a reproducible answer to three questions:

1. How does our system fail?
2. Under what conditions does it fail?
3. Did our latest software change make it safer?

**Where things stand:** [docs/status.md](docs/status.md) marks every requirement DONE, PARTIAL, BLOCKED or
NOT STARTED, with evidence. Nothing counts as done because a command or a page about it exists.

**Rules** are in [CONSTRAINTS.md](CONSTRAINTS.md). Three matter most:

- All interference is simulated. Nothing here transmits.
- Navigation-only simulations and full autopilot simulations are never added together.
- A published number comes from a run that finished, never from an estimate.

**Two kinds of test**

| | Navigation-only | Autopilot in the loop |
|---|---|---|
| Runs | an estimator on recorded measurements | the real ArduPilot or PX4 program |
| Speed | many flights per second | tens of seconds per flight |
| Repeats | to the last bit of input | closely, within stated tolerances |
| Code | `env/`, `nav/`, `bench/`, `lab/` | `ardupilot/`, `sitl/` |
