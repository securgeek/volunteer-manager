"""`access_log.AccessLog`, on a small app of its own. No database.

The module is copied into portal/ unchanged; the first test fails if the copies differ.
The portal's own wiring is tested in portal/test_access_log.py.

    cd backend && pytest test_access_log.py -v
"""
import logging
import os

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

import access_log
import audit

_HERE = os.path.dirname(os.path.abspath(__file__))
FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"


def test_the_portal_has_the_same_copy():
    with open(os.path.join(_HERE, "access_log.py"), encoding="utf-8") as f:
        ours = f.read()
    with open(os.path.join(_HERE, "..", "portal", "access_log.py"), encoding="utf-8") as f:
        theirs = f.read()
    assert ours == theirs, "backend/ and portal/ access_log.py differ: edit both"


def test_main_wires_it_with_the_audit_address():
    """main.py adds AccessLog with audit.client_ip; checked in the source, since importing
    main needs the database."""
    with open(os.path.join(_HERE, "main.py"), encoding="utf-8") as f:
        source = f.read()
    assert "app.add_middleware(access_log.AccessLog, client_ip=audit.client_ip" in source
    assert "access_log=False" in source


@pytest.fixture(name="client")
def fixture_client():
    """A small app behind the middleware, wired as main.py wires it."""
    app = FastAPI()

    @app.get("/api/thing")
    def thing():
        return {"ok": True}

    @app.get("/api/invites/check")
    def check(t: str = ""):
        return {"ok": bool(t)}

    @app.get("/api/health")
    def health(fail: int = 0):
        if fail:
            raise HTTPException(status_code=503)
        return "OK"

    @app.get("/api/events")
    def events():
        return StreamingResponse(iter([b"data: a\n\n", b"data: bb\n\n"]),
                                 media_type="text/event-stream")

    @app.get("/api/boom")
    def boom():
        raise RuntimeError("boom")

    app.add_middleware(access_log.AccessLog, client_ip=audit.client_ip,
                       quiet_paths=("/api/health",))
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture(name="lines")
def fixture_lines(caplog):
    """The access-log lines written so far, as a callable."""
    caplog.set_level(logging.INFO, logger="access_log")
    return lambda: [r.getMessage() for r in caplog.records if r.name == "access_log"]


def test_a_request_logs_the_client_and_browser(client, lines):
    client.get("/api/thing", headers={"X-Forwarded-For": "203.0.113.5", "User-Agent": FIREFOX,
                                      "Referer": "https://admin.test/admin"})
    (line,) = lines()
    assert line.startswith("203.0.113.5 - [")
    assert '"GET /api/thing HTTP/1.1" 200 11 ' in line
    assert line.endswith(f'"https://admin.test/admin" "{FIREFOX}"')


def test_the_leftmost_forwarded_entry_is_the_client(client, lines):
    """The backend's audit.client_ip; nginx sends one entry, so in practice it's the same."""
    client.get("/api/thing", headers={"X-Forwarded-For": "198.51.100.7, 10.0.0.1"})
    assert lines()[0].startswith("198.51.100.7 - ")


def test_a_missing_referer_is_a_dash(client, lines):
    client.get("/api/thing", headers={"User-Agent": "curl/8.9"})
    assert lines()[0].endswith('"-" "curl/8.9"')


def test_a_crafted_agent_cannot_end_its_field(client, lines):
    client.get("/api/thing", headers={"User-Agent": 'x" 200 "forged'})
    assert lines()[0].endswith('"x\\x22 200 \\x22forged"')


def test_escape():
    assert access_log.escape('a"b\\c\x01\xe9~') == "a\\x22b\\x5Cc\\x01\\xE9~"


def test_an_invite_token_is_masked(client, lines):
    client.get("/api/invites/check?t=abcdef0123456789")
    (line,) = lines()
    assert "abcdef0123456789" not in line
    assert '"GET /api/invites/check?t=*** HTTP/1.1"' in line


def test_only_the_t_parameter_is_masked():
    scope = {"method": "GET", "raw_path": b"/x", "query_string": b"at=1&t=s3cret&tt=2",
             "http_version": "1.1"}
    assert access_log.request_line(scope) == "GET /x?at=1&t=***&tt=2 HTTP/1.1"


def test_a_successful_healthcheck_is_quiet_and_a_failing_one_is_not(client, lines):
    client.get("/api/health")
    assert not lines()
    client.get("/api/health?fail=1")
    (line,) = lines()
    assert '"GET /api/health?fail=1 HTTP/1.1" 503 ' in line


def test_a_stream_is_logged_once_with_every_byte(client, lines):
    r = client.get("/api/events")
    (line,) = lines()
    assert f'"GET /api/events HTTP/1.1" 200 {len(r.content)} ' in line


def test_an_unhandled_error_is_a_500_line(client, lines):
    assert client.get("/api/boom").status_code == 500
    (line,) = lines()
    assert '"GET /api/boom HTTP/1.1" 500 ' in line
