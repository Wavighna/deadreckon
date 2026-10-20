# Explore one million practice runs

[Download the offline atlas](https://github.com/Wavighna/deadreckon/releases/download/practice-deadreckon-1/atlas.html) and open it locally. The [JSON companion](https://github.com/Wavighna/deadreckon/releases/download/practice-deadreckon-1/atlas.json) includes 210 unfiltered counts and 400 replay receipts with commands. Both describe navigation simulations on public seeds. They exclude autopilot flights.

Choose an estimator and an outcome. Filter by fault, IMU quality or whether the same seed passed without the configured fault. Each row shows its denominator. “Both” allows crossings at different times. Overconfidence uses the horizontal limit. The filters flew disjoint sets of seeds, so comparing their rates cannot establish a ranking.

Intervals use the variation among blocks to estimate an effective sample size for a Wilson interval. A block shares settings across 25 seeds. Fewer than five contributing blocks gives no interval. These are approximate intervals for individual rows. The campaign summary uses a different method.

## Rebuild from the public ledger

Run from the repository root on Python 3.9 or later. No packages are required. Use an empty working directory for the downloaded and extracted files.

```sh
work=$(mktemp -d)
url=https://github.com/Wavighna/deadreckon/releases/download/practice-deadreckon-1
curl -fL "$url/million-records.zip" -o "$work/million-records.zip"
(cd "$work" && echo '63836a12171ba539017ca12e6daf0b3192ccfbcf1e98806251e3e24d32e9c364  million-records.zip' | shasum -a 256 -c -)
python3 -m zipfile -e "$work/million-records.zip" "$work"
export CAMPAIGN="$work/million"
cp docs/data/million-replayed.json "$CAMPAIGN/replayed.json"
python3 -I -S tools/atlas/atlas.py "$CAMPAIGN" --out "$work/view" --revision 7fca21f
DEADRECKON_CAMPAIGN="$CAMPAIGN" python3 tools/atlas/test_atlas.py
checks="$PWD/tools/atlas/atlas.sha256"
(cd "$work/view" && shasum -a 256 -c "$checks")
```

The checksums identify the published files built on Python 3.9.6 on macOS. The JavaScript tests require the macOS JavaScriptCore shell and skip where unavailable. A data validation failure exits 1 and replaces the output with diagnostics. Invalid command usage exits 2. Use a dedicated output folder outside the campaign.

## Repeat one case

With the exported CAMPAIGN variable still set, use the pinned code in a separate checkout. Python 3.9 and NumPy 2.0.2 match the campaign.

```sh
git worktree add --detach "$work/replay" 7fca21ffd0649860c4fe416b35e978240eb29d68
cd "$work/replay"
python3 -m venv .venv
. .venv/bin/activate
python -m pip install . numpy==2.0.2
python -m deadreckon.bench.cli campaign replay --out "$CAMPAIGN" --block 2559 --slot 2 --index 3 --save replay-2559-2-3
```

Paste another command from the atlas to inspect another case. Each creates a fresh evidence folder. The atlas checks the four files against each other. It does not run those commands, verify operator identity or rule out shared simulator errors. See the [published methodology](../../docs/benchmark.md) for tolerances, repeated inputs and timing limitations.

## Audit a replay acceptance run

The original 400 scalar checks in the atlas were run through the campaign verifier. A separate command-level test can save an acceptance directory with a journal and one compact receipt per command. After the rebuild steps above, the independent reader below checks those files without launching the simulator. It needs the public atlas JSON, the exact atlas JSON used to start the run, the extracted ledger and the acceptance directory.

```sh
curl -fL "$url/million-acceptance.zip" -o "$work/million-acceptance.zip"
(cd "$work" && echo '46f979c278adc41c6e836f83edbc94efc6faf2290f130ff2c8a20e47f1568577  million-acceptance.zip' | shasum -a 256 -c -)
python3 -m zipfile -e "$work/million-acceptance.zip" "$work"
a="$work/acceptance"
python3 -I -S tools/atlas/check_acceptance.py "$a/public-atlas.json" "$a/source-atlas.json" "$CAMPAIGN/blocks.jsonl" "$a"
python3 tools/atlas/test_acceptance.py
```

Use the same atlas path twice if the commands came directly from the release. The earlier handoff has different wording in `notes` and `not_checked`. Only those two fields may differ. The checker pins the public JSON by SHA-256 and checks all commands, input digests and the recorded source tree. For each completed case it checks the journal digest, arguments, control, any fault run, and both saved sets of measurements against the ledger. It omits NIS and its epoch count, which the scalar interface cannot supply.

Exit 0 requires all 400 cases to agree. Exit 4 lists pending cases, including interrupted replacements. Exit 1 signals invalid evidence or a disagreement. A test fixture exercises the completed path using synthetic records. It contributes no campaign results. Paired control checks never increase the 400-case denominator.

This checks internal consistency only. The checker does not independently reconstruct the samples, enforce a sandbox or authenticate the person who ran the commands.
