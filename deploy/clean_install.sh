#!/bin/sh
# Run inside a bare Python container with the built package in /dist:
#   docker run --rm -v "$PWD/dist:/dist:ro" -v "$PWD/deploy:/deploy:ro" -v "$PWD/docs/cases:/cases:ro" python:3.13-slim sh /deploy/clean_install.sh
# Uses nothing from the source tree, so a file missing from the package fails here.
set -eu
for package in /dist/*.whl /dist/*.tar.gz; do
  echo "== $package"
  python -m venv /tmp/v && . /tmp/v/bin/activate && cd /tmp
  pip install -q --disable-pip-version-check "$package" filterpy==1.4.5
  deadreckon --version
  deadreckon bench --seed 7 --estimator loose_ekf --estimator monitored_ekf
  cat > mine.py <<'PY'
from deadreckon.nav import LooseEKF
class Mine(LooseEKF):
    pass
PY
  deadreckon gate record --estimator mine.py:Mine --runs 1 --suite open_sky --suite jump:size=300 --out rec
  test -s rec/report.html
  for case in /cases/*.json /cases/campaign/*.json; do deadreckon reproduce "$case"; done
  python -c "import deadreckon.service.web, deadreckon.px4.install, deadreckon.ardupilot.install"
  deactivate; rm -rf /tmp/v rec mine.py
done
echo "Clean install works."
