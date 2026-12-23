"""The check-in decision reads who it is texting (checkin_person.py): the person-first paragraph in place of "don't
ration yourself", their silence counted, and one text at most in a stretch of silence."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

NOW = datetime(2026, 12, 17, 20, 0)          # noon Pacific, a fixed day


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(config, "CHECKIN_READS_PERSON_ENABLED", True)


def _msg(db, u, direction, body, when, kind="freeform"):
    from models import Message
    db.add(Message(user_id=u.id, direction=direction, body=body, message_type=kind, created_at=when))
    db.commit()


# ── the instructions ─────────────────────────────────────────────────────────────────────────────────────────────

def test_the_paragraph_it_replaces_is_still_in_the_instructions():
    import checkin_person
    import heartbeat
    assert checkin_person.RATION in heartbeat.HEARTBEAT_PROMPT
    assert checkin_person.UNWELCOME in heartbeat.HEARTBEAT_PROMPT


def test_person_first_replaces_dont_ration():
    import checkin_person
    import heartbeat
    out = checkin_person.prompt(heartbeat.HEARTBEAT_PROMPT)
    assert "DON'T RATION YOURSELF" not in out and "almost never unwelcome" not in out
    assert "WHO YOU ARE TEXTING COMES FIRST" in out
    assert "They answer this kind of text from you: everything above stands as written." in out
    assert "You have no history with them yet: everything above stands as written." in out
    assert "leave this kind unanswered" in out and "TEXTS YOU STARTED shows" in out
    assert "is not an open thread to nudge" in out and "a friend stops and lets them come back" in out
    assert out.count("Call EXACTLY ONE tool") == 1, "the rest of the instructions is untouched"


def test_off_leaves_the_decision_as_it_was(db, monkeypatch):
    import checkin_person
    monkeypatch.setattr(config, "CHECKIN_READS_PERSON_ENABLED", False)
    u = make_user(db)
    _msg(db, u, "in", "hi", NOW - timedelta(days=5))
    _msg(db, u, "out", "checking in", NOW - timedelta(days=1), kind="heartbeat")
    assert checkin_person.held(db, u, NOW) is None


# ── their silence, counted ───────────────────────────────────────────────────────────────────────────────────────

def test_silence_counts_what_the_coach_started_and_not_what_they_set_up(db, on):
    import checkin_person
    u = make_user(db)
    _msg(db, u, "in", "ok", NOW - timedelta(days=5))
    _msg(db, u, "out", "sounds good", NOW - timedelta(days=5) + timedelta(minutes=1))                # a reply
    _msg(db, u, "out", "how's the day?", NOW - timedelta(days=4), kind="heartbeat")
    _msg(db, u, "out", "how's the day?", NOW - timedelta(days=2), kind="heartbeat")
    _msg(db, u, "out", "today: 1,900 cal", NOW - timedelta(days=4), kind="nightly_recap")
    _msg(db, u, "out", "water", NOW - timedelta(days=1), kind="water_reminder")                      # theirs
    _msg(db, u, "out", "take creatine", NOW - timedelta(days=1), kind="reminder")                    # theirs
    s = checkin_person.silence(db, u, NOW)
    assert s["started"] == 3 and s["kinds"] == {"check-in": 2, "nightly recap": 1}
    assert s["stretch"] == (3, 7) and s["in_stretch"] == 1
    block = checkin_person.silence_block(db, u, NOW)
    assert "- They last texted 5 days ago." in block
    assert "- Since then you have started 3 texts (" in block and "2 check-ins" in block and "1 nightly recap" in block
    assert "None has been answered." in block
    assert "- This is days 3 to 7 of their silence. At most one text of yours goes in this stretch, and none is owed." in block


def test_someone_answering_has_no_stretch(db, on):
    import checkin_person
    u = make_user(db)
    _msg(db, u, "in", "ok", NOW - timedelta(hours=20))
    block = checkin_person.silence_block(db, u, NOW)
    assert "- They last texted 20 hours ago." in block and "- You have started no text since then." in block
    assert "stretch" not in block


def test_never_texted(db, on):
    import checkin_person
    u = make_user(db)
    assert checkin_person.silence(db, u, NOW) is None
    assert checkin_person.silence_block(db, u, NOW) == "", "no history: nothing to count, nothing to read into it"


# ── the fallback ceiling ─────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("quiet_days, sent_days_ago, held", [
    (2, [1], False),            # under three days: not a stretch yet
    (5, [4.5], False),          # the only text went before day 3: the stretch still has its one
    (5, [1], True),             # day 3 to 7 has had its text
    (9, [4], False),            # that was the last stretch; day 7 to 14 has none yet
    (9, [4, 1], True),          # day 7 to 14 has had its text
    (16, [10], False),          # day 14 to 21 has none yet
    (16, [1], True),
    (25, [22], False),          # from day 21 there is one text left, and it has not gone
    (25, [1], True),            # it has
])
def test_one_text_at_most_in_a_stretch_of_silence(db, on, quiet_days, sent_days_ago, held):
    import checkin_person
    u = make_user(db)
    _msg(db, u, "in", "ok", NOW - timedelta(days=quiet_days))
    for d in sent_days_ago:
        _msg(db, u, "out", "thinking of you", NOW - timedelta(days=d), kind="heartbeat")
    assert (checkin_person.held(db, u, NOW) == checkin_person.HELD_REASON) is held


def test_from_day_21_the_last_message_no_longer_waits_for_six(db, on, monkeypatch):
    import gone_quiet
    monkeypatch.setattr(config, "LAST_MESSAGE_THEN_SILENCE_ENABLED", True)
    monkeypatch.setattr(config, "GONE_QUIET_AFTER_DAYS", 21)
    monkeypatch.setattr(config, "GONE_QUIET_MIN_UNANSWERED", 6)
    u = make_user(db)
    _msg(db, u, "in", "ok", NOW - timedelta(days=22))
    _msg(db, u, "out", "thinking of you", NOW - timedelta(days=17), kind="heartbeat")
    assert gone_quiet.due(db, u, NOW) is not None, "one unanswered text is enough once the ceiling is on"
    monkeypatch.setattr(config, "CHECKIN_READS_PERSON_ENABLED", False)
    assert gone_quiet.due(db, u, NOW) is None, "without the switch it still waits for six"


def test_the_ceiling_never_blocks_a_last_message_that_is_owed(db, on, monkeypatch):
    import checkin_person
    monkeypatch.setattr(config, "LAST_MESSAGE_THEN_SILENCE_ENABLED", True)
    monkeypatch.setattr(config, "GONE_QUIET_AFTER_DAYS", 21)
    u = make_user(db)
    _msg(db, u, "in", "ok", NOW - timedelta(days=25))
    _msg(db, u, "out", "thinking of you", NOW - timedelta(days=2), kind="heartbeat")      # went after day 21
    assert checkin_person.held(db, u, NOW) is None, "the tick must reach the last message"
    monkeypatch.setattr(config, "LAST_MESSAGE_THEN_SILENCE_ENABLED", False)
    assert checkin_person.held(db, u, NOW) == checkin_person.HELD_REASON


def test_past_day_21_the_decision_is_told_the_last_message_is_not_its_to_send(db, on):
    import checkin_person
    u = make_user(db)
    _msg(db, u, "in", "ok", NOW - timedelta(days=30))
    block = checkin_person.silence_block(db, u, NOW)
    assert "They have been silent 21 days or more. The one text left is your last message" in block


def test_what_they_set_up_does_not_use_the_stretch(db, on):
    import checkin_person
    u = make_user(db)
    _msg(db, u, "in", "ok", NOW - timedelta(days=5))
    _msg(db, u, "out", "water", NOW - timedelta(days=1), kind="water_reminder")
    assert checkin_person.held(db, u, NOW) is None


def test_a_text_from_them_ends_the_stretch(db, on):
    import checkin_person
    u = make_user(db)
    _msg(db, u, "in", "ok", NOW - timedelta(days=5))
    _msg(db, u, "out", "thinking of you", NOW - timedelta(days=1), kind="heartbeat")
    assert checkin_person.held(db, u, NOW) == checkin_person.HELD_REASON
    _msg(db, u, "in", "back!", NOW - timedelta(hours=1))
    assert checkin_person.held(db, u, NOW) is None


def test_the_guardrail_holds_the_tick(db, on, monkeypatch):
    import heartbeat
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    u = make_user(db)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    _msg(db, u, "in", "ok", now - timedelta(days=5))
    _msg(db, u, "out", "thinking of you", now - timedelta(days=1), kind="heartbeat")
    assert heartbeat.guardrail_reason(u, db) == "silence_stretch_text_sent"


# ── what the decision is handed ──────────────────────────────────────────────────────────────────────────────────

def test_context_is_the_counted_facts_and_never_the_page(db, on):
    import checkin_person
    from models import PersonPage
    u = make_user(db)
    _msg(db, u, "in", "ok", NOW - timedelta(days=5))
    _msg(db, u, "out", "how's the day?", NOW - timedelta(days=4), kind="heartbeat")
    db.add(PersonPage(user_id=u.id, body="HOW TO COACH THEM\nShort texts.", words=5, last_message_id=1))
    db.commit()
    out = checkin_person.context(u, db, NOW)
    assert "YOUR PAGE ON THEM" not in out, "the page reaches the check-in only through the reply context, where it is shown"
    assert out.startswith("## THEIR SILENCE (counted by code)")
    assert "## TEXTS YOU STARTED, LAST 14 DAYS" in out and "- check-in: 1 sent; they texted within 6 hours after 0" in out


def test_context_without_a_page_still_has_the_facts(db, on):
    import checkin_person
    u = make_user(db)
    _msg(db, u, "in", "ok", NOW - timedelta(hours=5))
    out = checkin_person.context(u, db, NOW)
    assert "YOUR PAGE ON THEM" not in out and "## THEIR SILENCE (counted by code)" in out
