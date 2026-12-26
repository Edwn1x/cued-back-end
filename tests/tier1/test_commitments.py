"""The commitments ledger (build plan step 2.3).

A coach who says "I'll check in Thursday on how the three sessions went" has to come back on Thursday,
and one who hears "I'll meal prep Sunday" has to know on Monday that it was said. Today neither is
written down anywhere: the promise lives in the conversation and is gone when the context rolls.

  - what THEY said they'd do, and what the COACH said it would come back to, are rows: who, what, due
  - the coach sees the open ones on every path, with ids, and closes one when it is resolved
  - when one comes due, code has the coach follow up: once, never into a live conversation, never at
    night, and all the items due together go out as one text
  - a follow-up into silence comes a day later and lighter; after the limit code sends nothing more
  - the coach's own promise stays open until the text actually reached them
Behind COMMITMENTS_ENABLED. Off: no tools, no block, no sweep.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "COMMITMENTS_ENABLED", True)


@pytest.fixture
def quiet_gate(monkeypatch):
    """Nothing else is in the way (no class, not night, no live conversation) unless a test says so."""
    import commitments
    box = {"reason": None}
    monkeypatch.setattr(commitments, "_blocked", lambda user, session, now: box["reason"])
    return box


@pytest.fixture
def writer(monkeypatch):
    """The coach's follow-up text, without a model call. Records what it was asked to write about."""
    import commitments
    calls = []

    def _write(user, items, *, light):
        calls.append({"ids": [i["id"] for i in items], "light": light, "what": [i["what"] for i in items]})
        return "How did the meal prep go?" if not light else "No rush on the meal prep, just checking it's still the plan."
    monkeypatch.setattr(commitments, "write_followup", _write)
    return calls


def _user(db, **over):
    kw = dict(onboarding_step=3, name="Riley", user_timezone="America/Los_Angeles", preferred_channel="imessage")
    kw.update(over)
    return make_user(db, **kw)


def _msg(db, user, direction, body, *, at=None, message_type="freeform"):
    from models import Message
    m = Message(user_id=user.id, direction=direction, body=body, message_type=message_type, created_at=at or _utcnow())
    db.add(m)
    db.commit()
    return m


def _rows(db, user):
    from models import Commitment
    db.expire_all()
    return db.query(Commitment).filter(Commitment.user_id == user.id).order_by(Commitment.id).all()


def _out(db, user, kind="follow_up"):
    from models import Message
    db.expire_all()
    return [m.body for m in db.query(Message).filter(Message.user_id == user.id, Message.direction == "out",
                                                     Message.message_type == kind).order_by(Message.id)]


# ── open and close ───────────────────────────────────────────────────────────

def test_open_and_close(db):
    import commitments
    u = _user(db)
    due = _utcnow() + timedelta(days=1)
    row = commitments.open_(u.id, "user", "meal prep on sunday", due_at=due)
    assert row["id"] and row["status"] == "open"
    (r,) = _rows(db, u)
    assert (r.who, r.what, r.status) == ("user", "meal prep on sunday", "open") and r.next_check_at == r.due_at
    assert commitments.close(u.id, r.id, "did it, four boxes") is True
    (r,) = _rows(db, u)
    assert r.status == "done" and r.outcome == "did it, four boxes" and r.closed_at is not None and r.next_check_at is None
    assert commitments.close(u.id, r.id, "again") is False                 # already closed
    assert commitments.close(u.id, 99999, "x") is False


def test_the_same_thing_said_twice_is_one_row_with_the_newer_time(db):
    import commitments
    u = _user(db)
    a = commitments.open_(u.id, "user", "Meal prep on Sunday", due_at=_utcnow() + timedelta(days=1))
    b = commitments.open_(u.id, "user", "meal prep on sunday.", due_at=_utcnow() + timedelta(days=2))
    assert a["id"] == b["id"] and len(_rows(db, u)) == 1
    assert _rows(db, u)[0].due_at > _utcnow() + timedelta(days=1, hours=12)


