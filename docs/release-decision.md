# One release decision

`deadreckon decision` runs the release gate, the recovery check and the standalone audit on the same two recordings and gives one answer. It is opt-in. `gate record` and `gate compare` behave as before.

```sh
deadreckon decision before after --out decision
```

`before` and `after` are folders written by `gate record`, with the `traces.json` that `python -m deadreckon.bench.explore trace` adds. The command writes `decision.json` and `decision.html`. The page needs no network.

| Outcome | Exit | When |
|---|---|---|
| pass | 0 | All three checks ran on complete evidence and found nothing worse |
| invalid | 1 | A file is missing, damaged, altered or mixed up, or two sources contradict each other |
| usage error | 2 | The command was given wrongly |
| regression | 3 | A flight newly fails, or no longer recovers as well |
| inconclusive | 4 | Nothing is known to be worse, but some evidence is missing |

The first that applies wins, in the order invalid, regression, inconclusive, pass. The report still lists the lesser findings. A gain never cancels a loss.

One missing 5 Hz sample is enough to prevent a pass, even where it could not change a verdict. So are a crash, a missing `traces.json`, a missing recorded verdict and a recording that does not identify its source. A missing `recording.json` or `replays.json` is invalid.

## What must agree

The command copies the files once, hashes them, and runs all three checks on the copy. The audit runs as a separate program that shares no code with the others. These must match: version names, limits, scenarios, seeds, flight pairs, the hash of every file, each new failure and fix, and each breach and recovery time.

`--gate comparison.json`, `--recovery recovery.json` and `--audit audit.json` take results saved earlier. Each must say exactly what a fresh run on these files says. Only a saved audit holds file hashes, so it is the one to keep: it exposes a change made consistently to every file. If that audit also read an explorer page, give the page with `--page`.

## Evidence

Each finding in `decision.json` lists its evidence as a file, that file's SHA-256, a [JSON pointer](https://www.rfc-editor.org/rfc/rfc6901) and the value found there. `parts` holds the full result of each check.

`--note why.txt` adds text to the page. It is marked as unchecked and cannot affect the outcome.

## Limits

- It judges the recorded scenarios and seeds only. It is not a failure rate.
- These are navigation-only simulations, not autopilot or real flights.
- A slower recovery is reported and not failed.
- The gate and the recovery check share code, and the same author wrote the audit to the same definitions.

## Repeat the archived comparison

From the checkout with the current package installed, extract the 18 paired FilterPy simulations into an empty directory.

```sh
python -m zipfile -e docs/data/explorer-pairs.zip pairs
deadreckon decision pairs/traced/Ungated pairs/traced/FilterpyEKF --out forward
deadreckon decision pairs/traced/FilterpyEKF pairs/traced/Ungated --out reverse
deadreckon decision pairs/traced/Ungated pairs/traced/Ungated --out self
deadreckon decision pairs/legacy/Ungated pairs/legacy/FilterpyEKF --out legacy
```

Run each command separately. Both directions exit 3, with nine affected pairs forward and two in reverse. The self-comparison exits 0 and tests consistency only. Legacy data lacks the traces needed to rule out a recovery regression and exits 4.
