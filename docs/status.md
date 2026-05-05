# Evidence and gaps

Snapshot on 28 December 2026 for the lab-evidence branch. DONE refers to the specific check described. A successful simulation does not certify a flight system.

| Goal | State | Evidence and remaining work |
|---|---|---|
| 1. Real autopilots | DONE for paired hover | [Pinned builds, 20 SITL flights and 20 repeats](paired-sitl.md). All comparisons matched the stated tolerances. The two simulators have different sensors, dynamics and failsafe definitions. |
| 1. Custom estimators | DONE | [FilterPy implementation](../examples/filterpy_ekf.py) and [paired integration tests](../tests/test_gate.py). The public protocol still requires only reset and update. |
| 1. Distribution | PARTIAL | [Clean install and simulator jobs](https://github.com/Wavighna/deadreckon/actions/runs/52336284614) passed at 7fca21f. PyPI publication is BLOCKED pending verified publishing access. See [release steps](../RELEASING.md). Use a source checkout. |
| 2. Failure discovery | PARTIAL | [Navigation-only search](hunting.md), [scenario mix](../deadreckon/bench/mix.py) and [tests](../tests/test_hunt.py). The search is for synthetic estimators. Boundaries apply to the tested conditions only. A noisy or non-monotonic sweep cannot establish a universal safe threshold. |
| 3. Large campaign | PARTIAL | [Method and replay](campaign.md). The one-million target is still in progress. The [interruption test](https://github.com/Wavighna/deadreckon/actions/runs/52336023421) passed. Final count, timing, cost and scalar sample audit await completion. |
| 4. Referee | PARTIAL | [Isolation tests and round rehearsal](https://github.com/Wavighna/deadreckon/actions/runs/52336023356), [threat model](rounds.md), [scorer](../deadreckon/score/score.py), [weights](../deadreckon/score/weights.yaml). Practice hashes check reproducibility. An operator can alter a local run. The rehearsal used reference entries only. NIS is available for the batched EKFs, unavailable through the generic estimator protocol. |
| 5. Release comparison | DONE for horizontal regressions | [CI gate](https://github.com/Wavighna/deadreckon/actions/runs/52336023355) and [FilterPy comparison](release-gate.md). [Offline audit](pair-audit.md). Of 160 pairs, 20 regressed and 12 improved. The horizontal-only result cannot rule out altitude errors. Vertical checks are under separate evaluation. |
| 6. Reports and public benchmark | PARTIAL | [Practice data](../results), [verification](verify.md), [SITL traces](paired-sitl.md). All six reports, covering 600 estimator runs on 100 seeds per scenario, [reproduced](https://github.com/Wavighna/deadreckon/actions/runs/52336023421). The [practice scoreboard](practice.md) separates both scenarios from the 40 SITL flights. Externally controlled rankings remain open. |
| 7. Hosted use | PARTIAL | [Deployment and retention](hosting.md), [worker recovery](../deploy/check.py), [team lifecycle](../tests/test_team_lifecycle.py), [practice scores](team-scores.md). Docker checks and the local HTTP flow passed separately. No public production deployment, accreditation or independent security assessment is claimed. |
| 8. Recorded sensors | DONE for offline comparison | [Four quadrotor recordings](reality-check.md). Twelve usable windows, ten with an accepted fix at cutoff after retuning. GPS served as a withheld reference. Independent position truth and hardware validation remain BLOCKED pending a separate reference system. |
| 9. Novel issue and maintainer fix | NOT STARTED | No previously unknown autopilot issue, private disclosure, accepted fix or deployed regression result is claimed. No maintainer has been contacted. |
| 10. Adoption | BLOCKED | [Participation ledger](adoption.md). No verified external teams, independent reproductions or deployment fixes. These require external participation. |

## Test scope

At 7fca21f the local suite had 296 passes and 19 skips. Separate opt-in runs exercised process interruption, the live HTTP job lifecycle and the 600 practice scores. Linux CI ran the Docker and clean-install checks linked above. Two Windows jobs failed to read source as UTF-8. The [encoding correction](https://github.com/Wavighna/deadreckon/commit/98972f5) passed the targeted local test. Some hosted macOS jobs were cancelled. No cancelled or skipped job counts as a pass.