def test_there_is_a_cap_on_open_ones(db):
    import commitments
    u = _user(db)
    for i in range(commitments.OPEN_MAX):
        commitments.open_(u.id, "user", f"thing number {i} to do")
    with pytest.raises(ValueError, match="open"):
        commitments.open_(u.id, "user", "one more thing to do")


def test_the_tools_open_with_a_local_time_and_close_by_id(db):
    from agent_tools import dispatch_tool
    u = _user(db)
    out = dispatch_tool("open_commitment", {"who": "coach", "what": "check how the three sessions went", "in_minutes": 60 * 48}, u.id)
    assert out.startswith("ok") and "[c" in out
    (r,) = _rows(db, u)
    assert r.who == "coach" and abs((r.due_at - _utcnow()).total_seconds() - 48 * 3600) < 120
    assert dispatch_tool("close_commitment", {"id": f"c{r.id}", "outcome": "went 3 of 3"}, u.id).startswith("ok")
    assert _rows(db, u)[0].status == "done"
    for bad in ({"who": "nobody", "what": "check on the sessions"}, {"who": "user", "what": "x"},
                {"who": "user", "what": "go to the gym tomorrow", "due_local": "yesterday-ish"}):
        assert dispatch_tool("open_commitment", bad, u.id).startswith("error:"), bad
    assert dispatch_tool("close_commitment", {"id": "c424242", "outcome": "x"}, u.id).startswith("error:")


def test_the_coach_sees_the_open_ones_on_every_path(db):
    import agent_loop
    import commitments
    u = _user(db)
    commitments.open_(u.id, "user", "go to the gym at 7am", due_at=_utcnow() - timedelta(hours=2))
    done = commitments.open_(u.id, "coach", "check in on sleep next week", due_at=_utcnow() + timedelta(days=3))
    commitments.close(u.id, done["id"], "moot")
    from models import User
    db.expire_all()
    block = commitments.context_block(db.get(User, u.id), db)
    assert block.startswith("## OPEN COMMITMENTS") and "go to the gym at 7am" in block and "[c" in block
    assert "THEY said" in block and "was due" in block
    assert "check in on sleep" not in block                                # closed ones are gone
    assert "OPEN COMMITMENTS" in agent_loop.build_loop_context(db.get(User, u.id), db)   # reply, heartbeat and setup all build from this


# ── the follow-up when one comes due ─────────────────────────────────────────

def test_a_due_one_is_followed_up_exactly_once(db, quiet_gate, writer, sms_capture):
    import commitments
    u = _user(db)
    commitments.open_(u.id, "user", "meal prep on sunday", due_at=_utcnow() - timedelta(minutes=5))
    assert commitments.fire_due() == 1
    assert _out(db, u) == ["How did the meal prep go?"]
    assert commitments.fire_due() == 0 and commitments.fire_due() == 0
    assert len(_out(db, u)) == 1
    (r,) = _rows(db, u)
    assert r.status == "open" and r.follow_ups == 1 and r.next_check_at is None    # theirs: open until they say how it went


def test_nothing_is_sent_before_it_is_due(db, quiet_gate, writer, sms_capture):
    import commitments
    u = _user(db)
    commitments.open_(u.id, "user", "meal prep on sunday", due_at=_utcnow() + timedelta(hours=3))
    commitments.open_(u.id, "user", "something with no time on it")
    assert commitments.fire_due() == 0 and _out(db, u) == []


def test_two_due_together_go_out_as_one_text(db, quiet_gate, writer, sms_capture):
    import commitments
    u = _user(db)
    commitments.open_(u.id, "user", "meal prep on sunday", due_at=_utcnow() - timedelta(minutes=5))
    commitments.open_(u.id, "coach", "check how the long run felt", due_at=_utcnow() - timedelta(minutes=1))
    assert commitments.fire_due() == 1
    assert len(_out(db, u)) == 1 and len(writer) == 1 and len(writer[0]["ids"]) == 2


