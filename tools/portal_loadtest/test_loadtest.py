"""Tests for the portal load test.

The helpers are tested on their own. One test runs real simulated volunteers against the real
portal app, served by uvicorn on a loopback port with MAIL_BACKEND=file, and the real mail
reader (run with this Python instead of podman exec). nginx isn't there, so the HTML pages
and per-volunteer client addresses aren't covered: the testbed run is what checks those.

Its own pytest process (run_tests.sh), since it imports the portal's modules.

    python3 -m pytest tools/portal_loadtest -v
"""
import json
import os
import random
import socket
import sys
import threading
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
PORTAL = os.path.abspath(os.path.join(HERE, "..", "..", "portal"))
sys.path.insert(0, HERE)
import loadtest  # noqa: E402

FIELDS = [
    {"key": "experience", "type": "choice", "required": True, "options": [
        {"value": "before"}, {"value": "other", "detail": {"key": "which"}},
        {"value": "first"}]},
    {"key": "flexible", "type": "check", "required": False},
    {"key": "ack", "type": "ack", "required": True},
    {"key": "tshirt", "type": "select", "required": True, "options": [{"value": "M"}]},
    {"key": "dietary", "type": "text", "required": False},
    {"key": "needed", "type": "text", "required": True},
    {"key": "positions", "type": "multi", "required": True, "ranked": True, "max": 2,
     "options": [{"value": "reg"}, {"value": "info"}, {"value": "sec"}]},
]


def _slot(key, overlaps=(), full=False, remaining=5):
    return {"key": key, "overlaps": list(overlaps), "full": full, "remaining": remaining}


# ── what a volunteer types ────────────────────────────────────────────────────

def test_letters_are_letters_and_distinct():
    names = {loadtest.letters(n) for n in range(2000)}
    assert len(names) == 2000
    assert all(n.isalpha() and n.islower() and len(n) >= 3 for n in names)


def test_identities_are_unique_and_shaped_for_the_portal():
    people = [loadtest.identity("abcd", n) for n in range(300)]
    assert len({p["email"] for p in people}) == 300
    assert len({p["last_name"] for p in people}) == 300
    assert all(p["email"].startswith(loadtest.address_prefix("abcd")) for p in people)
    assert all(p["last_name"].isalpha() for p in people)      # names can't hold digits


def test_answers_cover_what_the_questionnaire_requires():
    a = loadtest.answers_for(FIELDS, random.Random(1))
    assert a["ack"] is True
    assert a["experience"] in {"before", "first"}         # never the one with a follow-up
    assert a["tshirt"] == "M"
    assert isinstance(a["flexible"], bool)
    assert a["needed"] == "None" and "dietary" not in a


def test_a_pick_several_answer_stays_within_its_options_and_limit():
    for seed in range(50):
        picked = loadtest.answers_for(FIELDS, random.Random(seed))["positions"]
        assert 1 <= len(picked) <= 2 and len(set(picked)) == len(picked)
        assert set(picked) <= {"reg", "info", "sec"}


def test_picks_never_overlap_and_skip_full_shifts():
    slots = [_slot("sat_0800", ["sat_0900"]), _slot("sat_0900", ["sat_0800"]),
             _slot("sat_1300", full=True), _slot("sun_0800")]
    for seed in range(50):
        prefs, extras = loadtest.choose_picks(slots, random.Random(seed))
        assert len(set(prefs)) == 2
        assert "sat_1300" not in prefs
        assert set(prefs) != {"sat_0800", "sat_0900"}
        assert not set(extras) & set(prefs)


def test_no_workable_pair_is_an_error():
    with pytest.raises(loadtest.LoadTestError):
        loadtest.choose_picks([_slot("a", ["b"]), _slot("b", ["a"])], random.Random(0))


# ── the mail reader ───────────────────────────────────────────────────────────

def test_token_map_parsing():
    assert loadtest.parse_token_map('{"a@x": "T1"}\n') == {"a@x": "T1"}
    assert not loadtest.parse_token_map("")
    with pytest.raises(loadtest.LoadTestError):
        loadtest.parse_token_map("Error: no such container")
    with pytest.raises(loadtest.LoadTestError):
        loadtest.parse_token_map('{"a@x": 3}')


