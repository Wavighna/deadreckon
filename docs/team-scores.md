# Practice scores in release recordings

`deadreckon gate record` and the hosted service store a practice score for each scenario they fly. It is
the number `deadreckon bench` gives for the same estimator, scenario and seeds: both send the same
request to the same scorer, with the one-second positions, full position covariances, flags and
measurement hashes.

**These are practice scores.** The seeds are public, so they help a team follow its own progress and
rank nothing. Ranked results come from [rounds](rounds.md). A score never affects the release verdict or
the exit code.

## Where to find them

`report.html` has a "Practice scores" table. `recording.json` has the full reports:

```json
"practice_scores": {
  "slow_drift": {"status": "scored", "report": {"score": 0.0, "phases": {}, "...": "as in bench --json"}},
  "gps_loss": {"status": "unavailable", "reason": "1 of 10 flights crashed"}
}
```

The report's `estimator` is the name in the recording: a file name without its folder, or the class name
in the service. Everything else matches `bench`.

## When there is no score

A scenario is scored only when every one of its flights finished. There is no partial score, because
leaving out the crashed flights would flatter the estimator. The status is `unavailable`, with a reason, when:

- a flight crashed. It still counts as unsafe in the release verdict;
- the scorer refuses the answers, for example a negative flag;
- the scenario has no finite score, for example an attack so short that its phase has no samples.

Autopilot recordings have no practice scores. Recordings made before this feature have none either. They
still load and compare, and show "not recorded" beside a newer one.

## Notes

- Scoring starts after the scenario's last flight has ended. The estimator is never sent the score or the truth.
- Only the one-second samples of the current scenario are kept in memory for scoring.
- With one seed, CEP is a single miss distance. Use more seeds before reading much into a change.
- Compare scores only when `sim_version` and `weights_version` match.