def test_not_into_a_live_conversation_or_at_night(db, quiet_gate, writer, sms_capture):
    import commitments
    u = _user(db)
    commitments.open_(u.id, "user", "meal prep on sunday", due_at=_utcnow() - timedelta(minutes=5))
    quiet_gate["reason"] = "active_conversation"
    assert commitments.fire_due() == 0 and _out(db, u) == []
    (r,) = _rows(db, u)
    assert r.status == "open" and r.next_check_at > _utcnow()              # put off, not lost
    quiet_gate["reason"] = None
    assert commitments.fire_due(_utcnow() + timedelta(hours=1)) == 1


def test_a_text_from_them_in_the_last_minutes_is_a_live_conversation(db, writer, sms_capture, monkeypatch):
    """The real gate, not the stand-in: they are texting right now, so the coach handles it in the conversation."""
    import commitments
    import heartbeat
    monkeypatch.setattr(heartbeat, "_in_standing_quiet_hours", lambda *a, **k: False)
    u = _user(db)
    commitments.open_(u.id, "user", "meal prep on sunday", due_at=_utcnow() - timedelta(minutes=5))
    _msg(db, u, "in", "ok so about today", at=_utcnow() - timedelta(minutes=2))
    assert commitments.fire_due() == 0 and _out(db, u) == []


def test_the_coachs_own_promise_closes_only_when_the_text_reached_them(db, quiet_gate, writer, monkeypatch):
    import commitments
    import sms
    u = _user(db)
    commitments.open_(u.id, "coach", "check how the long run felt", due_at=_utcnow() - timedelta(minutes=1))
    monkeypatch.setattr(sms, "send_sms", lambda *a, **k: None)             # held, failed or suppressed
    assert commitments.fire_due() == 0
    (r,) = _rows(db, u)
    assert r.status == "open" and r.next_check_at is not None and r.follow_ups == 0
    monkeypatch.setattr(sms, "send_sms", lambda *a, **k: "SM1")
    assert commitments.fire_due(_utcnow() + timedelta(hours=1)) == 1
    (r,) = _rows(db, u)
    assert r.status == "done" and "followed up" in r.outcome


def test_no_usable_text_from_the_model_is_tried_again_then_parked(db, quiet_gate, monkeypatch, sms_capture):
    import commitments
    u = _user(db)
    monkeypatch.setattr(commitments, "write_followup", lambda user, items, *, light: None)
    commitments.open_(u.id, "coach", "check how the long run felt", due_at=_utcnow() - timedelta(minutes=1))
    now = _utcnow()
    for i in range(commitments.MAX_ATTEMPTS + 2):
        assert commitments.fire_due(now + timedelta(hours=i)) == 0
    (r,) = _rows(db, u)
    assert r.status == "open" and r.next_check_at is None and _out(db, u) == []


# ── into silence ─────────────────────────────────────────────────────────────

def test_a_second_follow_up_into_silence_comes_a_day_later_and_lighter(db, quiet_gate, writer, sms_capture):
    import commitments
    u = _user(db)
    _msg(db, u, "in", "ill meal prep sunday and do legs monday", at=_utcnow() - timedelta(days=2))
    commitments.open_(u.id, "user", "meal prep on sunday", due_at=_utcnow() - timedelta(minutes=5))
    commitments.open_(u.id, "user", "legs on monday", due_at=_utcnow() + timedelta(hours=20))
    now = _utcnow()
    assert commitments.fire_due(now) == 1 and writer[-1]["light"] is False
    # the second one comes due with the first still unanswered: not now, a day later, and lighter
    t2 = now + timedelta(hours=21)
    assert commitments.fire_due(t2) == 0 and len(_out(db, u)) == 1
    legs = _rows(db, u)[1]
    assert legs.light is True and timedelta(hours=23) < legs.next_check_at - t2 <= timedelta(hours=25)
    assert commitments.fire_due(t2 + timedelta(hours=25)) == 1 and writer[-1]["light"] is True
    assert len(_out(db, u)) == 2


