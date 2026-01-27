"""Fixed, local, paired simulator experiments. All analysis uses recorded logs."""

from ..ardupilot.sitl import HOME

HEIGHT = 30
SETTLE = 12
OUTAGE = 12
RECOVERY = 18
PLAN = {"height": HEIGHT, "wait": SETTLE, "duration": OUTAGE, "after": RECOVERY}
