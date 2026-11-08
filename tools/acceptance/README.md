# Rerun published practice commands

Use a full clone on macOS or Linux. First [rebuild the atlas](../atlas/README.md#rebuild-from-the-public-ledger)
from the repository root, keeping the same shell with `work` and `CAMPAIGN` set. Use Python 3.9 with
NumPy 2.0.2 for the replay interpreter. The runner exports the pinned package from Git itself.

```bash
python3 -m venv "$work/env"
"$work/env/bin/python" -m pip install numpy==2.0.2
args=(--campaign "$CAMPAIGN" --atlas "$work/view" --repo "$PWD"
      --python "$work/env/bin/python" --out "$work/acceptance-run")
python3 -B tools/acceptance/accept.py run "${args[@]}" --limit 1
```

A partial run exits 3, even when its first receipt agrees. Resume with the same arguments without
`--limit 1`. Use `status` instead of `run` to inspect progress. Exit 0 requires agreement across
400 commands. Exit 1 means completed with discrepancies or unfinished commands. Exit 2 means
refusal or invalid arguments. Use `report --to "$work/review"` with the same arguments for an
amended report, preserving the original. Only use a dedicated empty output folder or a workspace
created by this version. Temporary work within it is removed on restart.

Run the tests from the root. The environment variables enable a real replay against a modified
temporary ledger as well as the synthetic tests.

```bash
ACCEPT_CAMPAIGN="$CAMPAIGN" ACCEPT_ATLAS="$work/view" ACCEPT_PYTHON="$work/env/bin/python" \
  python3 -B tools/acceptance/test_accept.py
```

This runner is for trusted local code and inputs. macOS confinement is optional and Linux runs
without it. Use the [separate receipt checker](../atlas/check_acceptance.py) for published artifacts.
These navigation simulations do not establish independent operation or real aircraft performance.
