"""Load test for the volunteer portal: many simulated volunteers, each signing up end to end.

Every simulated volunteer makes the requests the /apply/ pages make, in order, with their own
cookies and their own client address: the landing page and its assets, the questionnaire and
shifts, check_email, the magic link (read from the portal's mail files, so the portal must run
with MAIL_BACKEND=file), verify, check_name, submit, and /me. See README.md.

    python3 loadtest.py run --base http://127.0.0.1:18182 --container bsides-load_portal_1
    python3 loadtest.py cleanup --manifest loadtest-abcd.json --admin http://127.0.0.1:18180
    python3 loadtest.py seed ...        # the local testbed only (testbed.sh calls it)

Standard library only, so it runs on the server with nothing to install (Python 3.9+).
"""
from __future__ import annotations

import argparse
import getpass
import ipaddress
import json
import os
import random
import re
import string
import subprocess  # nosec B404 — runs only the operator's own podman command
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

# Runs inside the portal container (python3 -c): prints {address: newest token} for every mail
# whose To starts with argv[1]. Given `rm` as argv[2], deletes those mails instead.
READER = r"""
import email, email.policy, glob, json, os, re, sys
prefix = sys.argv[1]
newest = {}
for f in glob.glob(os.path.join(os.environ.get('MAIL_DIR', '/app/logs/portal_mail'), '*.eml')):
    try:
        with open(f, 'rb') as fh:
            m = email.message_from_binary_file(fh, policy=email.policy.default)
        to = str(m['To'] or '')
        if not to.startswith(prefix):
            continue
        if sys.argv[2:] == ['rm']:
            os.remove(f)
            continue
        found = re.search(r'[?&]t=([A-Za-z0-9_-]+)', m.get_body(('plain',)).get_content())
        mtime = os.path.getmtime(f)
        if found and (to not in newest or newest[to][0] < mtime):
            newest[to] = (mtime, found.group(1))
    except (OSError, ValueError):
        pass
print(json.dumps({k: v[1] for k, v in newest.items()}))
"""

# Each simulated volunteer's own address, from the benchmarking range (RFC 2544), so the
# portal's per-IP limits see 200 different people, as they would in real life.
CLIENT_NET = ipaddress.ip_network("198.18.0.0/15")

THINK = {   # (reading the page, filling in the form), seconds
    "fast": ((0.0, 2.0), (0.0, 2.0)),
    "real": ((10.0, 40.0), (60.0, 180.0)),
}

USER_AGENT = "portal-loadtest/1.0"
MAIL_WAIT_SEC = 120
FULL_RETRIES = 3
ASSET_RE = re.compile(r'(?:src|href)="(/assets/[^"]+)"')
HTTP_CONFLICT = 409


class LoadTestError(RuntimeError):
    """A step failed in a way that ends one simulated volunteer's run, or the whole test."""


# ── requests and timing ───────────────────────────────────────────────────────

@dataclass
class Stats:
    """Every request's latency and status, by label, plus how many are in flight."""
    lock: threading.Lock = field(default_factory=threading.Lock)
    samples: dict = field(default_factory=dict)       # label -> [(seconds, status)]
    in_flight: int = 0
    series: list = field(default_factory=list)        # (elapsed s, in flight) each second

    def start(self) -> None:
        """Count one request in flight."""
        with self.lock:
            self.in_flight += 1

    def done(self, label: str, seconds: float, status: int) -> None:
        """Record a finished request.

        Args:
            label: What the request was, e.g. ``POST signup/submit``.
            seconds: How long it took.
            status: The HTTP status, or 0 for a network failure.
        """
        with self.lock:
            self.in_flight -= 1
            self.samples.setdefault(label, []).append((seconds, status))