def test_after_the_limit_code_sends_nothing_more_until_they_text(db, quiet_gate, writer, sms_capture):
    import commitments
    u = _user(db)
    _msg(db, u, "in", "ok", at=_utcnow() - timedelta(days=5))
    now = _utcnow()
    for i in range(commitments.FOLLOW_UP_LIMIT):
        _msg(db, u, "out", "checking in", at=now - timedelta(days=2 - i), message_type="follow_up")
    commitments.open_(u.id, "user", "weigh in on friday", due_at=now - timedelta(minutes=5))
    assert commitments.fire_due(now) == 0 and commitments.fire_due(now + timedelta(days=2)) == 0
    (r,) = _rows(db, u)
    assert r.status == "open" and r.next_check_at is None                  # kept: the coach sees it when they are back
    assert len(writer) == 0
    # they text again: the count starts over
    _msg(db, u, "in", "hey sorry been busy", at=now + timedelta(days=3))
    commitments.open_(u.id, "user", "walk after dinner tonight", due_at=now + timedelta(days=3, minutes=1))
    assert commitments.fire_due(now + timedelta(days=3, hours=2)) == 1


def test_an_old_parked_one_is_dropped_so_the_list_stays_true(db, quiet_gate, writer):
    import commitments
    from models import Commitment
    u = _user(db)
    row = commitments.open_(u.id, "user", "meal prep on sunday", due_at=_utcnow() - timedelta(days=commitments.EXPIRE_DAYS + 1))
    db.query(Commitment).filter(Commitment.id == row["id"]).update({"next_check_at": None})
    db.commit()
    commitments.fire_due()
    (r,) = _rows(db, u)
    assert r.status == "dropped" and "expired" in r.outcome


# ── who it runs for ──────────────────────────────────────────────────────────

def test_someone_still_in_setup_under_the_one_loop_gets_follow_ups_too(db, quiet_gate, writer, sms_capture, monkeypatch):
    import commitments
    import intake
    u = _user(db, onboarding_step=1)
    commitments.open_(u.id, "coach", "come back tomorrow about the goal", due_at=_utcnow() - timedelta(minutes=1))
    monkeypatch.setattr(intake, "enabled_for", lambda user: False)        # the old setup agent owns every text
    assert commitments.fire_due() == 0
    monkeypatch.setattr(intake, "enabled_for", lambda user: True)
    assert commitments.fire_due(_utcnow() + timedelta(hours=7)) == 1


def test_someone_who_opted_out_gets_nothing(db, quiet_gate, writer, sms_capture):
    import commitments
    u = _user(db, opted_out=True)
    commitments.open_(u.id, "user", "meal prep on sunday", due_at=_utcnow() - timedelta(minutes=5))
    assert commitments.fire_due() == 0 and _out(db, u) == []


def test_the_follow_up_is_one_or_two_bubbles_with_at_most_one_question():
    import commitments
    out = commitments.shape("Sunday was the meal prep. --- How did it go? And the run? --- Also, did you sleep? --- One more thing.")
    assert out == "Sunday was the meal prep. --- How did it go?"
    assert commitments.shape("How did the meal prep go?") == "How did the meal prep go?"
    assert commitments.shape("") is None and commitments.shape("[silent]") is None


def test_switched_off_there_is_nothing(db, monkeypatch, sms_capture):
    import commitments
    from agent_tools import dispatch_tool
    u = _user(db)
    commitments.open_(u.id, "user", "meal prep on sunday", due_at=_utcnow() - timedelta(minutes=5))
    monkeypatch.setattr(config, "COMMITMENTS_ENABLED", False)
    from models import User
    assert commitments.tools() == [] and commitments.context_block(db.get(User, u.id), db) is None
    assert commitments.fire_due() == 0
    assert dispatch_tool("open_commitment", {"who": "user", "what": "go to the gym tomorrow"}, u.id).startswith("error:")


# ── simulated 2026-12-05: "u were supposed to check in at 9 about food" ───────

