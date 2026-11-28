# portal_loadtest

Load-tests the volunteer portal with many simulated volunteers at once. Each one completes a
whole application, from the landing page to their own record, the way the `/apply/` pages
would.

```bash
tools/portal_loadtest/testbed.sh up          # a throwaway local stack, seeded and open for signup
python3 tools/portal_loadtest/loadtest.py run --base http://127.0.0.1:18182 \
    --origin http://localhost:18182 --container bsides-load_portal_1 --users 200
tools/portal_loadtest/testbed.sh down        # throw it all away
```

`loadtest.py` uses only the Python standard library (3.9 or later), so it also runs on the
server with nothing to install.

## What one simulated volunteer does

1. `GET /` and the JS and CSS it loads, then branding and the landing text.
2. *Reads the page* (think time).
3. `GET /apply/signup`, then signup status. Signup must be open.
4. `POST signup/check_email` with `loadtest.<run>.<n>@example.org`.
5. Waits for the magic link (below).
6. `POST verify`, then the session, the questionnaire and the shifts. `POST check_name`.
7. *Fills in the form* (think time).
8. `POST signup/submit`. The answers are made up from whichever questionnaire is in force;
   two shifts that don't overlap are picked from those still open, and sometimes an extra.
   If a shift filled up in the meantime (a 409), it picks again, as the page does, up to 3
   times.
9. `GET /me`, which must show the new volunteer. Only then does it count as completed.

Each volunteer has their own cookies and their own client address: a
`CF-Connecting-IP` from 198.18.0.0/15, the range set aside for benchmarking. nginx trusts that
header from loopback (`frontend/default.conf`), as it does for the tunnel, so the portal's
**real per-IP rate limits and its 250 ms response floor stay on**. Nothing is relaxed for the test.

## Magic links

The portal has to run with `MAIL_BACKEND=file`. It then writes every message to
`/app/logs/portal_mail/*.eml` inside its container, where the host user can't read them.
About once a second the tester runs one `podman exec <container> python3 -c …` that prints the
newest link for every address in this run, and each waiting volunteer picks up theirs. That is
one command a second, however many volunteers are waiting.

The **mail delay** in the results is from `check_email` until the link was seen, so it
includes up to a second of polling. It measures the portal, not a real mailbox. The mail
relay and Microsoft Graph aren't part of the test; with them, the relay's 20 messages a minute
would spread 200 signups over ten minutes or more.

## `run`

| Flag | Default | |
|---|---|---|
| `--base` | (required) | the volunteer site **on loopback**: `http://127.0.0.1:18182` on the testbed, `http://127.0.0.1:$PORTAL_SITE_PORT` on the server |
| `--container` | (required) | the portal container (`podman ps`) |
| `--users` | 200 | |
| `--ramp` | 120 | seconds over which the volunteers start, evenly; 0 starts them all at once |
| `--think` | `fast` | `fast`: 0–2 s pauses, a stress number. `real`: 10–40 s reading and 1–3 min filling in the form, so many people are on the site at once without all clicking at the same moment |
| `--origin` | none | sent as `Origin` on each POST, as a browser would. Use `PORTAL_PUBLIC_URL`, or the portal's request signals count every POST as cross-site |
| `--allow-full` | off | run even with fewer than 2 open places per volunteer |
| `--run-id` | random | lowercase letters; names the run's addresses and report |
| `--out` | `loadtest-<run>.json` | the report |

Before starting, it checks that signup is open, that there are at least two places per
volunteer, and that the mail reader works. Every 10 s it prints progress. At the end it prints:

- volunteers completed and failed, with the step and error of the first ten failures
- for each kind of request: count, p50 / p95 / max time, and status codes
- mail delay, p50 and p95
- time from start to `/me`, p50 / p95 / max
- the most requests in flight at once

The JSON report has all of that, the number in flight each second, and a **manifest** of the
run's `vol_id`s for `cleanup`. It holds no addresses beyond the made-up `example.org` ones'
prefix. The exit status is 0 only if every volunteer completed.

Watch the portal while it runs: `podman stats <container>` in a second terminal shows its CPU
(one core is its ceiling: one worker) and memory.

### Reading the numbers

- `POST signup/check_email` takes at least 250 ms by design (the response floor).
- Everything else should be tens of milliseconds. If p95 climbs with the number in flight
  while CPU sits near 100% of one core, that's the portal's limit.
- 429s mean a rate limit was hit: check that `--base` is a loopback address, so nginx trusts
  the per-volunteer address. 503s on `check_email` mean the mail send failed.
- Full retries are normal near capacity; failures at `submit` with "no two open shifts" mean
  the schedule ran out of room.

## `cleanup`

```bash
python3 loadtest.py cleanup --manifest loadtest-abcd.json --admin http://127.0.0.1:18180 \
    --username organizer --container bsides-load_portal_1
```

