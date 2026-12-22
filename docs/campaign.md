# Running and checking a campaign

A campaign counts **navigation-only runs**. Each run is one reference estimator, one route seed and one scenario. There are no autopilot flights in this count. Each 450 s flight is sampled at 5 Hz for the verdict. Compare [full autopilots](paired-sitl.md) separately.

[Audit both axes in the first 650,000 runs](axis-audit.md) or repeat a vertical-only failure using 125 runs.

[Compare the historical replay sample](campaign/README.md) with the current ledger. The campaigns share a design and seeds. Count the million runs once.

## A small reproducible exercise

From a checkout, install the project with `python -m pip install .`. Choose a fresh output folder. A two-worker pilot exercises all three filters.

```sh
deadreckon campaign run --out pilot --name deadreckon-1 --limit 50 --runs 1250 --workers 2
deadreckon campaign verify --out pilot --failures 6 --safe 3 --workers 2
deadreckon campaign report --out pilot
deadreckon campaign replay --out pilot --block 0 --slot 1 --index 0 --save first-record
```

Open `pilot/report.html` and `first-record/report.html` in a browser. The [record export](campaign-export.md) also contains the exact inputs, truth after scoring, error and uncertainty series, alarms and checksums. It includes the clean control. To repeat a displayed illustration use `deadreckon reproduce` with one of the JSON files in `pilot/cases`. The report's sample check and illustrative cases serve different purposes.

## Plan and outcomes

- The [fixed draw plan](../deadreckon/bench/mix.py) chooses gusts, speed, IMU quality, start, duration and family settings. A block holds 25 seeds with one set of conditions. Each seed has a paired control plus four fault slots. The scenario is shared across the 25 seeds within a slot. A block contains 125 runs, so smaller requests round up.
- For each ten blocks, five use the monitored EKF, four the standard loose EKF and one inertial navigation alone. The filters receive **different blocks**. Use the [release gate](release-gate.md) for a like-for-like comparison. There is no ranking claim here.
- Fault slots use one, two or three families with probabilities 60%, 30%, 10%. Relative weights are 4 for drift, 3 each for jumps, replay and loss, 2 each for altitude, gyro bias and accelerometer bias, and 1 each for gyro scale, stuck gyro and IMU noise. Selection is without replacement within a slot. Gradual drift includes capped movement. A combined fault can obscure another fault. The family label describes configured inputs.
- Horizontal failure requires six consecutive samples strictly over the configured limit, spanning one second. Overconfident failure additionally requires the filter's reported horizontal 95% radius to stay below the same limit. A separate outcome measures vertical errors over 20 m for one second. See [verdict code](../deadreckon/bench/verdict.py).
- The summary distinguishes control failures, failures conditional on a passing control, misses, early alarms and delays among detections. Alarms and position NEES are sampled at 1 Hz. NIS covers the six components of innovations before the batched reference EKFs reject any fixes. Custom estimators need no additional API. CEP values at onset, release and end are percentiles of horizontal distance across runs. Radius crossings at 500 m are reported separately from actual position error crossings.
- Confidence intervals resample whole blocks together 400 times. At zero or all failures the report uses Wilson bounds with one trial per contributing block. They are descriptive, pointwise intervals for this distribution, with no correction for multiple comparisons. A strength plot is not evidence of a monotonic boundary.

## Resume and audit

One coordinator distributes blocks to a local process pool. Budget about 1 GiB per worker plus coordinator memory. `--minutes` stops scheduling and drains outstanding work. Reissue the run command with the same directory to resume. A larger target extends the plan. The runner checks interpreter and NumPy versions, code, limits and settings before resuming. Only the writer can repair an unterminated final line. A corrupt completed record stops the command. Keep the original files when investigating a mismatch.

| File | Contents |
|---|---|
| `campaign.json` | Target, parameters, hardware, session durations, failed block attempts and versions |
| `blocks.jsonl` | One checksummed block per line in completion order, including input hashes for every run |
| `summary.json` | Counts, results fingerprint in block order without timing, intervals, missing blocks and statistics |
| `replayed.json` | Deterministic sample, input hashes, verdicts and any differences against the scalar filters |
| `cases/` | Seeded illustrations that passed their clean control and failed during a single fault |

The fast path accepts only the three built-in vectorised filters. The verification path resimulates individual records and passes measurements to scalar filters in separate processes. They share simulation and judgement code. Replaying an earlier sample after extending the campaign requires running verify again. Reported CPU covers completed blocks. Interrupted wall time can omit time after the last save. Electricity is not inferred from elapsed time.

Local hashes help detect changes against a saved copy. Anyone with write access could replace a local ledger and its hashes. These are practice results. [The recovery test](../tests/test_campaign_resume.py) deliberately kills its own group of worker processes and checks the resumed result against a fresh campaign. Run it on POSIX with `DEADRECKON_RESUME=1 python -m pytest -s tests/test_campaign_resume.py`.

### Timing coverage

During a run the ledger can advance between session checkpoints. After a restart, those blocks still count toward outcomes and CPU time. New summaries include `wall_coverage` with the saved block count and a status. A checkpoint gap or interrupted session makes elapsed time a lower bound. Missing counters give unknown coverage. If counters exceed the ledger count, investigate the inconsistent records before computing throughput.
