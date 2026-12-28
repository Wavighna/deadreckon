# Releasing

**`pip install deadreckon` doesn't work yet.** The project isn't on PyPI (checked 28 December 2026). The package itself is ready: the
`clean install` workflow builds it, installs it in empty Python 3.9 and 3.13 containers, runs it, and keeps the files with their hashes.
It also builds and flies both autopilots on a blank machine. What's missing is one step that only the account owner can do:

On PyPI, open Your account > Publishing and add a pending publisher: project `deadreckon`, owner `Wavighna`, repository `deadreckon`,
workflow `release.yml`, environment `pypi`. No password or token goes in the repository.

For each release:

1. Wait for CI to pass on `main`. It flies ArduPilot on Linux and macOS and repeats the published report.
2. Set `version` in `pyproject.toml` and `deadreckon/__init__.py`, commit, then tag it: `git tag v0.1.0`
   and `git push origin v0.1.0`. The workflow tests, builds and publishes.
3. In a fresh environment, run `pip install deadreckon && deadreckon ardupilot`.
