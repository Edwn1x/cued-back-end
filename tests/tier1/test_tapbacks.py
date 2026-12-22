"""Their tapbacks reach the coach (tapbacks.py). Until 2026-12-21 a 👍 on "want me to move it?" was logged and dropped."""

import json
from datetime import datetime, timedelta, timezone

import pytest

import config
import tapbacks
from models import Message
from tests.factories import make_user

SECRET = "s3cret"


@pytest.fixture
def person(db, monkeypatch):
    monkeypatch.setattr(config, "INTERNAL_SHARED_SECRET", SECRET)
    return make_user(db, preferred_channel="imessage", onboarding_step=3)


@pytest.fixture
def turns(monkeypatch):
    """What reaches the pipeline as a text of theirs."""
    import app
    got = []
    monkeypatch.setattr(app, "_process_inbound", lambda session, user, handle, body, *a, **k: got.append(body))
    return got


def _say(db, user, body, sid=None, direction="out", ago=5, kind="freeform"):
    m = Message(user_id=user.id, direction=direction, body=body, message_type=kind, channel="imessage", provider_sid=sid,
                created_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=ago))
    db.add(m)
    db.commit()
    return m


def _tap(client, user, target, emoji="👍", n=1):
    r = client.post("/internal/inbound", headers={"X-Internal-Secret": SECRET}, content_type="application/json", data=json.dumps({
        "phone": user.phone, "text": "", "provider_message_id": f"{target}:reaction:{n}", "chat_guid": f"any;-;{user.phone}",
        "service": "iMessage", "attachments": [], "reaction": {"emoji": emoji, "target_id": target}}))
    assert r.status_code == 200
    return r


def test_a_tap_on_the_standing_question_is_an_answer(db, client, person, turns):
    m = _say(db, person, "It's still under Wednesday. Want me to move it?", "spc-1")
    _say(db, person, "Tuesday comes to 650 then.", "spc-2")                          # a trailing line of ours changes nothing
    _tap(client, person, "spc-1")
    assert turns == ['[reacted 👍 to your text "It\'s still under Wednesday. Want me to move it?"]']
    db.expire_all()
    assert db.get(Message, m.id).tapback == "👍"


def test_a_tap_that_needs_no_answer_is_kept_and_wakes_nobody(db, client, person, turns):
    m = _say(db, person, "The party is at 1pm today. https://x.test/e?id=1", "spc-1")
    _tap(client, person, "spc-1", "❤️")
    assert turns == []
    db.expire_all()
    assert db.get(Message, m.id).tapback == "❤️"
    assert db.query(Message).filter(Message.user_id == person.id, Message.direction == "in").count() == 0, "never a text of theirs"


@pytest.mark.parametrize("emoji, wakes", [("❓", True), ("👎", True), ("😂", False), ("‼️", False)])
def test_not_following_or_disagreeing_reaches_the_coach_on_any_text(db, client, person, turns, emoji, wakes):
    _say(db, person, "Protein's at 63g.", "spc-1")
    _tap(client, person, "spc-1", emoji)
    assert bool(turns) is wakes


def test_an_old_question_is_not_a_yes_to_a_newer_one(db, client, person, turns):
    _say(db, person, "Want a reminder at 8?", "spc-1", ago=60)
    _say(db, person, "Should I delete the 3pm meeting?", "spc-2", ago=5)
    _tap(client, person, "spc-1")
    assert turns == []
    _say(db, person, "nah leave it", direction="in", ago=1)
    _tap(client, person, "spc-2", n=2)
    assert turns == [], "they answered in words already"


def test_a_text_we_do_not_have_and_the_switch(db, client, person, turns, monkeypatch):
    _tap(client, person, "spc-unknown")
    monkeypatch.setattr(config, "TAPBACKS_ENABLED", False)
    _say(db, person, "Want me to?", "spc-1")
    _tap(client, person, "spc-1", n=2)
    assert turns == []


def test_a_tap_that_moved_the_setup_along_is_not_answered_twice(db, client, person, turns, monkeypatch):
    import setup_sequence
    monkeypatch.setattr(setup_sequence, "on_reaction", lambda uid: "card")
    _say(db, person, "Connected. Ready for the next bit?", "spc-1")
    _tap(client, person, "spc-1")
    assert turns == []


def test_the_coach_sees_the_tap_on_its_text(db, person):
    from agent_loop import build_loop_context
    m = _say(db, person, "The party is at 1pm today.", "spc-1")
    m.tapback = "❤️"
    db.commit()
    _say(db, person, '[reacted 👍 to your text "x?"]', "spc-1:reaction:4", direction="in")
    ctx = build_loop_context(person, db)
    assert "Coach [they reacted ❤️]: The party is at 1pm today." in ctx
    assert f"{person.name}: [reacted 👍" in ctx, "a tap has no ref: nothing can be put on it"


def test_a_tap_counts_as_the_yes_or_no_an_action_waits_for():
    from agent_tools import reads_as
    say = lambda e: reads_as(f'[reacted {e} to your text "Delete it, or no? Don\'t want to guess"]')     # noqa: E731
    assert [say(e) for e in ("👍", "❤️", "👎", "❓", "😂")] == ["yes", "yes", "no", "other", "other"]


def test_the_turn_is_told_what_a_tap_is_and_waits_for_nothing_more():
    from inbound_band import act_floor
    body = '[reacted 👍 to your text "Want me to?"]'
    assert act_floor(body) == 0.0
    assert "whole reply" in tapbacks.note(body) and tapbacks.note("sounds good 👍") is None
    assert len(tapbacks.BODY_RE.match(body).group("emoji")) == 1


def test_a_long_text_is_quoted_from_its_end(db, person):
    _say(db, person, "word " * 80 + "So, want me to move it?", "spc-1")
    assert tapbacks.record(db, person.id, "spc-1", "👍").endswith('So, want me to move it?"]')


def test_a_full_turn_can_end_in_silence(db, client, person, anthropic_stub, monkeypatch, driver, sms_capture):
    """The real pipeline: the tap is stored as their text, the model reads the note, and [silent] sends nothing."""
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    seen = []

    def handler(kw):
        seen.append(str(kw.get("messages")))
        return "[silent]"
    anthropic_stub.reply_with(handler)
    _say(db, person, "All good?", "spc-1")
    _tap(client, person, "spc-1")
    driver.flush(person.phone)
    db.expire_all()
    row = db.query(Message).filter(Message.user_id == person.id, Message.direction == "in").one()
    assert row.body.startswith("[reacted 👍")
    assert any("whole reply" in m for m in seen) and not sms_capture