Signs in to the organizer site (the password from `LOADTEST_ADMIN_PASSWORD` or a prompt,
never a flag), makes exactly the manifest's volunteers inactive, waits for any the scheduler
hasn't pulled yet (`--wait`, 180 s), purges them from the scheduler and the portal, and deletes
the run's mail files. Their shift places come back on the next sync. Purging many at once
raises a `volunteer.bulk_purge` alert; that's expected.

On the testbed, `testbed.sh down` throws everything away, so `cleanup` is only needed to run
again on the same testbed.

## The local testbed (`testbed.sh`)

`up` copies this checkout to a temporary directory with a fresh `.env` (new secrets,
`MAIL_BACKEND=file`) and starts it as its own compose project, `bsides-load`, on ports
**18180** (organizer) and **18182** (volunteer). It never touches your own stack, its `.env`,
volumes or `logs/`, or a kept screenshot demo (`bsides-demo`, 18080/18082). It then:

- creates an organizer, `organizer`, with a random password kept in
  `~/.cache/portal-loadtest/password`
- builds a schedule: Saturday and Sunday, four shifts a day that don't overlap, 60 slots in
  each (`LOAD_SLOTS_PER_SHIFT`), so 480 places, enough for 240 volunteers
- uploads a throwaway email key (the private half is deleted) and opens signup

and prints the command to run. `down` removes the containers, volumes and the copy. Needs
podman with podman-compose, rsync, openssl, curl and python3. Settings: `LOAD_PROJECT`,
`LOAD_ADMIN_PORT`, `LOAD_PUBLIC_PORT`, `LOAD_SLOTS_PER_SHIFT`.

## On the real system

Run the tester **on the server**, against loopback, so each volunteer keeps their own address
and the real rate limits stay on. The edge and the tunnel aren't part of this test. Signup
wasn't open to real volunteers when this was written (2026-11-28); if it is when you run it,
choose a quiet window, because everything below stops mail and fills shifts for a while.

The commands assume the deployment is in `~/Scheduler` and its portal container is
`scheduler_portal_1`; check with `podman ps`.

1. **Back up both databases.**
   ```bash
   cd ~/Scheduler
   podman exec scheduler_portal_1 python3 -c "import sqlite3; s = sqlite3.connect('/data/portal.db'); s.backup(sqlite3.connect('/data/portal-before-loadtest.db'))"
   podman exec scheduler_postgres_1 pg_dump -U scheduler -Fc scheduler > ~/pg-before-loadtest.dump
   chmod 600 ~/pg-before-loadtest.dump
   ```
2. **Switch the portal to file mail.** In `.env`, note `MAIL_BACKEND`'s value and set it to
   `file`. While it is, **no mail leaves the portal**: organizer invites, password resets and
   security alerts are written to files too. Then restart the whole stack (down, build, up).
3. **Open signup** in Admin → Volunteer Portal. It needs the email key uploaded.
4. **Check there's room.** The tester stops if there are fewer than 2 open places per
   volunteer and says how many there are. To make room for the test, raise the overage in
   the same dialog (note the old value), or run fewer volunteers.
5. **Copy the tool over.** `rsync` leaves `tools/` off the server, so from your checkout:
   `scp tools/portal_loadtest/loadtest.py "$DEPLOY_HOST:"`
6. **Run it**, on the server, with `podman stats scheduler_portal_1` in a second terminal:
   ```bash
   python3 ~/loadtest.py run --base http://127.0.0.1:8082 --origin https://<PORTAL_PUBLIC_URL host> \
       --container scheduler_portal_1 --users 200 --ramp 120 --think fast
   ```
   (`8082` is `PORTAL_SITE_PORT`'s default.) For a realistic second run, `--think real`.
7. **Clean up**, then check Admin → Pending Volunteers is back to what it was:
   ```bash
   python3 ~/loadtest.py cleanup --manifest loadtest-<run>.json --admin http://127.0.0.1:8080 \
       --username <you> --container scheduler_portal_1
   ```
   (`8080` is `FRONTEND_PORT`'s default.) Signing in from the server itself may also raise a
   low `login.new_network` alert.
8. **Put everything back**: close signup, restore the overage, restore `MAIL_BACKEND`, and
   restart the stack again. Then check that real mail goes out:
   `podman-compose exec portal python mailer.py --test <your address>`.
9. Remove `~/loadtest.py` and the report from the server. Once all is well, `shred -u` the
   Postgres dump; it holds volunteer names and email ciphertext.

## Tests

```bash
python3 -m pytest tools/portal_loadtest -v     # also in run_tests.sh, as its own process
```

The helpers are tested on their own, and two tests run simulated volunteers against the real
portal app on a loopback port, with the real mail reader. nginx isn't in those, so the HTML
pages and the per-volunteer addresses are only checked by a testbed run.
