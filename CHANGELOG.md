# Changelog

What changed in each release of Volunteer Manager. Newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). Add to **Unreleased** as changes land; it becomes
the release's section when it's tagged (docs/operations/releasing.md).

A release that needs anything beyond the usual deploy (copy, build, restart: Deployment →
Shipping a change) starts with **Upgrade notes**: what to do, in order, and what to check
afterwards. No upgrade notes means nothing extra to do.

## [Unreleased] - 1.1.1

### Upgrade notes

In short:

1. **PostgreSQL now starts as uid 70, not root**, so check before the restart that its volume
   belongs to uid 70 (Deployment → Upgrading PostgreSQL).

### Added
- **Signup steps as an accordion, with extra text.** The signup form's shifts and
  additional-questions steps are now accordions, with one panel open at a time. On the shifts
  step, the two shifts and "Also available if needed" come first, then the questions. Each
  panel's title is its heading, with the answer and a Required / Optional / Done badge
  beside it. Pressing Next with something missing opens the panel that needs it: the shifts
  panel without two shifts picked, or the unanswered question. Every question has a new
  optional **extra text** in the questionnaire editor, shown under the title when a
  volunteer opens it; left blank, nothing extra shows. My info's edit form stays a flat list
  and shows the extra text under each title.
- **Shorter default questions.** The default questionnaire's long titles are now short
  ("Arrive 15 minutes early", "Will you come to the Volunteer and Speaker Dinner?"), with
  their wording moved to extra text. This only changes the form if you've never saved the
  questionnaire. If you have, your saved questions stay as they are: shorten them in the
  editor, or use **Reset to default** to pick up the new defaults.
- **"Pick several" questions.** The questionnaire has a new question type for questions
  such as "Which positions would you like?". Volunteers tick any number of options, or up to
  a limit set with **Pick up to**. With **Rank them** on, they also put their picks in order
  with up and down buttons. Answers show in Pending Volunteers and the volunteer list,
  numbered when ranked, and can be changed from My info when the question allows it. Deploy
  the scheduler and the portal together: an older portal refuses a questionnaire with this
  type, so the content sync fails until it's updated.
- **Check in by name.** **Check In Volunteer** now has a **Find by name** box beside the
  scanner, for a volunteer without their schedule email. Each match lists their shifts with
  whether each is checked in (kept live, including check-ins at another desk), marks the one
  starting nearest now as **Next**, and checks in with the same early/late confirm as a scan.
- **Portal load test** (`tools/portal_loadtest/`). Simulated volunteers, 200 by default, each
  complete a whole application at once (landing page to `/me`), with their own cookies and
  client address, so the real rate limits stay on. Needs `MAIL_BACKEND=file`; the magic links
  are read from the portal's mail files. Reports latency per request, failures, and a list of
  the test volunteers that `cleanup` purges. `testbed.sh` runs it on a throwaway local stack;
  the README has the checklist for the real system.

### Fixed
- **A slow mail send no longer stalls the volunteer portal.** Sending a sign-in or signup
  link ran on the portal's only event loop, so every other volunteer's request waited while
  Microsoft Graph answered (up to 30 s if it hung). Those sends, and the scheduler's admin
  mail, now run in the thread pool.
- **A failed send says so.** When the mail relay refuses or fails a sign-in or signup link
  (over its rate limit, busy, or Microsoft unreachable), the volunteer sees "We couldn't send
  the email just now. Please try again in a minute." (a 503 with `Retry-After: 60`) instead of
  a blank error. The portal audit log records `request_link.mail_failed` /
  `signup.check_email.mail_failed`.
- **The mail relay sends at most 2 messages to Graph at once** (`RELAY_MAX_CONCURRENT`).
  Graph allows 4 concurrent requests per mailbox and refuses the rest; a send that waits more
  than 10 s for a slot is a 429, which the portal shows as the message above.

### Changes
- **Overbook by rounds up.** A timeslot's signup capacity is now its slots plus the overage,
  rounded up rather than down, so any overage above 0% gives every timeslot at least one
  extra place (4 slots at 20% offer 5, not 4). Shift Demand's **offered** uses the same
  figure. Timeslots whose result isn't a whole number offer one more place after the next
  sync.
- The PostgreSQL image is built here (`postgres/Dockerfile`) from `postgres:18-alpine`: it
  takes Alpine's current fixes and drops `gosu`, which held almost all of the published
  image's scanner findings. It starts as the `postgres` user (uid 70) instead of root.

