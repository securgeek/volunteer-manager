"""The organizer-editable content: POST /api/sync/content, the landing page, the questionnaire
and the early-access invite. In-process like test_signup.py, whose helpers this reuses.

    pytest portal/test_content.py -v
"""
# The fixtures are used by name, and the helpers are the other test modules' own.
# pylint: disable=unused-import,import-private-name
import copy
import json

import pytest

import content
import signup_fields
from test_admin_mail import SITE, _invite, _mail
from test_portal_local import _conn, _signed, app_env, client, rsa_keys  # noqa: F401
from test_signup import GOOD_ANSWERS, _submit, _verified, open_signup  # noqa: F401


def _push(client, op, **parts):
    body = {"op_id": op, "content_hash": f"hash-{op}", "landing": None, "questionnaire": None,
            "invite": None, **parts}
    return _signed(client, "POST", "/api/sync/content", body)


def _stored(app_env):
    conn = _conn(app_env)
    row = conn.execute("SELECT landing, questionnaire, invite FROM portal_content").fetchone()
    conn.close()
    return tuple(row) if row else None


# ── the push ──────────────────────────────────────────────────────────────────

def test_the_heartbeat_asks_for_content_until_some_arrives(client):
    hb = _signed(client, "GET", "/api/sync/heartbeat").json()
    assert hb["content_hash"] == ""
    assert _push(client, "c1").status_code == 200
    assert _signed(client, "GET", "/api/sync/heartbeat").json()["content_hash"] == "hash-c1"


def test_a_push_must_be_signed(client):
    assert client.post("/api/sync/content", json={"op_id": "x"}).status_code == 401


@pytest.mark.parametrize("parts", [
    {"landing": dict(content.DEFAULT_LANDING, intro="{% for x in range(9) %}{% endfor %}")},
    {"landing": dict(content.DEFAULT_LANDING, main="{{ conference.__class__ }}")},
    {"landing": dict(content.DEFAULT_LANDING,
                     roles=[{"icon": "skull", "name": "X", "text": ""}])},
    {"questionnaire": [{"key": "Bad Key", "section": "shifts", "type": "text",
                        "required": False, "label": "x"}]},
    {"questionnaire": [{"key": "flexible", "section": "shifts", "type": "text",
                        "required": False, "label": "x"}]},
    {"questionnaire": [{"key": "a", "section": "shifts", "type": "ack", "required": False,
                        "label": "x"}]},
    {"invite": {"subject": "Hi", "body": "No link."}},
    {"invite": {"subject": "Line one\nline two", "body": "{{ link }}"}},
])
def test_a_push_that_fails_its_check_stores_nothing(app_env, client, parts):
    r = _push(client, "bad", **parts)
    assert r.status_code == 400, r.text
    assert _stored(app_env) is None


# ── the landing page ──────────────────────────────────────────────────────────

def test_the_landing_page_defaults_to_the_original_and_fills_in_the_branding(client):
    page = client.get("/api/portal/landing").json()
    assert [r["name"] for r in page["roles"]] == ["Room Monitors", "Registration", "Security",
                                                  "Floater"]
    # No contact set: the contact sentence is left out.
    assert "questions" not in page["sidebar"]
    _signed(client, "POST", "/api/sync/branding", {
        "op_id": "b", "content_hash": "b", "app_title": "ExampleCon",
        "contact_email": "volunteers@example.org", "code_of_conduct_url": "https://ex.org/coc"})
    page = client.get("/api/portal/landing").json()
    assert "ExampleCon is completely volunteer-run" in page["intro"]
    assert '<a href="https://ex.org/coc">Code of Conduct</a>' in page["sidebar"]
    assert '<a href="mailto:volunteers@example.org"><strong>volunteers@example.org</strong></a>' \
        in page["sidebar"]