def test_wait_for_returns_a_token_and_times_out():
    box = loadtest.Mailbox(["true"], "p.")
    box.tokens["p.1@x"] = "T"
    assert box.wait_for("p.1@x", 1) == "T"
    with pytest.raises(loadtest.LoadTestError, match="no magic link"):
        box.wait_for("p.2@x", 0.1)


def _write_mail(directory, to, token):
    from email.message import EmailMessage
    msg = EmailMessage()
    msg["To"] = to
    msg["Subject"] = "link"
    msg.set_content(f"Your link: https://x.test/apply/verify?t={token}\n")
    with open(os.path.join(directory, f"{to}-{token}.eml"), "wb") as f:
        f.write(bytes(msg))


def test_reader_finds_the_newest_link_per_address_and_removes_them(tmp_path, monkeypatch):
    monkeypatch.setenv("MAIL_DIR", str(tmp_path))
    _write_mail(tmp_path, "loadtest.ab.1@example.org", "OLDTOKEN123")
    time.sleep(0.02)
    _write_mail(tmp_path, "loadtest.ab.1@example.org", "NEWTOKEN456")
    _write_mail(tmp_path, "someone.else@example.org", "NOTOURS789")
    box = loadtest.Mailbox([sys.executable], "loadtest.ab.")
    assert box.read_once() == {"loadtest.ab.1@example.org": "NEWTOKEN456"}
    box.remove_all()
    assert [p.name for p in tmp_path.iterdir()] == ["someone.else@example.org-NOTOURS789.eml"]


# ── results ───────────────────────────────────────────────────────────────────

def test_percentiles_are_nearest_rank():
    values = list(range(1, 101))
    assert loadtest.percentile(values, 50) == 50
    assert loadtest.percentile(values, 95) == 95
    assert loadtest.percentile([7], 95) == 7
    assert loadtest.percentile([], 50) is None


def test_the_manifest_lists_only_volunteers_that_were_created():
    stats = loadtest.Stats()
    stats.start()
    stats.done("POST x", 0.2, 200)
    results = [loadtest.Result(0, ok=True, vol_id="p-1", started=0, finished=3),
               loadtest.Result(1, error="boom", step="submit")]
    report = loadtest.summarize(stats, results, {"run_id": "ab"})
    assert report["manifest"] == {"run_id": "ab", "prefix": "loadtest.ab.", "vol_ids": ["p-1"]}
    assert report["users"] == {"total": 2, "completed": 1, "failed": 1, "full_retries": 0}
    assert report["requests"]["POST x"]["p50_ms"] == 200
    json.dumps(report)                                   # it has to be writable


def test_the_testbed_schedule_has_room_for_two_hundred():
    cfg = loadtest.schedule_config(60)
    cells = len(cfg["days"]) * len(cfg["times"])
    per_cell = sum(next(iter(c["counts"].values())) for c in cfg["categories"])
    assert cells * per_cell >= 400
    assert all(set(c["counts"]) == {f"{d['key']}|{t['key']}" for d in cfg["days"]
                                    for t in cfg["times"]} for c in cfg["categories"])


@pytest.mark.parametrize("argv", [
    ["run", "--base", "ftp://x", "--container", "c"],
    ["run", "--base", "http://x", "--container", "c", "--run-id", "Ab1"],
])
def test_bad_arguments_are_refused(argv):
    with pytest.raises(SystemExit):
        loadtest.parse_args(argv)


# ── against the real portal ───────────────────────────────────────────────────

