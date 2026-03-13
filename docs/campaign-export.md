# Export one campaign record as evidence

```
deadreckon campaign replay --out big --block 12 --slot 3 --index 7 --save evidence
```

This repeats one record of a campaign, checks it against what the campaign wrote down, and saves everything needed to
check it again elsewhere. The record is a synthetic, navigation-only flight of a reference filter. It is not an autopilot
flight, and one hand-picked record says nothing about how often something happens.

| Option | Meaning |
|---|---|
| `--out` | The **campaign's** folder, the one given to `campaign run --out`. It is only read. |
| `--block` | Block number, from 0. It must be finished. |
| `--slot` | Scenario within the block, from 0. **0 is the clean control**; 1 to 4 are the faults. |
| `--index` | Flight within the block, from 0 to 24. The same index in every slot is the same route and seed. |
| `--save` | A new folder for the evidence. It must not exist, even empty. |

All three IDs count from zero. In `blocks.jsonl` the record is character or element `slot * 25 + index` of each column,
and its seed is `NAME/BLOCK/INDEX`.

## What is checked

The control and the chosen fault are each simulated alone and navigated by the scalar filter in its own sealed process,
one after the other. Slot 0 flies only the control. The command exits 1 and writes nothing if:

- the simulator code, simulator version, format, limits or draw settings differ from the campaign's;
- the ledger is damaged, or a record fails its checksum or does not match its plan;
- the replay hash, `unsafe`, `misled`, `false_alarm`, the detection outcome or its delay differ at all;
- an error or a claimed radius differs by more than 0.5 m, or 0.1% if that is larger;
- another recorded time differs by more than one sample, 0.2 s, or exists on one side only.

Normalised NEES must agree within the larger of 0.1% and 0.000001. NIS is not rechecked, because it never leaves the sealed filter. A different
Python, NumPy or package version is allowed and recorded, since the code hash and the checks above decide.

## What is saved

| File | Contents |
|---|---|
| `receipt.json` | Record, settings, versions, tolerances, recorded and replayed values, events, and the SHA-256 of every other file |
| `report.html` | The same on one page with a player. Works offline |
| `inputs/*.bin`, `inputs/*.json` | Everything the filter was given, as raw integers, and how to decode them. No truth, seed or scenario |
| `estimates/*.csv` | What the filter answered at 5 Hz: position, attitude, position covariance, 95% radius and flags |
| `truth/flight.csv` | True position, velocity and attitude at 5 Hz. The filter never received it |
| `truth/*-errors.csv` | Errors against that truth, worked out after the flight, beside the claimed radius and flags |

`*` is `control` or `fault`. Both share one truth. Positions are north, east, down in metres from home. Flags are 1 for
coasting without GNSS plus 2 for reporting spoofing.

The SHA-256 of a `.bin` file is the campaign's replay hash itself, so no deadreckon code is needed to check it:

```
shasum -a 256 evidence/inputs/fault.bin      # equals flights.fault.recorded.replay_sha256 in receipt.json
```

Files hold no timestamps, paths or computer names. The same record exported twice on one computer with the same versions
gives identical bytes. Another computer may differ in the last digits of the estimates, and its receipt names its own
platform. The receipt shows consistency, not authorship: it is not signed. To detect later edits, keep the
`receipt.json` hash that the command prints somewhere else.

Files are written to a hidden `.NAME.PID.partial` folder and renamed when complete. If the process is killed while
writing, that folder may remain and can be deleted.
