"""The access log, one line per request in the frontend nginx's layout.

**The same file in `backend/` and `portal/`**; `backend/test_access_log.py` fails if the
copies differ, so edit one and copy it. Each app passes what differs: its `client_ip` and its
`quiet_paths`.

uvicorn's own access log shows the address of the connection, which is always the frontend
nginx, and has no User-Agent. This middleware writes instead what nginx's default `main`
format does, with the client resolved the way the rest of the app resolves it (the address
its audit log and rate limits use):

    203.0.113.5 - [02/Dec/2026:14:03:11 +0000] "POST /api/portal/request_link HTTP/1.1"
        200 41 "https://…/apply/" "Mozilla/5.0 …"

(one line in the log; split here to fit).

`main.py` turns uvicorn's access log off, so a request is logged once. A line is written when
the response finishes, so a long stream (the backend's `/api/events`) is logged when it
closes, with every byte it sent.
"""
import logging
import re
from datetime import datetime, timezone
from collections.abc import Callable

from starlette.requests import Request

log = logging.getLogger("access_log")

# The longest referer or User-Agent written.
MAX_FIELD = 400

# Single-use tokens travel as `t=` in a query: the portal's old GET /api/portal/verify, the
# backend's GET /api/invites/check and /api/password_reset/check. Short-lived, but they have
# no business in a log.
_TOKEN_PARAM = re.compile(r"(^|&)t=[^&]*")

_GET = "GET"
_ERROR_STATUS = 400
_SERVER_ERROR = 500
_HTTP, _START, _BODY = "http", "http.response.start", "http.response.body"

# Printable ASCII, less the two characters that would end or confuse a quoted field.
_PLAIN = frozenset(chr(c) for c in range(0x20, 0x7F)) - {'"', "\\"}


def escape(text: str) -> str:
    """Escape a value for a quoted log field the way nginx does: `"`, `\\`, control
    characters and anything outside printable ASCII become `\\xHH`, so a crafted header
    can't end the field or forge a line.

    Args:
        text: The raw value.

    Returns:
        The escaped value.
    """
    return "".join(c if c in _PLAIN else f"\\x{ord(c):02X}" for c in text)


def request_line(scope: dict) -> str:
    """The request line as sent: method, path with query, protocol. The `t=` token is
    masked.

    Args:
        scope: The ASGI HTTP scope.

    Returns:
        `METHOD /path?query HTTP/x.y`, escaped.
    """
    raw = scope.get("raw_path")
    path = raw.decode("latin-1") if raw else scope.get("path", "")
    query = scope.get("query_string", b"").decode("latin-1")
    if query:
        path += "?" + _TOKEN_PARAM.sub(r"\1t=***", query)
    return escape(f"{scope.get('method', '')} {path} HTTP/{scope.get('http_version', '1.1')}")


def is_quiet(method: str, path: str, status: int, quiet_paths: frozenset[str]) -> bool:
    """Whether a request is a successful poll, left out of the log.

    Args:
        method: The HTTP method.
        path: The path, without the query.
        status: The response status.
        quiet_paths: The app's poll paths.

    Returns:
        True for a successful GET of one of `quiet_paths`. A failing one still logs.
    """
    return method == _GET and path in quiet_paths and status < _ERROR_STATUS


class AccessLog:
    """ASGI middleware writing one `access_log` line per HTTP request, after it finishes.

    Args:
        app: The ASGI app it wraps.
        client_ip: The app's own way of reading the client's address from a request.
        quiet_paths: Paths whose successful GETs are left out: polls that arrive every few
            seconds and say nothing, such as the container healthcheck.
    """

    def __init__(self, app, *, client_ip: Callable[[Request], str],
                 quiet_paths: tuple[str, ...] = ()):
        self.app = app
        self.client_ip = client_ip
        self.quiet_paths = frozenset(quiet_paths)

    async def __call__(self, scope, receive, send):
        """Pass the request through, counting the status and body bytes on the way out.

        Args:
            scope: The ASGI scope. Anything but `http` (lifespan) passes untouched.
            receive: The ASGI receive channel.
            send: The ASGI send channel.
        """
        if scope["type"] != _HTTP:
            await self.app(scope, receive, send)
            return
        sent = {"status": _SERVER_ERROR, "bytes": 0}

        async def counting_send(message):
            if message["type"] == _START:
                sent["status"] = message["status"]
            elif message["type"] == _BODY:
                sent["bytes"] += len(message.get("body", b""))
            await send(message)

        try:
            await self.app(scope, receive, counting_send)
        finally:
            self.write(scope, sent["status"], sent["bytes"])

    def write(self, scope: dict, status: int, size: int) -> None:
        """Log one finished request, unless it's a quiet poll.

        Args:
            scope: The request's ASGI scope.
            status: The response status; 500 if none was sent.
            size: Response body bytes sent.
        """
        if is_quiet(scope.get("method", ""), scope.get("path", ""), status, self.quiet_paths):
            return
        request = Request(scope)
        referer = escape(request.headers.get("referer", "-")[:MAX_FIELD])
        agent = escape(request.headers.get("user-agent", "-")[:MAX_FIELD])
        when = datetime.now(timezone.utc).strftime("%d/%b/%Y:%H:%M:%S +0000")
        log.info('%s - [%s] "%s" %d %d "%s" "%s"', self.client_ip(request) or "-", when,
                 request_line(scope), status, size, referer, agent)


def configure() -> None:
    """Send `access_log` straight to stderr as bare lines, like nginx's, rather than
    through the root logger's `LEVEL:name:` prefix. Called from `main()` only, so tests'
    caplog still sees the records."""
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.propagate = False