def test_a_pushed_landing_page_is_rendered_safely(client):
    landing = dict(content.DEFAULT_LANDING,
                   intro="<script>alert(1)</script> [x](javascript:alert(1)) "
                         "![t](https://tracker.example/p.gif) [ok](https://example.org/)",
                   roles=[{"icon": "users", "name": "<b>Crew</b>", "text": "All hands"}])
    assert _push(client, "l1", landing=landing).status_code == 200
    page = client.get("/api/portal/landing").json()
    assert "<script>" not in page["intro"] and "&lt;script&gt;" in page["intro"]
    assert 'href="javascript' not in page["intro"] and "<img" not in page["intro"]
    assert '<a href="https://example.org/">ok</a>' in page["intro"]
    # Card text is data; the page escapes it.
    assert page["roles"] == [{"icon": "users", "name": "<b>Crew</b>", "text": "All hands"}]


# ── the questionnaire ─────────────────────────────────────────────────────────

def test_signup_asks_and_checks_the_pushed_questionnaire(app_env, open_signup):
    fields = [f for f in content.DEFAULT_FIELDS if f["key"] != "tshirt"] + [
        {"key": "pronouns", "section": "additional", "type": "text", "required": True,
         "editable": True, "label": "Pronouns", "max": 40}]
    assert _push(open_signup, "q1", questionnaire=fields).status_code == 200
    served = open_signup.get("/api/portal/signup/fields").json()["fields"]
    assert [f["key"] for f in served][-1] == "pronouns" and "tshirt" not in {f["key"] for f in served}
    c = _verified(open_signup, app_env)
    r = _submit(c)                                              # no pronouns yet
    assert r.status_code == 400 and "Pronouns" in r.json()["detail"]
    r = _submit(c, answers={**GOOD_ANSWERS, "pronouns": "they/them"})
    assert r.status_code == 200, r.text
    conn = _conn(app_env)
    stored = json.loads(conn.execute("SELECT answers FROM volunteers WHERE vol_id = ?",
                                     (r.json()["vol_id"],)).fetchone()[0])
    conn.close()
    # Only the questions asked: the T-shirt answer the old form would have kept is dropped.
    assert stored["pronouns"] == "they/them" and "tshirt" not in stored


def test_an_answer_to_a_removed_question_is_kept_on_edit():
    fields = [f for f in content.DEFAULT_FIELDS if f["key"] != "tshirt"]
    existing = {**GOOD_ANSWERS}
    out = signup_fields.validate_edit({"dinner": "yes"}, existing, fields)
    assert out["dinner"] == "yes" and out["tshirt"] == "L"


# ── pick several ──────────────────────────────────────────────────────────────

POSITIONS = {"key": "positions", "section": "additional", "type": "multi", "required": True,
             "editable": True, "label": "Which positions would you like?", "ranked": True,
             "max": 3,
             "options": [{"value": v, "label": v.title()}
                         for v in ("registration", "info_desk", "room_monitor", "security")]}


def test_a_pick_several_question_is_valid_with_or_without_a_limit():
    assert content.validate_fields([copy.deepcopy(POSITIONS)]) == [POSITIONS]
    loose = {k: v for k, v in POSITIONS.items() if k not in ("ranked", "max")}
    # Unranked by default; no limit means no `max` in the clean copy.
    assert content.validate_fields([loose]) == [{**loose, "ranked": False}]
    assert content.validate_fields([{**loose, "max": None}]) == [{**loose, "ranked": False}]


@pytest.mark.parametrize("change, message", [
    ({"max": 5}, "pick limit"),                                 # more than there are options
    ({"max": 0}, "pick limit"),
    ({"ranked": "yes"}, "ranked"),
    ({"options": []}, "options"),
    ({"options": [{"value": "a", "label": "A",
                   "detail": {"key": "a_more", "label": "More", "max": 9}}]}, "follow-up"),
])
def test_a_bad_pick_several_question_is_refused(change, message):
    with pytest.raises(content.ContentError, match=message):
        content.validate_fields([{**copy.deepcopy(POSITIONS), **change}])


def test_only_a_pick_several_question_is_ranked():
    choice = copy.deepcopy(content.DEFAULT_FIELDS[0])
    with pytest.raises(content.ContentError, match="only a pick-several"):
        content.validate_fields([{**choice, "ranked": True}])


@pytest.mark.parametrize("answer, problem", [
    (None, "at least one"),
    ([], "at least one"),
    ("registration", "list"),
    ([1], "list"),
    (["registration", "kitchen"], "not one of the choices"),
    (["registration", "registration"], "twice"),
    (["registration", "info_desk", "room_monitor", "security"], "at most 3"),
])
def test_a_bad_pick_several_answer_is_refused(answer, problem):
    with pytest.raises(ValueError, match=problem):
        signup_fields.validate({"positions": answer}, [POSITIONS])


