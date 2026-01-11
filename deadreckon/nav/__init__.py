"""Reference estimators. Nothing here may import truth, sensors, threats or env."""
from .dead_reckoning import DeadReckoning
from .loose_ekf import LooseEKF
from .monitored_ekf import MonitoredEKF

REFERENCE = {"dead_reckoning": DeadReckoning, "loose_ekf": LooseEKF, "monitored_ekf": MonitoredEKF}
