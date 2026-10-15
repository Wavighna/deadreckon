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

## Check both archives before tagging

Run from the repository root with Python 3.9+ on PATH as `python`, Bash and a fresh output directory. Use a clean checkout so older packages cannot be mixed into the build.

```sh
python -m pip install build twine
python -m build
python -m twine check dist/*
bash deploy/verify_distributions.sh dist package-evidence
```

The script installs the wheel and source archive in separate temporary environments. Each uses pip 23 or later to retain the installed archive digest. The release checker runs isolated Python outside the checkout. It checks archived FilterPy comparisons in both directions, a self-comparison, incomplete legacy traces and a byte change to a private copy of the evidence. The expected decisions are regression, regression, pass, inconclusive and invalid. The first two must have nine and two affected pairs respectively.

Each environment saves the five reports and a receipt under `package-evidence/`. The checker follows regression evidence pointers into the archived recordings and requires both distributions to produce identical report bytes. The altered-input case is an intentional negative test. These checks replay saved estimator evidence and do not fly simulators. Both the clean-install and release workflows retain the reports separately from the distributions.
