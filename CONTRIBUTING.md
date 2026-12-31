# Contributing

**You flew something.** Open a [Test result](https://github.com/Wavighna/deadreckon/issues/new?template=test-result.yml) issue. "It did what we
expected" is useful. [For drone teams](docs/for-drone-teams.md) is the short guide.

**You repeated one of our cases.** Open a [Reproduction](https://github.com/Wavighna/deadreckon/issues/new?template=reproduction.yml) issue, above
all if it did *not* match. We list it in [docs/adoption.md](docs/adoption.md) only if you allow it.

**You have a real flight log.** Run `deadreckon real your.ulg --out numbers.json` and share the numbers. They hold no positions, names or serial
numbers. Don't attach the log itself unless you mean to publish where you flew.

**You found a flaw in ArduPilot or PX4.** Report it to that project first, privately if it could endanger someone. Don't post it here.

**You found a hole in our sandbox or hosted service.** Use GitHub's private vulnerability report if the Security tab offers one. Otherwise open an issue
that says only that you have something to report.

**You're changing code.**

```
pip install -e ".[dev]"
pytest                       # DEADRECKON_SITL=1 adds real autopilots, DEADRECKON_DOCKER=1 adds the sandbox
```

- Published numbers come from a command someone else can run. Don't type them in by hand.
- Never add up navigation-only runs and autopilot flights.
- A change to generated measurements bumps `SIM_VERSION`; a change to scoring bumps `weights.yaml`.
- Nothing here may transmit, or help anyone transmit, a radio signal.