class Client:
    """One browser: its own cookies (kept by name, whatever their Secure flag says, since the
    test talks plain HTTP to nginx on loopback) and its own client address.

    Args:
        base: The site's origin, e.g. ``http://127.0.0.1:18182``.
        stats: Where timings go.
        client_ip: Sent as CF-Connecting-IP, which nginx trusts from loopback. None sends none.
        origin: Sent as Origin on POSTs, as a browser would. None sends none.
    """

    def __init__(self, base: str, stats: Stats | None = None, client_ip: str | None = None,
                 origin: str | None = None):
        self.base = base.rstrip("/")
        self.stats = stats
        self.client_ip = client_ip
        self.origin = origin
        self.cookies: dict = {}

    def request(self, method: str, path: str, fields: dict | None = None,
                label: str | None = None) -> tuple:
        """Make one request and record it.

        Args:
            method: ``GET`` or ``POST``.
            path: The path, from ``/``.
            fields: Form fields for a POST; a list value repeats the field.
            label: The name it's counted under; defaults to the method and path.

        Returns:
            ``(status, body)``: body is the parsed JSON, or the text when it isn't JSON.
        """
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json, text/html"}
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if self.client_ip:
            headers["CF-Connecting-IP"] = self.client_ip
        data = None
        if method == "POST":
            data = urllib.parse.urlencode(fields or {}, doseq=True).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            if self.origin:
                headers["Origin"] = self.origin
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        if self.stats:
            self.stats.start()
        started = time.monotonic()
        status, raw = 0, b""
        try:
            # The operator's own base URL, http(s) only (http_url checks it).
            with urllib.request.urlopen(req, timeout=60) as resp:  # nosec B310
                status, raw = resp.status, resp.read()
                self._keep_cookies(resp.headers.get_all("Set-Cookie") or [])
        except urllib.error.HTTPError as exc:
            status, raw = exc.code, exc.read()
            self._keep_cookies(exc.headers.get_all("Set-Cookie") or [])
        except OSError as exc:      # refused, reset, timed out
            raw = f"{type(exc).__name__}: {exc}".encode()
        finally:
            if self.stats:
                self.stats.done(label or f"{method} {path.split('?')[0]}",
                                time.monotonic() - started, status)
        text = raw.decode("utf-8", "replace")
        try:
            return status, json.loads(text)
        except ValueError:
            return status, text

    def _keep_cookies(self, set_cookies: list) -> None:
        for header in set_cookies:
            pair = header.split(";", 1)[0]
            name, _, value = pair.partition("=")
            if name.strip():
                self.cookies[name.strip()] = value.strip()

    def ok(self, method: str, path: str, fields: dict | None = None,
           label: str | None = None) -> object:
        """`request`, raising unless the status is 2xx.

        Args:
            method: ``GET`` or ``POST``.
            path: The path.
            fields: Form fields for a POST.
            label: The name it's counted under.

        Returns:
            The body.

        Raises:
            LoadTestError: The status wasn't 2xx.
        """
        status, body = self.request(method, path, fields, label)
        if not 200 <= status < 300:
            detail = body.get("detail") if isinstance(body, dict) else str(body)[:200]
            raise LoadTestError(f"{method} {path} -> {status}: {detail}")
        return body


# ── the magic links ───────────────────────────────────────────────────────────

class Mailbox:
    """Reads every test volunteer's newest magic link about once a second, with one command.

    Args:
        command: The argv that runs a Python inside the portal container, e.g.
            ``["podman", "exec", "bsides-load_portal_1", "python3"]``.
        prefix: The address prefix this run's volunteers share.
        interval: Seconds between reads.
    """

    def __init__(self, command: list, prefix: str, interval: float = 1.0):
        self.command = command
        self.prefix = prefix
        self.interval = interval
        self.tokens: dict = {}
        self.cond = threading.Condition()
        self.stopping = threading.Event()
        self.error = ""

    def read_once(self) -> dict:
        """Run the reader once.

        Returns:
            ``{address: newest token}``.

        Raises:
            LoadTestError: The command failed or printed something that isn't the map.
        """
        # argv from the operator's --container, no shell.
        done = subprocess.run([*self.command, "-c", READER, self.prefix],  # nosec B603
                              capture_output=True, text=True, timeout=30, check=False)
        if done.returncode != 0:
            raise LoadTestError(f"mail reader failed ({done.returncode}): "
                                f"{done.stderr.strip()[:300]}")
        return parse_token_map(done.stdout)

    def remove_all(self) -> None:
        """Delete this run's mail files inside the container.

        Raises:
            LoadTestError: The command failed.
        """
        done = subprocess.run([*self.command, "-c", READER, self.prefix, "rm"],  # nosec B603
                              capture_output=True, text=True, timeout=60, check=False)
        if done.returncode != 0:
            raise LoadTestError(f"mail cleanup failed: {done.stderr.strip()[:300]}")

    def run(self) -> None:
        """Poll until `stop()`. Meant for its own thread."""
        while not self.stopping.is_set():
            try:
                found = self.read_once()
            except (LoadTestError, OSError, subprocess.TimeoutExpired) as exc:
                self.error = str(exc)
            else:
                with self.cond:
                    self.tokens.update(found)
                    self.cond.notify_all()
            self.stopping.wait(self.interval)

    def stop(self) -> None:
        """End `run()`, and wake anyone waiting."""
        self.stopping.set()
        with self.cond:
            self.cond.notify_all()

    def wait_for(self, address: str, timeout: float) -> str:
        """The address's token, once one shows up.

        Args:
            address: The address the link was sent to.
            timeout: Seconds to wait.

        Returns:
            The token.

        Raises:
            LoadTestError: None arrived in time.
        """
        deadline = time.monotonic() + timeout
        with self.cond:
            while address not in self.tokens:
                left = deadline - time.monotonic()
                if left <= 0 or self.stopping.is_set():
                    raise LoadTestError(f"no magic link within {timeout:.0f} s"
                                        + (f" (mail reader: {self.error})" if self.error else ""))
                self.cond.wait(left)
            return self.tokens[address]


