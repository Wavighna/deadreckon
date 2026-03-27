# Match one hover mission on two real autopilot programs

This is a fixed, local software-in-the-loop (SITL) experiment. Each trial launches four
fresh simulator processes, one clean control and one GPS-loss flight per autopilot.
There is no vehicle connection, radio transmitter, live flight log upload or ground station.
The two stacks use their own dynamics and simulated sensors.

| Stack | Simulator | Pinned upstream source |
| --- | --- | --- |
| ArduCopter 4.7.3 | Quad, default mission controller | [d9c5097](https://github.com/ArduPilot/ardupilot/tree/d9c5097c3d8333435712ffed86bca8ce00c4bb46) |
| PX4 1.17.0 | [Simulation in Hardware](https://docs.px4.io/main/en/sim_sih/) running as software on the host, quad X | [d6f12ad](https://github.com/PX4/PX4-Autopilot/tree/d6f12ad1c4f70ad3230afd7d86e971421e02fef4) |

## Start with an empty directory

Use Linux or macOS with Git, Python 3.9 or later, Make, a C++ compiler and an internet
connection for the first build. On macOS install the Xcode Command Line Tools. On Ubuntu,
install git, build-essential, python3-dev, python3-venv and pkg-config. Choose a path
without spaces. Reserve several GB for both source trees, their build environments and logs.
Run on an otherwise quiet machine. Only run builds and binaries you trust.

~~~sh
git clone https://github.com/Wavighna/deadreckon.git
cd deadreckon
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install '.[sitl]'
export DEADRECKON_CACHE="$PWD/runs/cache"
python -m deadreckon.sitl.build "$PWD/runs/px4" --jobs 4
export DEADRECKON_PX4_BUILD="$PWD/runs/px4/PX4-Autopilot/build/px4_sitl_default"
deadreckon sitl --px4-build "$DEADRECKON_PX4_BUILD" --out runs/first
~~~

The builder verifies the PX4 Git revision and uses submodule pins, a separate tools environment
and the normal upstream SITL target. It saves the resolved Python tools in
`runs/px4/build-deps.txt`. PX4 runs its SIH model with a local copy of the startup file
that omits the MAVLink streams and DDS client. On first use deadreckon fetches a pinned,
SHA-256-checked ArduPilot simulator on Linux x86-64 or compiles from the pinned source
on other supported machines. Both log readers check the reported source version. Version
strings alone cannot attest that an arbitrary supplied binary matches upstream. Use a clean
cache for an audit. The pinned builds need no changes to flight code.

Open `runs/first/hover.html` offline. The JSON next to it contains 5 Hz traces, settings
and fingerprints. Keep raw DataFlash and ULog files private. They may include machine paths,
parameters, dates and locations. Never feed a live aircraft or a hardware link to this experiment.

~~~sh
deadreckon sitl --trials 5 --px4-build "$DEADRECKON_PX4_BUILD" --out runs/five
deadreckon sitl --repeat runs/first/hover.json --px4-build "$DEADRECKON_PX4_BUILD" --out runs/fresh
~~~

Single-stack checks use `--stack copter` or `--stack px4`. For an actual integration
test, install pytest, leave both environment variables set, and run
`python -m pytest -q tests/test_sitl.py`. Without the PX4 build variable that test is skipped.

## How to read a result

1. Command takeoff and hover at 30 m above the same home. Require the median true height
   in the eight seconds before the test to be within 3 m and complete position and truth data.
2. In the impaired flight, remove simulated fixes for 12 s. In the control leave fixes on.
   Use logs to require a single observed loss and recovery, with start, end and duration
   each within 1.5 s of plan. A control must show a continuous fix. An invalid recording
   stops the batch. Inspect the incomplete directory and record the failure before starting
   fresh. Reducing the requested speedup can help on a busy computer.
3. At 5 Hz from 8 s before onset through 26 s after it, compare reported position with
   the simulator's true position in the same local north/east/down frame. A missing or
   invalid estimate or a gap longer than 0.35 s breaks the line. Never assume zero error
   while unavailable. After onset report the sample count without position divided by 5,
   maximum observed horizontal and vertical error, and the lowest true height.
4. Flag the first continuous second above 50 m horizontal or 20 m vertical error. A failsafe
   time is the first logged EKF failsafe message for ArduCopter or general vehicle failsafe
   flag for PX4. A protective response may be correct. PX4's EPH and the larger horizontal
   diagonal standard deviation in ArduCopter are different quantities. Neither supplies
   a common full covariance here, so there is no joint NEES score or overall winner.

Repeat uses the original speed, stacks, trial count and local version of the mission.
Exit 0 means matched. Exit 1 means the test could not run or the data were invalid.
Exit 2 means the replay completed but differed. A change between an observed and an
unobserved event always counts as a difference. Absolute tolerances are 1.5 s for outage
duration, 3 s each for failsafe and breach onset, 4 s for unavailability, 5 m per error
maximum and 6 m for minimum height. These are preselected engineering tolerances for
comparing logs. They are neither safety requirements nor statistical confidence limits.
Autopilot scheduling and noise can vary. No determinism or independent sampling is assumed.

## Paired hover results on 28 December 2026

[Offline replay](hover.html) · [Original traces](data/hover.json) · [Repeat traces](data/hover-repeat.json)

Five trials per stack included one clean control and one 12 s GPS outage apiece.
The initial 20 SITL flights took 708.167 s at 3× simulation speed.
A second set of 20 flights from a separate installation took 625.672 s.
All 20 matched the original within the tolerances above. The 40 local binary
log hashes matched the recorded SHA-256 values. These files contain derived
traces only. Raw vehicle logs are kept private.

| Stack | Position unavailable on controls | Position unavailable with GPS loss | Breaches |
| --- | --- | --- | --- |
| ArduCopter | 0 s | 5.4 s | 0 of 20 |
| PX4 | 0 s | 7.6–8.6 s | 0 of 20 |

This table includes both batches. Each batch had ten logged failsafe responses.
Unavailable position is a separate outcome from a measured error breach.
An earlier 5× pilot had an invalid PX4 control during takeoff and was excluded.
These small, repeated hover trials cannot rank autopilots or establish field safety.

To repeat from a checkout with the two simulators installed as above, run

~~~sh
deadreckon sitl --px4-build "$DEADRECKON_PX4_BUILD" --repeat docs/data/hover.json --out runs/recheck
~~~
