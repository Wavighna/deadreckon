# Releasing

Once, by the owner of the accounts:

1. Create an empty public GitHub repository called `deadreckon`, then from this folder:

   ```
   git init -b main && git add . && git commit -m "deadreckon 0.1.0"
   git remote add origin https://github.com/YOUR_NAME/deadreckon.git
   git push -u origin main
   ```

2. On PyPI, open Your account > Publishing and add a pending publisher: project `deadreckon`, your GitHub
   user name, repository `deadreckon`, workflow `release.yml`, environment `pypi`.

For each release:

1. Wait for CI to pass on `main`. It flies ArduPilot on Linux and macOS and repeats the published report.
2. Set `version` in `pyproject.toml` and `deadreckon/__init__.py`, commit, then tag it: `git tag v0.1.0`
   and `git push origin v0.1.0`. The workflow tests, builds and publishes.
3. In a fresh environment, run `pip install deadreckon && deadreckon ardupilot`.
