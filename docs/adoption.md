# Who has used this

**Nobody outside the project yet, as far as we know.** This page changes only when someone tells us in public.

| Goal | Now |
|---|---|
| 5 outside teams have flown their own setup | 0 |
| 3 people with no connection to us have reproduced a case | 0 |
| 1 real fix has been checked before and after | 0 |

## Counted when

- **A team:** a [Test result](https://github.com/Wavighna/deadreckon/issues/new?template=test-result.yml) issue from someone outside the project about their own settings, mission or filter.
- **A reproduction:** a [Reproduction](https://github.com/Wavighna/deadreckon/issues/new?template=reproduction.yml) issue with the output, from someone who answers "None" to any
  connection. A failed one is listed too, as failed.
- **A fix:** the maintainer's own change, flown before and after with `deadreckon gate`, both recordings linked.

Our own runs, on any computer or in CI, never count.

## Record

| Date | Who | What | Result | Link |
|---|---|---|---|---|
| | | | | |

## First case to try

About 2 minutes on a laptop, with Python 3.9 or later:

```
python3 -m venv try && . try/bin/activate
pip install git+https://github.com/Wavighna/deadreckon.git
curl -LO https://raw.githubusercontent.com/Wavighna/deadreckon/main/docs/cases/standard-ekf-accelerometer-bias.json
deadreckon reproduce standard-ekf-accelerometer-bias.json
```

A 7 mg accelerometer bias takes the standard filter 509 m off course while it claims to be within 86 m. It should print `MATCHES`.