def test_the_coachs_own_promise_is_not_put_off_because_an_earlier_follow_up_went_unanswered(db, quiet_gate, writer, sms_capture):
    """They asked for a check-in at 9. An unanswered 5 pm "how was the walk" is no reason to skip it."""
    import commitments
    u = _user(db)
    now = _utcnow()
    _msg(db, u, "in", "can u check in w me tomorrow night", at=now - timedelta(days=1))
    _msg(db, u, "out", "How was the walk?", at=now - timedelta(hours=4), message_type="follow_up")
    commitments.open_(u.id, "coach", "check in on how the day went food wise", due_at=now - timedelta(minutes=1))
    commitments.open_(u.id, "user", "stretch before bed tonight", due_at=now - timedelta(minutes=1))
    assert commitments.fire_due(now) == 1
    assert writer[-1]["what"] == ["check in on how the day went food wise"] and writer[-1]["light"] is False
    rows = _rows(db, u)
    assert rows[0].status == "done" and rows[1].status == "open" and rows[1].light is True    # theirs still backs off


def test_when_the_coach_finds_it_already_covered_its_promise_is_closed_not_retried(db, quiet_gate, monkeypatch, sms_capture):
    import commitments
    u = _user(db)
    monkeypatch.setattr(commitments, "write_followup", lambda user, items, *, light: "[silent]")
    commitments.open_(u.id, "coach", "check how the long run felt", due_at=_utcnow() - timedelta(minutes=1))
    commitments.open_(u.id, "user", "long run on saturday morning", due_at=_utcnow() - timedelta(minutes=1))
    assert commitments.fire_due() == 0 and _out(db, u) == []
    mine, theirs = _rows(db, u)
    assert mine.status == "dropped" and "already covered" in mine.outcome
    assert theirs.status == "open" and theirs.next_check_at is None
    assert commitments.fire_due(_utcnow() + timedelta(hours=2)) == 0


def test_the_same_thing_with_a_few_more_words_is_still_one_row(db):
    import commitments
    u = _user(db)
    a = commitments.open_(u.id, "user", "20 min walk after last class", due_at=_utcnow() + timedelta(hours=20))
    b = commitments.open_(u.id, "user", "20 min walk after last class at 4pm", due_at=_utcnow() + timedelta(hours=19))
    c = commitments.open_(u.id, "user", "call student health about the x-ray", due_at=_utcnow() + timedelta(hours=19))
    assert a["id"] == b["id"] != c["id"] and len(_rows(db, u)) == 2
    assert commitments.open_(u.id, "coach", "20 min walk after last class")["id"] not in (a["id"], c["id"])   # a different speaker is a different row


def test_a_promise_of_the_coachs_that_is_past_due_is_called_out_in_its_context(db):
    import commitments
    from models import User
    u = _user(db)
    commitments.open_(u.id, "coach", "check in on how the day went food wise", due_at=_utcnow() - timedelta(minutes=40))
    commitments.open_(u.id, "user", "walk after class", due_at=_utcnow() - timedelta(minutes=40))
    db.expire_all()
    block = commitments.context_block(db.get(User, u.id), db)
    mine = next(l for l in block.split("\n") if "check in on how the day went" in l)
    theirs = next(l for l in block.split("\n") if "walk after class" in l)
    assert "YOU OWE THIS" in mine and "this reply" in mine and "YOU OWE THIS" not in theirs


# ── production, 2026-12-05: someone who asked for fewer texts ────────────────

def test_someone_who_asked_for_fewer_texts_only_gets_a_check_in_the_coach_promised(db, quiet_gate, writer, sms_capture):
    import commitments
    u = _user(db, checkin_level="less")
    now = _utcnow()
    commitments.open_(u.id, "coach", "follow up on how the alumni house thing went", due_at=now - timedelta(minutes=1), source="lookback")
    commitments.open_(u.id, "user", "meal prep on sunday", due_at=now - timedelta(minutes=1))
    assert commitments.fire_due(now) == 0 and _out(db, u) == [] and writer == []
    from_lookback, theirs = _rows(db, u)
    assert from_lookback.status == "dropped" and "fewer texts" in from_lookback.outcome
    assert theirs.status == "open" and theirs.next_check_at is None           # kept for when they text; no "how did it go"
    commitments.open_(u.id, "coach", "check in tonight like they asked", due_at=now + timedelta(minutes=1))
    assert commitments.fire_due(now + timedelta(minutes=2)) == 1               # the one they asked for still comes