def parse_token_map(text: str) -> dict:
    """Parse the reader's output.

    Args:
        text: What the reader printed.

    Returns:
        ``{address: token}``.

    Raises:
        LoadTestError: It isn't a JSON object of strings.
    """
    try:
        found = json.loads(text.strip().splitlines()[-1] if text.strip() else "{}")
    except ValueError as exc:
        raise LoadTestError(f"mail reader printed something unexpected: {text[:200]!r}") from exc
    if not isinstance(found, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in found.items()):
        raise LoadTestError("mail reader didn't print an {address: token} map")
    return found


# ── what a volunteer types ────────────────────────────────────────────────────

def letters(n: int, width: int = 3) -> str:
    """A number as letters (``0`` → ``aaa``), since names can't hold digits.

    Args:
        n: The number.
        width: How many letters at least.

    Returns:
        The letters.
    """
    out = ""
    while n or len(out) < width:
        n, rem = divmod(n, 26)
        out = string.ascii_lowercase[rem] + out
    return out


def identity(run_id: str, n: int) -> dict:
    """The name and address of volunteer `n` in a run. Unique, so no duplicate-name matches.

    Args:
        run_id: The run's id (lowercase letters).
        n: The volunteer's number.

    Returns:
        ``first_name``, ``last_name`` and ``email``.
    """
    return {"first_name": "Loadtest",
            "last_name": f"{run_id}{letters(n)}".capitalize(),
            "email": f"{address_prefix(run_id)}{n}@example.org"}


def address_prefix(run_id: str) -> str:
    """What every address in a run starts with, for the mail reader and cleanup.

    Args:
        run_id: The run's id.

    Returns:
        The prefix.
    """
    return f"loadtest.{run_id}."


def answers_for(fields: list, rng: random.Random) -> dict:
    """Answers to whatever the questionnaire asks, the way a volunteer could give them.

    Acknowledgements ticked, checkboxes either way, a choice without a follow-up question,
    one or more of a pick-several, and a required text answered. The same rules as tools/gather-screenshots' answers_for.

    Args:
        fields: The questionnaire, from ``/api/portal/signup/fields``.
        rng: This volunteer's random source.

    Returns:
        The answers.
    """
    out: dict = {}
    for f in fields:
        kind, key = f.get("type"), f.get("key")
        if kind == "ack":
            out[key] = True
        elif kind == "check":
            out[key] = rng.random() < 0.5
        elif kind in {"choice", "select"}:
            plain = [o for o in f.get("options", []) if not o.get("detail")]
            if plain:
                out[key] = rng.choice(plain)["value"]
        elif kind == "multi":
            # One up to the limit, in a random order (the ranking, when ranked).
            values = [o["value"] for o in f.get("options", [])]
            if values:
                out[key] = rng.sample(values, rng.randint(1, f.get("max") or len(values)))
        elif kind == "text" and f.get("required"):
            out[key] = "None"
    return out


