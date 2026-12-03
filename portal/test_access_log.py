"""The portal's access log (access_log.py): nginx's layout, the real client, the browser.

    pytest portal/test_access_log.py -v
"""
import logging

import pytest

import access_log
from test_portal_local import _signed, app_env, client  # noqa: F401  (fixtures)

FIREFOX = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"


@pytest.fixture(name="lines")
def fixture_lines(caplog):
    """The access-log lines written so far, as a callable."""
    caplog.set_level(logging.INFO, logger="access_log")
    return lambda: [r.getMessage() for r in caplog.records if r.name == "access_log"]


def test_a_request_logs_the_client_and_browser(client, lines):
    client.get("/api/portal/branding", headers={
        "X-Forwarded-For": "203.0.113.5", "User-Agent": FIREFOX,
        "Referer": "https://portal.test/apply/"})
    (line,) = lines()
    assert line.startswith("203.0.113.5 - [")
    assert '"GET /api/portal/branding HTTP/1.1" 200 ' in line
    assert line.endswith(f'"https://portal.test/apply/" "{FIREFOX}"')


def test_the_rightmost_forwarded_entry_is_the_client(client, lines):
    client.get("/api/portal/branding", headers={"X-Forwarded-For": "6.6.6.6, 198.51.100.7"})
    assert lines()[0].startswith("198.51.100.7 - ")


def test_a_missing_referer_is_a_dash(client, lines):
    client.get("/api/portal/branding", headers={"User-Agent": "curl/8.9"})
    assert lines()[0].endswith('"-" "curl/8.9"')


def test_the_size_is_the_body_sent(client, lines):
    r = client.get("/api/portal/branding")
    assert f" 200 {len(r.content)} " in lines()[0]


def test_quotes_and_control_characters_are_escaped():
    assert access_log.escape('a"b\\c\x01\xe9') == "a\\x22b\\x5Cc\\x01\\xE9"


def test_a_crafted_agent_cannot_end_its_field(client, lines):
    client.get("/api/portal/branding", headers={"User-Agent": 'x" 200 "forged'})
    assert lines()[0].endswith('"x\\x22 200 \\x22forged"')


def test_the_sign_in_token_is_masked(client, lines):
    client.get("/api/portal/verify?t=abcdef0123456789&x=1")
    (line,) = lines()
    assert "abcdef0123456789" not in line
    assert '"GET /api/portal/verify?t=***&x=1 HTTP/1.1"' in line


def test_successful_polls_are_quiet_and_failing_ones_are_not(client, lines):
    client.get("/api/health")
    _signed(client, "GET", "/api/sync/heartbeat")
    assert not lines()
    client.get("/api/sync/heartbeat", headers={"x-sync-key-id": "nope"})
    (line,) = lines()
    assert '"GET /api/sync/heartbeat HTTP/1.1" 401 ' in line


def test_a_refusal_by_security_signals_is_logged(client, lines):
    r = client.post("/api/portal/request_link", data={"email": "a@b.c\x00"})
    assert r.status_code == 400
    (line,) = lines()
    assert '"POST /api/portal/request_link HTTP/1.1" 400 ' in line


def test_each_request_is_logged_once(client, lines, caplog):
    caplog.set_level(logging.INFO, logger="uvicorn.access")
    client.get("/api/portal/branding")
    client.get("/api/portal/me")
    assert len(lines()) == 2
    assert not [r for r in caplog.records if r.name == "uvicorn.access"]
