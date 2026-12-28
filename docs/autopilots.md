# ArduPilot and PX4, on the same test

Both fly the same mission file and the same scenario text, with a clean control beside each. The verdict comes from the same code. The two
still aren't on equal terms, so **don't read a difference between them as one autopilot being safer**.

| | ArduPilot | PX4 |
|---|---|---|
| Release tested | 4.7.3, commit `d9c5097` | 1.17.0, commit `d6f12ad`; also 1.16.2, `54f0455` |
| Changed by us | nothing: a Lua script beside it supplies GPS | no flight code: a receiver module is added through PX4's option for outside modules |
| Get it | downloaded (Linux x86-64) or built | always built |
| Aircraft | its own quad and plane models | its own quad and plane models (SIH) |
| False GPS | 5 fixes a second, no added noise | 8 a second, with noise from the seed |
| Clock | races the wall clock; a flight with late fixes is thrown away and flown slower | waits for each step; sometimes stalls, and such flights are thrown away and counted |
| Wind | yes | not in this simulator |
| Gyro and accelerometer faults | yes | not in this simulator |
| Barometer and compass faults | yes | yes |
| Claimed accuracy | diagonal position variance, twice a second | diagonal position variance |
| "Noticed" means | a doubting message, or its GPS check failing for a second | its estimator or safety flags change |

What stays unfair, and why it isn't fixed: the aircraft, sensors and noise belong to each project's own simulator, and replacing them would mean testing
our model of an aircraft instead of theirs. "Noticed" is not the same event in both. Defaults differ by design: compare an autopilot
with itself (another release, other settings) before comparing it with the other one.

**Fair comparisons:** the same autopilot before and after a change, with everything else equal. **Not fair:** ranking the two by failure count.

## When the autopilot says it's lost

Both autopilots stop vouching for their position some seconds after GPS disappears. From then on we don't score horizontal error, because it isn't
wrong about something it says it doesn't know. The report gives the time it gave up its position. Altitude is scored throughout. "Not unsafe" there doesn't
mean the flight was fine: a copter then lands wherever it has drifted to.

Until 28 December 2026 our analysis kept ArduPilot's last position and altitude after it stopped reporting them. A copter landing safely looked 80 m wrong in height.
GPS-loss results for autopilots from before then should not be used.

## Run it

```
deadreckon ardupilot --vehicle copter --scenario slow_drift
deadreckon px4 --vehicle copter --scenario slow_drift
deadreckon px4 --source ~/PX4-Autopilot --vehicle copter        # your own PX4
```

## Compare two builds or two settings

```
deadreckon gate record --autopilot ardupilot-copter@old/arducopter --label old --runs 5 --out before
deadreckon gate record --autopilot ardupilot-copter@new/arducopter --label new --runs 5 --out after
deadreckon gate compare before after --out change
```

Each route is flown three times (`--repeats`). A change is a new failure only if all repeats agree on both sides, and the exit code is then 3. Changes
the repeats disagree on are listed as uncertain. Use `--param EK3_SRC1_POSZ=3` on one side to compare settings.