def choose_picks(timeslots: list, rng: random.Random) -> tuple:
    """Two prefs that don't overlap, from the shifts still open, and maybe one extra.

    Args:
        timeslots: From ``/api/portal/timeslots``.
        rng: This volunteer's random source.

    Returns:
        ``(prefs, extras)``.

    Raises:
        LoadTestError: No two open shifts fit together.
    """
    open_ = [t for t in timeslots if not t.get("full")]
    rng.shuffle(open_)
    for first in open_:
        for second in open_:
            if second["key"] != first["key"] and second["key"] not in first.get("overlaps", []):
                prefs = [first["key"], second["key"]]
                rest = [t["key"] for t in timeslots if t["key"] not in prefs]
                extras = [rng.choice(rest)] if rest and rng.random() < 0.3 else []
                return prefs, extras
    raise LoadTestError("no two open shifts that don't overlap")


# ── one volunteer ─────────────────────────────────────────────────────────────

@dataclass
class Result:
    """How one simulated volunteer's run went."""
    n: int
    ok: bool = False
    vol_id: str = ""
    error: str = ""
    step: str = ""
    started: float = 0.0
    finished: float = 0.0
    mail_delay: float | None = None
    full_retries: int = 0


@dataclass
class Plan:
    """What every volunteer in a run shares."""
    base: str
    run_id: str
    think: str
    stats: Stats
    mailbox: Mailbox
    assets: list
    origin: str | None
    t0: float
    pages: bool = True      # False: the portal alone, with no nginx serving the HTML (tests)


def think(rng: random.Random, span: tuple) -> None:
    """Pause like a person reading or typing.

    Args:
        rng: The volunteer's random source.
        span: ``(least, most)`` seconds.
    """
    time.sleep(rng.uniform(*span))


def volunteer(plan: Plan, n: int, result: Result) -> None:
    """Sign up one simulated volunteer, start to finish. Fills in `result`.

    Args:
        plan: The run.
        n: Which volunteer.
        result: Where the outcome goes.
    """
    rng = random.Random(f"{plan.run_id}-{n}")
    who = identity(plan.run_id, n)
    ip = str(CLIENT_NET[1 + n])
    c = Client(plan.base, plan.stats, client_ip=ip, origin=plan.origin)
    reading, form = THINK[plan.think]
    result.started = time.monotonic() - plan.t0
    try:
        result.step = "landing"
        if plan.pages:
            c.ok("GET", "/", label="GET / (html)")
            for path in plan.assets:
                c.ok("GET", path, label="GET /assets/*")
        c.ok("GET", "/api/portal/branding")
        c.ok("GET", "/api/portal/landing")
        think(rng, reading)

        result.step = "signup page"
        if plan.pages:
            c.ok("GET", "/apply/signup", label="GET /apply/signup (html)")
        if c.ok("GET", "/api/portal/signup/status").get("state") != "open":
            raise LoadTestError("signup isn't open")
        think(rng, reading)

        result.step = "check_email"
        sent_at = time.monotonic()
        body = c.ok("POST", "/api/portal/signup/check_email", {"email": who["email"]})
        if not body.get("sent"):
            raise LoadTestError(f"check_email didn't send: {body.get('detail')}")

        result.step = "magic link"
        token = plan.mailbox.wait_for(who["email"], MAIL_WAIT_SEC)
        result.mail_delay = time.monotonic() - sent_at

        result.step = "verify"
        if c.ok("POST", "/api/portal/verify", {"t": token}).get("purpose") != "signup":
            raise LoadTestError("the link didn't give a signup session")
        c.ok("GET", "/api/portal/signup/session")
        fields = c.ok("GET", "/api/portal/signup/fields")["fields"]
        timeslots = c.ok("GET", "/api/portal/timeslots")["timeslots"]
        c.ok("POST", "/api/portal/signup/check_name",
             {"first_name": who["first_name"], "last_name": who["last_name"], "handle": ""})
        think(rng, form)

        result.step = "submit"
        result.vol_id = submit(c, who, answers_for(fields, rng), timeslots, rng, result)

        result.step = "me"
        me = c.ok("GET", "/api/portal/me")
        if me.get("volunteer", {}).get("vol_id") != result.vol_id:
            raise LoadTestError("/me doesn't show the new volunteer")
        result.ok, result.step = True, "done"
    except LoadTestError as exc:
        result.error = str(exc)
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        # A reply that isn't the shape the pages expect (an HTML error page, say).
        result.error = f"unexpected reply: {type(exc).__name__}: {exc}"
    finally:
        result.finished = time.monotonic() - plan.t0