## [1.1] - 2026-11-23

Audit log, security alerts and stricter input checks.

### Upgrade notes

The full checklist is
[Deployment → Upgrading to 1.1](https://securgeek.github.io/volunteer-manager/latest/operations/deployment/#upgrading-to-11-audit-log-and-alerts).
In short:

1. **Back up both databases**, then ship the release and **restart the whole stack**: the
   backend, portal and frontend (nginx) all change and must run together. A backend without
   the new portal can't send alert emails.
2. **Migrations run by themselves** on start: backend schema 19 → 20, portal 7 → 8. Both
   only add tables and columns, so the 1.0 code still runs on them if you need to roll back.
3. **`.env`** (both optional): `PORTAL_STRICT=report` is the default; set
   `AUDIT_RETENTION_DAYS` for a retention other than 365 days.
4. **Alert emails** start out going to the earliest organizer account only. Make sure that
   account has an email in Profile, tick anyone else under **Security alerts** in
   Admin → Users, then press **Send test alert** in Admin → Audit Log.
5. **Logs:** `logs/audit.log` stops growing and `logs/audit.jsonl` takes over. Archive the old
   file if you like, and set up rotation for the new one (Deployment → Backups).
6. **A few days later**, if Admin → Audit Log shows no `portal.anomaly` events from real
   volunteers, set `PORTAL_STRICT=enforce` and restart the portal.

If you ran a pre-release 1.1 build: its `users.audit_access` is replaced by
`users.audit_alerts`, ticked on the earliest organizer only. Re-tick anyone else.

Developers: `tools/gather-screenshots` now needs Node 22.12 or later.

### Added

- **Audit log** (Admin → Audit Log, for every organizer). Every sign-in and failed attempt,
  account and role change, schedule and volunteer change, export API call and refused request
  is recorded and searchable: filter by kind of event, severity, who, address, site or text,
  and expand a row for its details. Written to `logs/audit.jsonl` and to the new
  `audit_events` table.
- **Security alert emails** to the organizers ticked under **Security alerts** in
  Admin → Users: bursts of failed sign-ins and password sprays; new or changed accounts and
  roles; someone else's password, passkeys or reset address changed; a new email key or export
  API key; sign-ins or key use from a new network; attack patterns in requests; and input the
  volunteer pages could never send. At most once an hour per cause, then a summary of
  anything held back. **Send test alert** checks the mail path end to end.
- **Request watching** in the backend and the portal (`security_signals.py`, the same file in
  both): SQL and script injection, path traversal, scanners and probing, cross-site writes and
  forged session cookies. It only watches; the portal's findings reach the backend's audit log
  over the sync API.
- **Strict input rules** shared by the volunteer pages (`frontend/src/lib/portal_rules.js`)
  and the portal (`portal/validation.py`), held together by one list of test cases. Input that
  breaks them is a `portal.anomaly`: alerted on, and refused when `PORTAL_STRICT=enforce`.
- Settings `AUDIT_RETENTION_DAYS` (default 365) and `PORTAL_STRICT` (default `report`).
- Docs: Deployment → *Upgrading to 1.1*, audit-log rotation, an architecture diagram from a
  hostile request to an alert, and the organizer guide to the audit log and alerts.

### Changed

- The audit log is structured JSON (`logs/audit.jsonl`); the free-text `logs/audit.log` is no
  longer written.
- The sign-in page says how long to wait after too many wrong passwords, instead of "Invalid
  username or password".
- The volunteer pages explain a bad name, handle, email or answer in the form before sending,
  and say so when a sign-in link is damaged.
- The docs site is titled **Volunteer Manager**; the conference is spelled "BSidesCharm"
  throughout, and the maintenance page no longer names a conference.
- `tools/gather-screenshots` moves to `puppeteer-core` 25 and needs **Node 22.12+**; it
  reinstalls its packages when its lock file changes.
- Schema: backend 20 (`audit_events`, `users.audit_alerts`), portal 8
  (`portal_security_events`). Both migrate on start.
- nginx caps volunteer-portal request bodies at 64 KB.

### Fixed

- A username containing a NUL character crashed sign-in with a server error; any request
  carrying one is now refused with a 400.
- `sessions.ip_addr` recorded the proxy's address instead of the client's.

### Security

- The old audit log wrote a failed sign-in's username verbatim, so one containing a newline
  could forge log lines. Every line is now JSON with non-ASCII escaped.
- Failed password sign-ins are rate limited, per username and address (successes never
  count, so a check-in desk on the venue network can't lock itself out).
- Sign-in no longer reveals which usernames exist through response time.
- Alert emails are defanged (details an attacker typed can't arrive as clickable links) and
  have their own hourly mail allowance, apart from password resets.
- `tools/gather-screenshots`: six Dependabot alerts closed (`extract-zip`, `basic-ftp`, `zod`).

## [1.0.1] — 2026-11-22

### Fixed

- The portal's code reference named the database setting `PORTAL_DB_PATH`; it's `PORTAL_DB`.
- CSV imports say why a row wasn't saved in plain words, rather than the database's message.
- A failed invite email says it couldn't be sent and to copy the link.

### Security

- CodeQL fixes: the portal's verify page shows only a real token's shape, HTML-escaped; the
  email and link patterns can't backtrack on hostile input; the plain-text email renderer caps
  alt text and addresses.

### Added

- README screenshots, and `tools/gather-screenshots` to retake them on a throwaway demo stack.
- Refreshed interaction diagrams, including the export API.

## [1.0.0] — 2026-11-21

First release: the volunteer portal (call for volunteers, email-first signup with magic-link
sign-in, shift picking, self-service changes), the organizer app (schedule builder and editor,
approvals, assignment, schedule emails with check-in QR codes, check-in, radios, notes and
ratings, passkey or password sign-in with roles), the read-only export API, and email
addresses stored only encrypted to an offline key.

[Unreleased]: https://github.com/securgeek/volunteer-manager/compare/v1.0.1...HEAD
[1.0.1]: https://github.com/securgeek/volunteer-manager/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/securgeek/volunteer-manager/releases/tag/v1.0.0
# Changelog

What changed in each release of Volunteer Manager. Newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). Add to **Unreleased** as changes land; it becomes
the release's section when it's tagged (docs/operations/releasing.md).

A release that needs anything beyond the usual deploy (copy, build, restart: Deployment →
Shipping a change) starts with **Upgrade notes**: what to do, in order, and what to check
afterwards. No upgrade notes means nothing extra to do.

## [Unreleased] — 1.1

Audit log, security alerts and stricter input checks.

### Upgrade notes

The full checklist is
[Deployment → Upgrading to 1.1](https://securgeek.github.io/volunteer-manager/latest/operations/deployment/#upgrading-to-11-audit-log-and-alerts).
In short:

1. **Back up both databases**, then ship the release and **restart the whole stack**: the
   backend, portal and frontend (nginx) all change and must run together. A backend without
   the new portal can't send alert emails.
2. **Migrations run by themselves** on start: backend schema 19 → 20, portal 7 → 8. Both
   only add tables and columns, so the 1.0 code still runs on them if you need to roll back.
3. **`.env`** (both optional): `PORTAL_STRICT=report` is the default; set
   `AUDIT_RETENTION_DAYS` for a retention other than 365 days.
4. **Alert emails** start out going to the earliest organizer account only. Make sure that
   account has an email in Profile, tick anyone else under **Security alerts** in
   Admin → Users, then press **Send test alert** in Admin → Audit Log.
5. **Logs:** `logs/audit.log` stops growing and `logs/audit.jsonl` takes over. Archive the old
   file if you like, and set up rotation for the new one (Deployment → Backups).
6. **A few days later**, if Admin → Audit Log shows no `portal.anomaly` events from real
   volunteers, set `PORTAL_STRICT=enforce` and restart the portal.
7. **PostgreSQL now starts as uid 70, not root**, so check before the restart that its volume
   belongs to uid 70 (Deployment → Upgrading PostgreSQL).

If you ran a pre-release 1.1 build: its `users.audit_access` is replaced by
`users.audit_alerts`, ticked on the earliest organizer only. Re-tick anyone else.

Developers: `tools/gather-screenshots` now needs Node 22.12 or later.

### Added

- **Audit log** (Admin → Audit Log, for every organizer). Every sign-in and failed attempt,
  account and role change, schedule and volunteer change, export API call and refused request
  is recorded and searchable: filter by kind of event, severity, who, address, site or text,
  and expand a row for its details. Written to `logs/audit.jsonl` and to the new
  `audit_events` table.
- **Security alert emails** to the organizers ticked under **Security alerts** in
  Admin → Users: bursts of failed sign-ins and password sprays; new or changed accounts and
  roles; someone else's password, passkeys or reset address changed; a new email key or export
  API key; sign-ins or key use from a new network; attack patterns in requests; and input the
  volunteer pages could never send. At most once an hour per cause, then a summary of
  anything held back. **Send test alert** checks the mail path end to end.
- **Request watching** in the backend and the portal (`security_signals.py`, the same file in
  both): SQL and script injection, path traversal, scanners and probing, cross-site writes and
  forged session cookies. It only watches; the portal's findings reach the backend's audit log
  over the sync API.
- **Strict input rules** shared by the volunteer pages (`frontend/src/lib/portal_rules.js`)
  and the portal (`portal/validation.py`), held together by one list of test cases. Input that
  breaks them is a `portal.anomaly`: alerted on, and refused when `PORTAL_STRICT=enforce`.
- Settings `AUDIT_RETENTION_DAYS` (default 365) and `PORTAL_STRICT` (default `report`).
- Docs: Deployment → *Upgrading to 1.1*, audit-log rotation, an architecture diagram from a
  hostile request to an alert, and the organizer guide to the audit log and alerts.

### Changed

- The audit log is structured JSON (`logs/audit.jsonl`); the free-text `logs/audit.log` is no
  longer written.
- The sign-in page says how long to wait after too many wrong passwords, instead of "Invalid
  username or password".
- The volunteer pages explain a bad name, handle, email or answer in the form before sending,
  and say so when a sign-in link is damaged.
- The docs site is titled **Volunteer Manager**; the conference is spelled "BSidesCharm"
  throughout, and the maintenance page no longer names a conference.
- `tools/gather-screenshots` moves to `puppeteer-core` 25 and needs **Node 22.12+**; it
  reinstalls its packages when its lock file changes.
- Schema: backend 20 (`audit_events`, `users.audit_alerts`), portal 8
  (`portal_security_events`). Both migrate on start.
- nginx caps volunteer-portal request bodies at 64 KB.
- The PostgreSQL image is built here (`postgres/Dockerfile`) from `postgres:18-alpine`: it
  takes Alpine's current fixes and drops `gosu`, which held almost all of the published
  image's scanner findings. It starts as the `postgres` user (uid 70) instead of root.

### Fixed

- A username containing a NUL character crashed sign-in with a server error; any request
  carrying one is now refused with a 400.
- `sessions.ip_addr` recorded the proxy's address instead of the client's.

### Security

- The old audit log wrote a failed sign-in's username verbatim, so one containing a newline
  could forge log lines. Every line is now JSON with non-ASCII escaped.
- Failed password sign-ins are rate limited, per username and address (successes never
  count, so a check-in desk on the venue network can't lock itself out).
- Sign-in no longer reveals which usernames exist through response time.
- Alert emails are defanged (details an attacker typed can't arrive as clickable links) and
  have their own hourly mail allowance, apart from password resets.
- `tools/gather-screenshots`: six Dependabot alerts closed (`extract-zip`, `basic-ftp`, `zod`).

## [1.0.1] — 2026-11-22

### Fixed

- The portal's code reference named the database setting `PORTAL_DB_PATH`; it's `PORTAL_DB`.
- CSV imports say why a row wasn't saved in plain words, rather than the database's message.
- A failed invite email says it couldn't be sent and to copy the link.

### Security

- CodeQL fixes: the portal's verify page shows only a real token's shape, HTML-escaped; the
  email and link patterns can't backtrack on hostile input; the plain-text email renderer caps
  alt text and addresses.

### Added

- README screenshots, and `tools/gather-screenshots` to retake them on a throwaway demo stack.
- Refreshed interaction diagrams, including the export API.

## [1.0.0] — 2026-11-21

First release: the volunteer portal (call for volunteers, email-first signup with magic-link
sign-in, shift picking, self-service changes), the organizer app (schedule builder and editor,
approvals, assignment, schedule emails with check-in QR codes, check-in, radios, notes and
ratings, passkey or password sign-in with roles), the read-only export API, and email
addresses stored only encrypted to an offline key.

[Unreleased]: https://github.com/securgeek/volunteer-manager/compare/v1.0.1...HEAD
[1.0.1]: https://github.com/securgeek/volunteer-manager/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/securgeek/volunteer-manager/releases/tag/v1.0.0