def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def portal(tmp_path, monkeypatch, request):
    """The portal app on a loopback port, signup open, mail written to tmp_path/mail.

    Three Saturday shifts that don't overlap, each with `request.param` places (default 3).
    """
    places = getattr(request, "param", 3)
    sys.path.insert(0, PORTAL)
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    import test_portal_local as tpl
    for k, v in {"EMAIL_HMAC_KEY": tpl.HMAC_KEY, "SYNC_KEY_ID": tpl.SYNC_KEY_ID,
                 "SYNC_SECRET": tpl.SYNC_SECRET, "PORTAL_DB": str(tmp_path / "portal.db"),
                 "MAIL_BACKEND": "file", "MAIL_DIR": str(tmp_path / "mail"),
                 "PORTAL_PUBLIC_URL": "https://portal.test", "PORTAL_RESPONSE_FLOOR_MS": "0",
                 # One client address for every volunteer here: no nginx to give each its own.
                 "PORTAL_RATE_PER_MIN": "1000", "PORTAL_RATE_PER_HOUR": "10000"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("PORTAL_SKIP_CONFIG", raising=False)
    main = tpl._fresh_portal()
    import uvicorn
    from fastapi.testclient import TestClient

    pub = rsa.generate_private_key(public_exponent=65537, key_size=2048).public_key()
    pem = pub.public_bytes(serialization.Encoding.PEM,
                           serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    with TestClient(main.app, base_url="https://portal.test") as client:
        assert tpl._signed(client, "POST", "/api/sync/settings", {
            "op_id": "open", "settings": {"portal_signup_open": "1",
                                          "email_pubkey": pem}}).status_code == 200
        times = [("0800", "0800-1000"), ("1030", "1030-1230"), ("1300", "1300-1500")]
        assert tpl._signed(client, "POST", "/api/sync/schedule", {
            "op_id": "sched", "content_hash": "sched",
            "days": [{"day_key": "sat", "day_str": "Saturday", "event_date": "2027-04-24",
                      "sort_order": 0}],
            "times": [{"time_key": k, "time_str": s, "sort_order": i}
                      for i, (k, s) in enumerate(times)],
            "day_times": [{"day_key": "sat", "time_key": k, "remaining": places} for k, _ in times],
            "positions": [], "slots": []}).status_code == 200

        port = _free_port()
        server = uvicorn.Server(uvicorn.Config(main.app, host="127.0.0.1", port=port,
                                               log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        try:
            yield f"http://127.0.0.1:{port}", tmp_path
        finally:
            server.should_exit = True
            thread.join(5)


def test_volunteers_sign_up_end_to_end_against_the_portal(portal):
    base, _tmp = portal
    stats = loadtest.Stats()
    box = loadtest.Mailbox([sys.executable], loadtest.address_prefix("zz"), interval=0.2)
    assets = loadtest.preflight(loadtest.Client(base), 3, False, box)
    assert not assets                              # no nginx, no page
    plan = loadtest.Plan(base, "zz", "fast", stats, box, assets, "https://portal.test",
                         time.monotonic(), pages=False)
    loadtest.THINK["none"] = ((0, 0), (0, 0))
    plan.think = "none"
    reader = threading.Thread(target=box.run, daemon=True)
    reader.start()
    results = [loadtest.Result(n) for n in range(3)]
    threads = [threading.Thread(target=loadtest.volunteer, args=(plan, n, results[n]))
               for n in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    box.stop()

    assert [(r.ok, r.error) for r in results] == [(True, "")] * 3
    assert all(r.vol_id.startswith("p-") and r.mail_delay is not None for r in results)
    report = loadtest.summarize(stats, results, {"run_id": "zz"})
    assert len(report["manifest"]["vol_ids"]) == 3
    assert report["requests"]["POST /api/portal/signup/submit"]["status"] == {"200": 3}


@pytest.mark.parametrize("portal", [1], indirect=True)
def test_once_every_shift_is_full_the_next_volunteer_is_told_so(portal):
    # One place in each of three shifts. The first volunteer takes two, which leaves one
    # shift and no pair, so the portal reports signup as full and the next stops there.
    base, _tmp = portal
    box = loadtest.Mailbox([sys.executable], loadtest.address_prefix("yy"), interval=0.2)
    loadtest.THINK["none"] = ((0, 0), (0, 0))
    plan = loadtest.Plan(base, "yy", "none", loadtest.Stats(), box, [], None,
                         time.monotonic(), pages=False)
    reader = threading.Thread(target=box.run, daemon=True)
    reader.start()
    results = [loadtest.Result(n) for n in range(2)]
    for n in range(2):                    # one after another: the order is the point
        loadtest.volunteer(plan, n, results[n])
    box.stop()
    assert results[0].ok, results[0].error
    assert (results[1].ok, results[1].step) == (False, "signup page")
    assert "isn't open" in results[1].error
