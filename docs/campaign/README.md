# Historical navigation campaign

Karan S published the [settings](settings.json), [summary](summary.json) and [replay sample](replayed.json)
in [af710a1](https://github.com/Wavighna/deadreckon/commit/af710a1f1e6cc8c2fc796f2d439425a4227a7697).
The [20 case files](../cases/campaign) come from [d4bf633](https://github.com/Wavighna/deadreckon/commit/d4bf633b76721f4de6546f43453ba4cac2faa67b).
These files preserve the original bytes. The [current benchmark](../benchmark.md) uses a separate execution
of the same million navigation simulations with the same seed namespace. Count the design once.

| Evidence | Historical execution | Current execution |
|---|---|---|
| Code revision | `a0390ee` | `7fca21f` |
| Seeds / runs | 200,000 / 1,000,000 | 200,000 / 1,000,000 |
| Horizontal breaches / overconfident breaches | 597,950 / 253,876 | 597,950 / 253,876 |
| Scalar checks / measurement hashes checked originally | 400 / 300 | 400 / 400 |

The historical summary reports 17.57 CPU hours. Its two timed sessions cover 4,416 + 3,570 blocks
in 9,044 seconds on an Apple M5 with eight workers. **14 of 8,000 blocks lack session attribution.**
Those 1,750 runs are included in the summary. The session total is a lower bound on active wall time.
The historical raw ledger is unavailable here. Its results fingerprint cannot verify the bytes of that file.

## Check the archives

Follow [the atlas download steps](../../tools/atlas/README.md#rebuild-from-the-public-ledger) to set
`CAMPAIGN` to the current ledger directory. From the checkout root run

```sh
python3 -I -S -B tools/atlas/check_historical.py docs/campaign/replayed.json docs/data/million-replayed.json "$CAMPAIGN/blocks.jsonl"
python3 -B tools/atlas/test_historical.py
```

Both samples matched the current ledger on filter, scenario, seed, measurement hash and the two horizontal
verdict flags. They share one seed but no complete cases. This comparison checks archived records.
It contributes no additional command receipts and cannot validate historical vertical errors or establish
independent reproduction.

With the package installed from this checkout, rerun a historical case and its control with

```sh
deadreckon reproduce docs/cases/campaign/loose_ekf-gyro_bias.json
```

The case files use a horizontal criterion. Use their stored limits when interpreting the outcome.