def submit(c: Client, who: dict, answers: dict, timeslots: list, rng: random.Random,
           result: Result) -> str:
    """Submit the application; on a shift that filled meanwhile, choose again like the page.

    Args:
        c: The volunteer's client.
        who: Their name.
        answers: Their answers.
        timeslots: The shifts as last fetched.
        rng: Their random source.
        result: Counts the retries.

    Returns:
        The new vol_id.

    Raises:
        LoadTestError: Refused for any other reason, or still full after retrying.
    """
    for attempt in range(FULL_RETRIES + 1):
        prefs, extras = choose_picks(timeslots, rng)
        form = {"first_name": who["first_name"], "last_name": who["last_name"], "handle": "",
                "answers": answers, "prefs": prefs, "extras": extras, "add_any": False}
        status, body = c.request("POST", "/api/portal/signup/submit",
                                 {"signup": json.dumps(form)})
        if 200 <= status < 300:
            return body["vol_id"]
        detail = body.get("detail") if isinstance(body, dict) else None
        if status == HTTP_CONFLICT and isinstance(detail, dict) and detail.get("full") \
                and attempt < FULL_RETRIES:
            result.full_retries += 1
            timeslots = c.ok("GET", "/api/portal/timeslots")["timeslots"]
            continue
        raise LoadTestError(f"submit -> {status}: {detail if detail else str(body)[:200]}")
    raise LoadTestError("submit: still full after retrying")


# ── results ───────────────────────────────────────────────────────────────────