def test_the_follow_up_writer_is_told_to_stay_quiet_when_they_want_space():
    import inspect
    import commitments
    src = inspect.getsource(commitments.write_followup)
    assert "want space" in src and "[silent]" in src


# ── simulated 2026-12-05: three "how did it go" texts in twenty hours, two about single meals ────────

@pytest.fixture
def varied(monkeypatch):
    """Each follow-up reads differently (the send layer drops an identical text sent twice in a row)."""
    import commitments
    n = []
    lines = ["How did the lift go?", "Did the meal prep get done last night?", "Checking in like you asked: what was dinner?",
             "Weigh-in this morning?"]
    monkeypatch.setattr(commitments, "write_followup", lambda user, items, *, light: (n.append(1) or lines[(len(n) - 1) % len(lines)]))
    return n


def test_at_most_one_how_did_it_go_a_day(db, quiet_gate, varied, sms_capture):
    """"How'd the full body go?" at 4:10 pm, "Did the carne asada happen?" at 6:25 pm, "Did you end up getting
    In-N-Out last night?" the next noon. Each was answered, so the back-off never applied. One a day is the cap."""
    import commitments
    u = _user(db)
    now = _utcnow()
    _msg(db, u, "in", "ill lift at 2 and meal prep tonight", at=now - timedelta(hours=8))
    commitments.open_(u.id, "user", "full body lift at 2pm", due_at=now - timedelta(minutes=5))
    commitments.open_(u.id, "user", "meal prep for the week tonight", due_at=now + timedelta(hours=2))
    assert commitments.fire_due(now) == 1
    _msg(db, u, "in", "went, squat felt good", at=now + timedelta(minutes=10))          # they answered: no silence
    later = now + timedelta(hours=2, minutes=30)
    assert commitments.fire_due(later) == 0 and len(_out(db, u)) == 1
    prep = _rows(db, u)[1]
    assert prep.status == "open" and prep.next_check_at >= now + timedelta(hours=commitments.USER_FOLLOW_UP_GAP_H - 1)
    assert commitments.fire_due(now + timedelta(hours=commitments.USER_FOLLOW_UP_GAP_H + 1)) == 1


def test_the_daily_cap_does_not_hold_the_coachs_own_promise(db, quiet_gate, varied, sms_capture):
    import commitments
    u = _user(db)
    now = _utcnow()
    _msg(db, u, "in", "can u check in tonight", at=now - timedelta(hours=8))
    commitments.open_(u.id, "user", "full body lift at 2pm", due_at=now - timedelta(minutes=5))
    assert commitments.fire_due(now) == 1
    _msg(db, u, "in", "went", at=now + timedelta(minutes=10))
    commitments.open_(u.id, "coach", "check in tonight about dinner", due_at=now + timedelta(hours=3))
    assert commitments.fire_due(now + timedelta(hours=3, minutes=5)) == 1


def test_a_single_meal_is_not_a_commitment_and_the_tools_say_so():
    import commitments
    import lookback
    for text in (commitments.OPEN_COMMITMENT_TOOL["description"], lookback.SYSTEM):
        assert "single meal" in text and "logging" in text


# ── production 2026-12-26: a check promised for 2:00 pm waited behind a 1:21 pm check-in nobody had answered ──

@pytest.fixture
def daytime(monkeypatch):
    """The real gate (heartbeat.guardrail_reason), with the night pinned off so the test reads the same at any hour."""
    import heartbeat
    box = {"night": False}
    monkeypatch.setattr(heartbeat, "_in_standing_quiet_hours", lambda *a, **k: box["night"])
    return box


def _unanswered_check_in(db, u, now, *, minutes_ago=39):
    _msg(db, u, "in", "Maybe Saturday", at=now - timedelta(days=2))
    _msg(db, u, "out", "50 and rainy out there. You got in a mile last night.", at=now - timedelta(minutes=minutes_ago),
         message_type="heartbeat")


