"""One path for a text Cued starts on its own (outreach.py): state, the situation in full, the coach decides, and the
decision is recorded."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def path(monkeypatch):
    monkeypatch.setattr(config, "OUTREACH_PATH_ENABLED", True)
    monkeypatch.setattr(config, "QUIET_PINGS_STOP_ENABLED", True)


def _coach(monkeypatch, reply, seen=None):
    import workouts.review as review

    def fake(user_id, site, system, instruction, max_tokens=1500):
        if seen is not None:
            seen.append((site, instruction))
        return reply
    monkeypatch.setattr(review, "_call", fake)


def _decisions(db, uid):
    from models import OutreachDecision
    db.expire_all()
    return db.query(OutreachDecision).filter(OutreachDecision.user_id == uid).order_by(OutreachDecision.id).all()


def test_state_says_how_long_and_what_is_paused(db, path):
    import outreach
    from models import Message
    u = make_user(db, features_introduced={"pings_stopped": {"at": "2026-12-16T10:00:00", "names": ["water", "gym"]}})
    db.add(Message(user_id=u.id, direction="in", body="ok", created_at=_now() - timedelta(days=4)))
    for h in (30, 20, 3):
        db.add(Message(user_id=u.id, direction="out", body="hey", message_type="heartbeat", created_at=_now() - timedelta(hours=h)))
    db.commit()
    block = outreach.state_block(u, db)
    assert "They last texted 4 days ago. Since then you have sent 3 texts they have not answered." in block
    assert "repeating pings are paused (the water and gym pings)" in block


def test_a_skip_is_recorded_and_not_asked_again(db, path, monkeypatch):
    import outreach
    seen = []
    _coach(monkeypatch, "SKIP: he only wants his workouts tracked, and it's finals", seen)
    u = make_user(db)
    assert outreach.decide(u, db, "gym_quiet", "The gym is quiet.") is None
    assert outreach.decide(u, db, "gym_quiet", "The gym is quiet.") is None
    assert len(seen) == 1                                            # the coach was asked once
    rows = _decisions(db, u.id)
    assert len(rows) == 1 and rows[0].sent is False and "finals" in rows[0].reason


def test_a_decision_stands_for_the_window_then_the_coach_is_asked_again(db, path, monkeypatch):
    import outreach
    from models import OutreachDecision
    seen = []
    _coach(monkeypatch, "SKIP: not now", seen)
    u = make_user(db)
    db.add(OutreachDecision(user_id=u.id, kind="gym_quiet", sent=False, reason="earlier", created_at=_now() - timedelta(hours=4)))
    db.commit()
    assert outreach.decide(u, db, "gym_quiet", "quiet", again_after_hours=6) is None and seen == []
    assert outreach.decide(u, db, "gym_quiet", "quiet", again_after_hours=3) is None and len(seen) == 1


def test_a_text_is_returned_and_recorded_with_the_situation_and_state_in_front_of_the_coach(db, path, monkeypatch):
    import outreach
    seen = []
    _coach(monkeypatch, "Gym's quiet right now, good time for pull.", seen)
    u = make_user(db)
    out = outreach.decide(u, db, "gym_quiet", "The campus gym is quiet. Their program has pull today at 14:00.")
    assert out == "Gym's quiet right now, good time for pull."
    site, instr = seen[0]
    assert site == "outreach.gym_quiet" and "Their program has pull today" in instr and "## NOW" in instr
    assert "THEIR STATE RIGHT NOW" in instr and "You decide whether anything goes" in instr
    rows = _decisions(db, u.id)
    assert rows[0].sent is True and rows[0].body == out


def test_a_failure_sends_nothing(db, path, monkeypatch):
    import outreach
    import workouts.review as review

    def boom(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(review, "_call", boom)
    assert outreach.decide(make_user(db), db, "gym_quiet", "quiet") is None


def test_the_pause_notice_is_written_from_the_pings_in_full(db, path, monkeypatch):
    import quiet_pings
    from models import Reminder
    seen = []
    _coach(monkeypatch, "Hey Alex, I'm pausing your reminders for now: the run, the study ones and the internship check. "
                        "Nothing's deleted, and any text from you turns them back on.", seen)
    u = make_user(db, name="Alex")
    rows = [Reminder(user_id=u.id, text="go run", local_time="19:30", recur_days="tue,thu", active=True, fire_at=_now()),
            Reminder(user_id=u.id, text="hey check if u have time for internship or research applications",
                     local_time="15:00", recur_days="mon", active=True, fire_at=_now()),
            Reminder(user_id=u.id, text="hey check if u have time for internship or research applications",
                     local_time="15:00", recur_days="tue", active=True, fire_at=_now())]
    text = quiet_pings.write(u, quiet_pings.names(rows), 5, rows=rows, session=db)
    assert text.startswith("Hey Alex, I'm pausing your reminders")
    _site, instr = seen[0]
    assert '"hey check if u have time for internship or research applications" (mon at 15:00)' in instr
    assert instr.count("internship or research applications") == 1          # the same ping on ten days is listed once
    assert '"go run" (tue, thu at 19:30)' in instr


def test_switch_off_the_gym_nudge_and_the_notice_go_the_older_way(db, monkeypatch):
    import outreach
    monkeypatch.setattr(config, "OUTREACH_PATH_ENABLED", False)
    assert outreach.enabled() is False


def test_a_tool_stop_with_no_tool_asks_for_the_reply_instead_of_sending_an_empty_message(db, anthropic_stub):
    from tests._fake_anthropic import _Response, _Block
    from agent_loop import run_agent_loop
    u = make_user(db)
    calls = []

    def handler(kw):
        calls.append(kw["messages"][-1])
        if len(calls) == 1:
            r = _Response("")
            r.content = [_Block("", type="thinking")]
            r.stop_reason = "tool_use"
            return r
        return "Logged."
    anthropic_stub.reply_with(handler)
    assert run_agent_loop(u, "had an egg", "freeform").lower().startswith("logged")
    assert calls[1]["content"] and calls[1]["content"][0]["type"] == "text"