def percentile(values: list, pct: float) -> float | None:
    """The value at a percentile, nearest-rank.

    Args:
        values: The numbers.
        pct: 0-100.

    Returns:
        The value, or None for an empty list.
    """
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, -(-len(ordered) * pct // 100))       # ceil, at least the first
    return ordered[int(rank) - 1]


def summarize(stats: Stats, results: list, config: dict) -> dict:
    """Everything the run measured, as one JSON-ready dict.

    Args:
        stats: The request timings.
        results: Every volunteer's `Result`.
        config: The run's settings, recorded with it.

    Returns:
        The report.
    """
    requests = {}
    for label, samples in sorted(stats.samples.items()):
        secs = [s for s, _ in samples]
        codes: dict = {}
        for _, status in samples:
            codes[str(status)] = codes.get(str(status), 0) + 1
        requests[label] = {"count": len(samples), "p50_ms": _ms(percentile(secs, 50)),
                           "p95_ms": _ms(percentile(secs, 95)), "max_ms": _ms(max(secs)),
                           "status": codes}
    done = [r for r in results if r.ok]
    delays = [r.mail_delay for r in results if r.mail_delay is not None]
    spans = [r.finished - r.started for r in done]
    return {
        "config": config,
        "users": {"total": len(results), "completed": len(done),
                  "failed": len(results) - len(done),
                  "full_retries": sum(r.full_retries for r in results)},
        "failures": [{"n": r.n, "step": r.step, "error": r.error}
                     for r in results if not r.ok],
        "requests": requests,
        "mail_delay_s": {"p50": _round(percentile(delays, 50)),
                         "p95": _round(percentile(delays, 95))},
        "completion_s": {"p50": _round(percentile(spans, 50)),
                         "p95": _round(percentile(spans, 95)),
                         "max": _round(max(spans) if spans else None)},
        "in_flight": stats.series,
        "manifest": {"run_id": config["run_id"], "prefix": address_prefix(config["run_id"]),
                     "vol_ids": [r.vol_id for r in results if r.vol_id]},
    }


def _ms(seconds: float | None) -> int | None:
    return None if seconds is None else round(seconds * 1000)


def _round(seconds: float | None) -> float | None:
    return None if seconds is None else round(seconds, 1)


def print_report(report: dict) -> None:
    """Print the report as a few readable tables.

    Args:
        report: From `summarize`.
    """
    u = report["users"]
    print(f"\nUsers: {u['completed']} of {u['total']} completed, {u['failed']} failed"
          f" ({u['full_retries']} resubmits after a shift filled)")
    print(f"\n{'request':<34}{'count':>7}{'p50 ms':>9}{'p95 ms':>9}{'max ms':>9}  status")
    for label, r in report["requests"].items():
        codes = " ".join(f"{k}×{v}" for k, v in sorted(r["status"].items()))
        print(f"{label:<34}{r['count']:>7}{r['p50_ms']:>9}{r['p95_ms']:>9}{r['max_ms']:>9}  "
              f"{codes}")
    md, cs = report["mail_delay_s"], report["completion_s"]
    print(f"\nMail delay (check_email → token seen): p50 {md['p50']} s, p95 {md['p95']} s")
    print(f"Start to /me: p50 {cs['p50']} s, p95 {cs['p95']} s, max {cs['max']} s")
    peak = max((n for _, n in report["in_flight"]), default=0)
    print(f"Most requests in flight at once: {peak}")
    if report["failures"]:
        print("\nFailures (first 10):")
        for f in report["failures"][:10]:
            print(f"  #{f['n']} at {f['step']}: {f['error']}")


# ── commands ──────────────────────────────────────────────────────────────────

def preflight(c: Client, users: int, allow_full: bool, mailbox: Mailbox) -> list:
    """Check the portal is ready for a run, and find the page's assets.

    Args:
        c: A client with no client address of its own.
        users: How many volunteers will sign up.
        allow_full: Run even if there's too little room.
        mailbox: Checked once, so a wrong --container fails now rather than per volunteer.

    Returns:
        The asset paths ``index.html`` references.

    Raises:
        LoadTestError: Signup isn't open, there isn't room, or the mail can't be read.
    """
    state = c.ok("GET", "/api/portal/signup/status").get("state")
    if state != "open":
        raise LoadTestError(f"signup is {state!r}, not open")
    timeslots = c.ok("GET", "/api/portal/timeslots")["timeslots"]
    room = sum(t.get("remaining", 0) for t in timeslots)
    print(f"• signup is open: {len(timeslots)} shifts, {room} places left")
    if room < 2 * users and not allow_full:
        raise LoadTestError(f"{users} volunteers need {2 * users} places and there are {room}; "
                            "run fewer, add room, or pass --allow-full")
    _status, html = c.request("GET", "/")
    assets = sorted(set(ASSET_RE.findall(html if isinstance(html, str) else "")))
    print(f"• the page loads {len(assets)} assets")
    mailbox.read_once()
    print("• the mail reader works")
    return assets


def sample_in_flight(stats: Stats, t0: float, stop: threading.Event) -> None:
    """Record requests in flight once a second until `stop`.

    Args:
        stats: Where to record.
        t0: The run's start.
        stop: Set to end.
    """
    while not stop.wait(1.0):
        with stats.lock:
            stats.series.append((round(time.monotonic() - t0), stats.in_flight))


def cmd_run(args: argparse.Namespace) -> int:
    """The test itself.

    Args:
        args: The parsed command line.

    Returns:
        The exit status: 0 when every volunteer completed.
    """
    # A label, not a secret.
    run_id = args.run_id or "".join(
        random.choice(string.ascii_lowercase) for _ in range(4))  # nosec B311
    stats = Stats()
    mailbox = Mailbox(container_command(args.container), address_prefix(run_id))
    try:
        assets = preflight(Client(args.base), args.users, args.allow_full, mailbox)
    except LoadTestError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 2
    t0 = time.monotonic()
    plan = Plan(args.base, run_id, args.think, stats, mailbox, assets, args.origin, t0)
    config = {"run_id": run_id, "base": args.base, "users": args.users, "ramp_s": args.ramp,
              "think": args.think, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    print(f"• run {run_id}: {args.users} volunteers over {args.ramp} s, think {args.think}")

    stop = threading.Event()
    helpers = [threading.Thread(target=mailbox.run, daemon=True),
               threading.Thread(target=sample_in_flight, args=(stats, t0, stop), daemon=True)]
    for h in helpers:
        h.start()
    results = [Result(n) for n in range(args.users)]
    threads = []
    for n in range(args.users):
        delay = (args.ramp * n / args.users) - (time.monotonic() - t0)
        if delay > 0:
            time.sleep(delay)
        t = threading.Thread(target=volunteer, args=(plan, n, results[n]), daemon=True)
        t.start()
        threads.append(t)
    last = 0.0
    while any(t.is_alive() for t in threads):
        time.sleep(0.5)
        if time.monotonic() - last >= 10:
            last = time.monotonic()
            done = sum(1 for r in results if r.finished)
            print(f"  {round(last - t0)} s: {done} finished, {stats.in_flight} requests in flight")
    stop.set()
    mailbox.stop()

    report = summarize(stats, results, config)
    out = args.out or f"loadtest-{run_id}.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    print_report(report)
    print(f"\nReport and manifest: {out}")
    print(f"Clean up with: {sys.argv[0]} cleanup --manifest {out} --admin <organizer site> "
          f"--container {args.container}")
    return 0 if report["users"]["failed"] == 0 else 1


def container_command(container: str) -> list:
    """The argv that runs Python inside the portal container.

    Args:
        container: The container's name (``podman ps``).

    Returns:
        The argv.
    """
    return ["podman", "exec", container, "python3"]


def organizer(admin: str, username: str) -> Client:
    """Sign in to the organizer site. The password comes from LOADTEST_ADMIN_PASSWORD or a
    prompt, never a flag (it would land in the shell history).

    Args:
        admin: The organizer site's origin.
        username: The organizer's username.

    Returns:
        A signed-in client.
    """
    password = os.environ.get("LOADTEST_ADMIN_PASSWORD") or getpass.getpass(
        f"Password for {username} on {admin}: ")
    c = Client(admin)
    c.ok("POST", "/api/login", {"username": username, "password": password})
    return c


def cmd_cleanup(args: argparse.Namespace) -> int:
    """Remove one run's volunteers from the scheduler and the portal, and its mail.

    Args:
        args: The parsed command line.

    Returns:
        The exit status.
    """
    with open(args.manifest, encoding="utf-8") as f:
        manifest = json.load(f)["manifest"]
    ids = manifest["vol_ids"]
    c = organizer(args.admin, args.username)
    print(f"• {len(ids)} volunteers in run {manifest['run_id']}")
    waiting = list(ids)
    deadline = time.monotonic() + args.wait
    while waiting:
        still = []
        for vol_id in waiting:
            status, body = c.request("POST", "/api/admin/volunteers/set_inactive",
                                     {"vol_id": vol_id, "inactive": "1"})
            if status == 404:           # not pulled from the portal yet
                still.append(vol_id)
            elif not 200 <= status < 300:
                print(f"✗ set_inactive {vol_id} -> {status}: {body}", file=sys.stderr)
                return 1
        waiting = still
        if waiting:
            if time.monotonic() > deadline:
                print(f"✗ {len(waiting)} never reached the scheduler: {', '.join(waiting)}",
                      file=sys.stderr)
                return 1
            c.request("POST", "/api/admin/portal/sync_now")
            time.sleep(3)
    print("• all made inactive")
    for i in range(0, len(ids), 500):
        batch = ids[i:i + 500]
        confirm = batch[0] if len(batch) == 1 else str(len(batch))
        body = c.ok("POST", "/api/admin/volunteers/purge", {"vol_ids": batch, "confirm": confirm})
        print(f"• purged {len(body.get('purged', []))}")
    Mailbox(container_command(args.container), manifest["prefix"]).remove_all()
    print("• removed the run's mail files")
    return 0


def schedule_config(slots_per_shift: int) -> dict:
    """A two-day schedule with four shifts a day that don't overlap, for the local testbed.

    Args:
        slots_per_shift: Slots in each shift, split over three categories.

    Returns:
        The ``/api/schedule/build`` config.
    """
    days = [{"key": "sat", "title": "Saturday", "date": "2027-04-24"},
            {"key": "sun", "title": "Sunday", "date": "2027-04-25"}]
    shifts = [("0800", "0800-1000"), ("1030", "1030-1230"), ("1300", "1300-1500"),
              ("1530", "1530-1730")]
    times = [{"key": k, "title": t, "day_keys": ["sat", "sun"]} for k, t in shifts]
    per_cat = -(-slots_per_shift // 3)
    cats = []
    for name, prefix in (("Registration", "reg"), ("Security", "sec"), ("Floater", "flt")):
        counts = {f"{d['key']}|{k}": per_cat for d in days for k, _ in shifts}
        cats.append({"name": name, "prefix": prefix, "label": name, "counts": counts})
    return {"days": days, "times": times, "categories": cats}


def cmd_seed(args: argparse.Namespace) -> int:
    """Set up a fresh local testbed: organizer, a big schedule, an email key, signup open.

    Args:
        args: The parsed command line.

    Returns:
        The exit status.
    """
    password = os.environ.get("LOADTEST_ADMIN_PASSWORD", "")
    if len(password) < 8:
        print("✗ set LOADTEST_ADMIN_PASSWORD (8+ characters)", file=sys.stderr)
        return 2
    c = Client(args.admin)
    if not c.ok("GET", "/api/setup_status").get("has_users"):
        c.ok("POST", "/api/setup/create_admin", {"username": args.username, "password": password})
        print(f"• created organizer {args.username}")
    c = organizer(args.admin, args.username)
    built = c.ok("POST", "/api/schedule/build",
                 {"config": json.dumps(schedule_config(args.slots_per_shift))})
    print(f"• schedule: {built.get('slots_created')} slots created")
    with open(args.pubkey, encoding="utf-8") as f:
        c.ok("POST", "/api/email_pubkey", {"pubkey": f.read()})
    c.ok("POST", "/api/admin/portal/settings", {"signup_open": "1"})
    pub = Client(args.base)
    for _ in range(60):
        c.request("POST", "/api/admin/portal/sync_now")
        if pub.ok("GET", "/api/portal/signup/status").get("state") == "open":
            print("• signup is open on the portal")
            return 0
        time.sleep(2)
    print("✗ the portal never opened signup", file=sys.stderr)
    return 1


def http_url(value: str) -> str:
    """argparse type: an http(s) origin.

    Args:
        value: What was typed.

    Returns:
        It, without a trailing slash.

    Raises:
        argparse.ArgumentTypeError: Not http:// or https://.
    """
    if not re.match(r"^https?://[^\s/]+", value):
        raise argparse.ArgumentTypeError("must start with http:// or https://")
    return value.rstrip("/")


def parse_args(argv: list) -> argparse.Namespace:
    """The command line.

    Args:
        argv: The arguments, without the program name.

    Returns:
        The parsed arguments.
    """
    p = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="run the load test")
    run.add_argument("--base", type=http_url, required=True,
                     help="the public site on loopback, e.g. http://127.0.0.1:8082")
    run.add_argument("--container", required=True, help="the portal container (podman ps)")
    run.add_argument("--users", type=int, default=200)
    run.add_argument("--ramp", type=float, default=120, help="seconds over which users start")
    run.add_argument("--think", choices=sorted(THINK), default="fast")
    run.add_argument("--origin", type=http_url,
                     help="Origin sent on POSTs, as a browser would: PORTAL_PUBLIC_URL")
    run.add_argument("--allow-full", action="store_true",
                     help="run even if there are fewer than 2 places per user")
    run.add_argument("--run-id", help="lowercase letters; random by default")
    run.add_argument("--out", help="report file (default loadtest-<run>.json)")

    clean = sub.add_parser("cleanup", help="purge one run's volunteers and mail")
    clean.add_argument("--manifest", required=True)
    clean.add_argument("--admin", type=http_url, required=True,
                       help="the organizer site on loopback, e.g. http://127.0.0.1:8080")
    clean.add_argument("--username", default="organizer")
    clean.add_argument("--container", required=True, help="the portal container (podman ps)")
    clean.add_argument("--wait", type=float, default=180,
                       help="seconds to wait for the scheduler to pull the volunteers")

    seed = sub.add_parser("seed", help="set up the local testbed (testbed.sh runs this)")
    seed.add_argument("--admin", type=http_url, required=True)
    seed.add_argument("--base", type=http_url, required=True)
    seed.add_argument("--username", default="organizer")
    seed.add_argument("--pubkey", required=True, help="PEM public key file")
    seed.add_argument("--slots-per-shift", type=int, default=60)

    args = p.parse_args(argv)
    if args.cmd == "run" and args.run_id and not re.fullmatch(r"[a-z]{1,12}", args.run_id):
        p.error("--run-id must be 1-12 lowercase letters")
    return args


def main(argv: list | None = None) -> int:
    """Entry point.

    Args:
        argv: The arguments; the process's by default.

    Returns:
        The exit status.
    """
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        return {"run": cmd_run, "cleanup": cmd_cleanup, "seed": cmd_seed}[args.cmd](args)
    except LoadTestError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
