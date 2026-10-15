#!/usr/bin/env bash
# From the checkout root, verify both local archives in separate environments.
set -euo pipefail
dist=${1:-dist}
out=${2:-package-evidence}
shopt -s nullglob
wheels=("$dist"/*.whl)
sources=("$dist"/*.tar.gz)
if (( ${#wheels[@]} != 1 || ${#sources[@]} != 1 )); then
  echo 'Expected exactly one wheel and one source archive.' >&2
  exit 2
fi
mkdir "$out"
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
for kind in wheel source; do
  package=${wheels[0]}
  if [[ $kind == source ]]; then package=${sources[0]}; fi
  python -m venv "$scratch/$kind"
  py="$scratch/$kind/bin/python"
  "$py" -m pip install -q --disable-pip-version-check 'pip>=23'
  "$py" -m pip install -q --disable-pip-version-check "$package"
  "$py" -m pip check
  "$py" -I deploy/check_decisions.py docs/data/explorer-pairs.zip "$package" "$out/$kind"
done
python -I - "$out" <<'PY'
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
wheel, source = (json.loads((root / kind / "receipt.json").read_bytes()) for kind in ("wheel", "source"))
for field in ("checks", "version", "python", "pairs_sha256"):
    if wheel[field] != source[field]:
        raise SystemExit(f"Wheel and source archive differ in {field}")
print("Wheel and source archive reproduced identical JSON and HTML across all five checks.")
PY