def test_a_pick_several_answer_keeps_its_order_and_an_optional_one_can_be_empty():
    picked = ["security", "registration"]
    assert signup_fields.validate({"positions": picked}, [POSITIONS]) == {"positions": picked}
    optional = {**POSITIONS, "required": False}
    assert not signup_fields.validate({}, [optional])
    assert not signup_fields.validate({"positions": []}, [optional])


def test_a_ranked_answer_is_submitted_stored_and_reordered_on_edit(app_env, open_signup):
    assert _push(open_signup, "q2",
                 questionnaire=content.DEFAULT_FIELDS + [POSITIONS]).status_code == 200
    c = _verified(open_signup, app_env)
    r = _submit(c, answers={**GOOD_ANSWERS, "positions": ["security", "registration"]})
    assert r.status_code == 200, r.text
    conn = _conn(app_env)
    stored = json.loads(conn.execute("SELECT answers FROM volunteers WHERE vol_id = ?",
                                     (r.json()["vol_id"],)).fetchone()[0])
    conn.close()
    assert stored["positions"] == ["security", "registration"]
    out = signup_fields.validate_edit({"positions": ["registration", "info_desk"]}, stored,
                                      content.DEFAULT_FIELDS + [POSITIONS])
    assert out["positions"] == ["registration", "info_desk"] and out["tshirt"] == "L"


# ── extra text ────────────────────────────────────────────────────────────────

DIETARY = {"key": "dietary", "section": "additional", "type": "text", "required": False,
           "editable": False, "label": "Dietary restrictions", "max": 300}


def test_extra_text_is_kept_trimmed_with_its_line_breaks():
    help_text = "  Allergies too.\r\nWe'll tell the caterer.  "
    out = content.validate_fields([{**DIETARY, "help": help_text}])
    assert out[0]["help"] == "Allergies too.\nWe'll tell the caterer."


@pytest.mark.parametrize("blank", ["", "   \n ", None])
def test_blank_extra_text_is_the_same_as_none(blank):
    assert content.validate_fields([{**DIETARY, "help": blank}]) == [DIETARY]


@pytest.mark.parametrize("bad, message", [
    ("x" * (content.MAX_HELP + 1), "at most"),
    (["a list"], "must be text"),
])
def test_bad_extra_text_is_refused(bad, message):
    with pytest.raises(content.ContentError, match=message):
        content.validate_fields([{**DIETARY, "help": bad}])


def test_the_defaults_keep_short_titles_and_their_wording_as_extra_text():
    by_key = {f["key"]: f for f in content.DEFAULT_FIELDS}
    assert by_key["ack_arrive_early"]["label"] == "Arrive 15 minutes early"
    assert "15 minutes before" in by_key["ack_arrive_early"]["help"]
    assert all(len(f["label"]) <= 60 for f in content.DEFAULT_FIELDS)


def test_the_default_questionnaire_is_the_original():
    assert signup_fields.FIELDS == content.DEFAULT_FIELDS
    assert content.validate_fields(copy.deepcopy(content.DEFAULT_FIELDS)) == \
        content.DEFAULT_FIELDS


# ── the invite email ──────────────────────────────────────────────────────────

def test_an_invite_uses_the_pushed_template(app_env, client):
    invite = {"subject": "Come help at {{ conference|upper }}",
              "body": "Hey {{ first_name }}!\n{{ link }}\n"
                      "{% if contact_email %}Ask {{ contact_email }}.{% else %}Reply.{% endif %}"}
    assert _push(client, "i1", invite=invite).status_code == 200
    r = _invite(client, "inv1", app_title="ExampleCon")
    assert r.status_code == 200, r.text
    (msg,) = _mail(app_env)
    body = msg.get_body(preferencelist=("plain",)).get_content()
    assert msg["Subject"] == "Come help at EXAMPLECON"
    assert "Hey Early!" in body and f"{SITE}/apply/signup?invite=TOKinv1" in body
    assert "Reply." in body
