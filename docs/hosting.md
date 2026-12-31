# Host it for a team

Everything here is optional. The local commands do the same tests with the same code. A hosted copy adds a shared
queue, stored results, a web page and access control.

**What it is:** a small service for teams you know, on one machine you control. **What it is not:** it has had no
outside security review, holds no certification, and nobody runs a public copy today. It tests navigation filters
sent as one Python file. ArduPilot and PX4 tests still run locally.

## What happens to a submission

1. A team member uploads a Python file on the page, or through the API.
2. The web server checks the request and queues it. It parses the file to catch syntax errors, and never runs it.
3. The worker takes jobs in turn between teams. Every flight runs in a new container with no network, a read-only file system, no
   privileges, 512 MB, one CPU and a time limit: [the ranked-round sandbox](rounds.md#what-the-sandbox-does).
4. Recording, verdicts and comparison are `deadreckon.bench.gate`, the code behind `deadreckon gate`. The stored `recording.json` is
   an ordinary recording: download it and compare it locally.

## Access

| Role | Can |
|---|---|
| viewer | read the team's tests and download their files, including submitted code |
| member | also submit, cancel and delete tests |
| admin | also create and revoke tokens, set how long results are kept, read the activity log |

People sign in with a token that an admin creates. Tokens are random, stored only as SHA-256, shown once, expire (90 days by default) and
stop working at once when revoked. There is no password, email or single sign-on. Every query names the caller's team, and tests check that
one team can't read, change or compare against another's jobs. The operator, who has the machine, can read everything.

## Isolation, exactly

- **Between submissions:** a fresh container per flight, one at a time, removed afterwards. Nothing carries over.
- **Between a submission and the host:** Linux namespaces, seccomp and no capabilities. Containers share the host's kernel, so a kernel
  or Docker exploit gets out. **Use a machine that holds nothing else**, and rebuild it if you suspect anything.
- **Between the web server and Docker:** the units below use two users. Only the worker's user can reach Docker.
- **Between teams:** one database and one folder tree, separated by the application, not by the operating system. Teams that must not share a
  machine need a copy each.

## What is kept, and for how long

| | Kept |
|---|---|
| Submitted code, recordings, replays, reports | until the team deletes the test, or its retention passes (30 days by default, 1 to 3650) |
| Activity log: time, token name, action, job number | 365 days |
| Network addresses | in memory for 5 minutes, only for wrong tokens; your proxy may log more |
| Backups | as long as you keep them: deleting a test does not reach into them |

The worker deletes expired results every hour. `remove-team` deletes a team and all its files at once.

## Install on one Linux machine

Needs Python 3.9+, Docker with cgroup v2, a domain name, and [Caddy](https://caddyserver.com) or another HTTPS proxy.

```
sudo groupadd --system deadreckon
sudo useradd --system -g deadreckon deadreckon-web
sudo useradd --system -g deadreckon -G docker deadreckon-worker
sudo git clone https://github.com/Wavighna/deadreckon.git /opt/deadreckon/src
sudo python3 -m venv /opt/deadreckon/venv
sudo /opt/deadreckon/venv/bin/pip install /opt/deadreckon/src
sudo docker build -f /opt/deadreckon/src/Dockerfile.rounds -t deadreckon-rounds /opt/deadreckon/src
sudo install -d -m 2770 -o deadreckon-web -g deadreckon /var/lib/deadreckon /var/lib/deadreckon/tmp /var/lib/deadreckon/jobs

sudo -u deadreckon-web /opt/deadreckon/venv/bin/python -m deadreckon.service --shared --data /var/lib/deadreckon add-team "My team"
sudo -u deadreckon-web /opt/deadreckon/venv/bin/python -m deadreckon.service --shared --data /var/lib/deadreckon add-token "My team" "My name"

sudo cp /opt/deadreckon/src/deploy/deadreckon-*.service /etc/systemd/system/
sudo systemctl enable --now deadreckon-web deadreckon-worker
sudo cp /opt/deadreckon/src/deploy/Caddyfile /etc/caddy/Caddyfile    # after putting your domain in it
sudo systemctl reload caddy
```

Before letting anyone in, run `python deploy/check.py` from the source folder as a user who can reach Docker. It starts a separate copy,
kills a worker in the middle of a flight, and compares hosted with local results.

## Look after it

- **Health:** `... health` prints the queue and free disk, and exits 1 when work is stuck or the disk is nearly full. `/healthz` says the web server is up.
- **Backup:** `... backup FILE` copies the database safely while it runs. Copy `jobs/` after it. To restore, stop both services and put them back.
- **Update:** stop the worker, `git pull`, `pip install`, rebuild the image, start both. A job interrupted by this starts again from the beginning.
- **If the sandbox fails,** the job goes back in the queue and the worker stops rather than run anything unprotected. systemd tries again after 30 s;
  after three attempts a job is marked failed.

## What it needs

Measured on an Apple M5 laptop while other work was running: about 10 s per flight, one at a time, so a default test (8 scenarios, 5 seeds) takes
about 7 minutes. Results take about 35 KB per unsafe flight. Two cores, 4 GB of memory and 20 GB of disk are a reasonable start for a few teams. More
than one worker, or more than one machine, is not supported.

## API

```
curl -H "Authorization: Bearer $TOKEN" https://HOST/api/jobs
curl -H "Authorization: Bearer $TOKEN" https://HOST/api/jobs -d '{"class": "MyFilter", "source": "...", "runs": 5, "baseline": "JOB_ID"}'
curl -H "Authorization: Bearer $TOKEN" https://HOST/api/jobs/JOB_ID
curl -H "Authorization: Bearer $TOKEN" https://HOST/api/jobs/JOB_ID/recording.json
curl -H "Authorization: Bearer $TOKEN" -X POST https://HOST/api/jobs/JOB_ID/cancel        # or /delete
```

Optional fields: `label`, `cases` (up to 20 scenarios), `seed`, `runs` (up to 50), `limit`. A job may hold 400 flights and a team 5 waiting jobs.
A finished job's `summary.introduced` is the number of new failures against its baseline, which is what a CI job should check.
