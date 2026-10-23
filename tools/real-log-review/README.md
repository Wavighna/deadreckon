# Review the four archived recording summaries

From a full Git clone, run the following with Python 3.9 or newer. The launcher exports commit
`6586c0a` to a temporary directory and verifies its tree and file contents. It needs no raw logs.

```sh
python3 -B tools/real-log-review/run.py verify
python3 -B tools/real-log-review/run.py test
python3 -B tools/real-log-review/run.py report --out /tmp/flight-review.html
```

The historical README count flagged by this report was corrected in `8555b1f`.
Use `compare PATH` in place of `verify` for fresh JSON from [the recording procedure](../../docs/reality-check.md).
Each summary describes a recording. Sorted quantiles cannot establish the time order of windows.
These checks concern agreement with recorded summaries and cannot establish operational safety.