def test_a_check_the_coach_promised_for_a_set_time_is_not_held_by_an_earlier_unanswered_check_in(db, daytime, writer, sms_capture):
    """"I'll check how your legs feel that day before we decide", due 2:00 pm. A check-in went at 1:21 pm and was
    not answered; the rule against a second unprompted text held the promise for three hours."""
    import commitments
    u = _user(db)
    now = _utcnow()
    _unanswered_check_in(db, u, now)
    commitments.open_(u.id, "coach", "check if the mile test is on today and how his legs feel", due_at=now - timedelta(seconds=30))
    assert commitments._blocked(u, db, now) == "proactive_stack"           # the rule is in force, and
    assert commitments.fire_due(now) == 1                                  # the promised check goes anyway
    assert len(_out(db, u)) == 1
    (r,) = _rows(db, u)
    assert r.status == "done"


def test_how_did_it_go_about_their_own_plan_still_waits_behind_an_unanswered_check_in(db, daytime, writer, sms_capture):
    import commitments
    u = _user(db)
    now = _utcnow()
    _unanswered_check_in(db, u, now)
    commitments.open_(u.id, "user", "meal prep on sunday", due_at=now - timedelta(minutes=5))
    assert commitments.fire_due(now) == 0 and _out(db, u) == []
    (r,) = _rows(db, u)
    assert r.status == "open" and r.next_check_at >= now + commitments.DEFER - timedelta(seconds=5)


def test_with_both_due_only_the_promised_check_goes_past_the_unanswered_check_in(db, daytime, writer, sms_capture):
    import commitments
    u = _user(db)
    now = _utcnow()
    _unanswered_check_in(db, u, now)
    commitments.open_(u.id, "user", "meal prep on sunday", due_at=now - timedelta(minutes=5))
    commitments.open_(u.id, "coach", "check how the legs feel before the mile", due_at=now - timedelta(minutes=1))
    assert commitments.fire_due(now) == 1
    assert writer[-1]["what"] == ["check how the legs feel before the mile"]
    theirs, promised = _rows(db, u)
    assert promised.status == "done"
    assert theirs.status == "open" and theirs.follow_ups == 0 and theirs.next_check_at >= now + commitments.DEFER - timedelta(seconds=5)


def test_a_promised_check_is_still_held_at_night_and_in_a_live_conversation(db, daytime, writer, sms_capture):
    """Only the two rules that ration unprompted texts step aside. The ones that protect the person do not."""
    import commitments
    u = _user(db)
    now = _utcnow()
    _unanswered_check_in(db, u, now)
    commitments.open_(u.id, "coach", "check how the legs feel before the mile", due_at=now - timedelta(minutes=1))
    daytime["night"] = True
    assert commitments.fire_due(now) == 0 and _out(db, u) == []
    daytime["night"] = False
    _msg(db, u, "in", "yo", at=now - timedelta(minutes=2))                 # they are here: the coach does it in the reply
    assert commitments._blocked(u, db, now, promised=True) == "active_conversation"
    (r,) = _rows(db, u)
    assert r.status == "open" and r.next_check_at is not None


def test_the_cap_on_check_ins_a_day_does_not_hold_a_promised_check(db, daytime, writer, sms_capture, monkeypatch):
    """With the day's check-ins used up, a check promised for 6 pm was put off every half hour until tomorrow."""
    import commitments
    import heartbeat
    from models import HeartbeatTick
    u = _user(db)
    now = _utcnow()
    _msg(db, u, "in", "can u check in tonight", at=now - timedelta(hours=6))
    monkeypatch.setattr(heartbeat, "_max_per_day", lambda user: 1)
    db.add(HeartbeatTick(user_id=u.id, decided_at=now, spoke=True, reason="spoke"))
    db.commit()
    commitments.open_(u.id, "coach", "check in tonight about dinner", due_at=now - timedelta(seconds=30))
    assert commitments._blocked(u, db, now) == "daily_budget"
    assert commitments.fire_due(now) == 1 and len(_out(db, u)) == 1
