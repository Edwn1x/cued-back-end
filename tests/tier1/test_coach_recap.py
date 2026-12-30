"""The nightly recap, written by the coach (coach_recap.py; RECAP_FROM_COACH_ENABLED, off for everyone, on for the list).

Two production misses (a made-up person stands in for each here):
  - the coach told someone their recaps would show carbs and fat; the recap's own writer never saw that ask, and its
    facts had calories and protein only.
  - the recap wished "a good leg session tonight" at 9:06pm, and at 9:15pm a follow-up asked "how did legs go?": the
    writer read the commitment's follow-up time as the time of the session, and two writers sent two texts.

With it on, the recap job hands the coach the evening as an event with its whole context, and the coach writes the
recap (or none). A follow-up due within the hour rides in it.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import config
from tests._fake_anthropic import ToolUse, Truncated
from tests.factories import make_user

TZ = ZoneInfo("America/Los_Angeles")
DAY = date(2026, 12, 9)


def _at(day: date, hour, minute=0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ).astimezone(timezone.utc).replace(tzinfo=None)


RECAP_AT = _at(DAY, 21, 6)                 # sleep 11pm: the window is 9 to 10:30pm
CARBS_ASK = "Wants carbs and fat shown in every nightly recap, not just calories and protein"


@pytest.fixture
def world(monkeypatch):
    """Recap on, guardrails say go, the card and the second look recorded instead of run, the old writer watched."""
    import heartbeat
    import nightly_recap as nr
    import second_look
    import stat_cards
    monkeypatch.setattr(config, "GOAL_RECORD_ENABLED", True)
    monkeypatch.setattr(config, "NIGHTLY_RECAP_ENABLED", True)
    monkeypatch.setattr(config, "COMMITMENTS_ENABLED", True)
    monkeypatch.setattr(config, "RECAP_FROM_COACH_ENABLED", False)
    box = {"cards": [], "old": [], "why": None, "followups": []}
    monkeypatch.setattr(stat_cards, "send_stat_card", lambda uid, kind, **kw: box["cards"].append((uid, kind)) or {"mode": "image"})
    monkeypatch.setattr(heartbeat, "guardrail_reason", lambda u, session, now=None, skip=frozenset(): box["why"])
    monkeypatch.setattr(second_look, "check", lambda uid, text, kind="text": text)
    monkeypatch.setattr(nr, "write_line", lambda user, p, note: box["old"].append("line") or "old writer's line.")
    monkeypatch.setattr(nr, "write_recap", lambda user, p, note: box["old"].append("recap") or None)
    import commitments
    monkeypatch.setattr(commitments, "write_followup",
                        lambda user, items, light: box["followups"].append([i["what"] for i in items]) or "how did it go?")
    return box


def _user(db, monkeypatch, *, listed=True, memory=None):
    u = make_user(db, name="Rae", user_timezone="America/Los_Angeles", preferred_channel="sms", sleep_time="23:00",
                  wake_time="07:30", calorie_target=2200, protein_target=130, user_profile_memory=memory)
    u.goal_record = {"destination": "squat 185", "by": "2027-05-14", "month": {"text": "3 a week", "by": "2027-01-03"},
                     "week": {"text": "3 sessions", "by": "2026-12-13", "sessions": 3}, "status": "active",
                     "focus": ["training"], "history": []}
    db.commit()
    if listed:
        ids = set(config.PERSON_FIRST_TRIAL_USER_IDS or ()) | {u.id}
        monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset(ids))
    return u


def _texts(db, user):
    from models import Message
    db.expire_all()
    return [(m.message_type, m.body) for m in db.query(Message).filter(Message.user_id == user.id, Message.direction == "out")
            .order_by(Message.id)]


def _recap_turns(stub):
    return [c for c in stub.calls if any("TONIGHT'S RECAP" in (b.get("text") or "") for b in (c.get("system") or [])
                                         if isinstance(b, dict))]


def _system_text(call) -> str:
    return "\n".join(b.get("text") or "" for b in call["system"] if isinstance(b, dict))


def test_the_listed_persons_recap_is_written_by_the_coach_with_what_it_remembers(db, world, anthropic_stub, monkeypatch):
    import nightly_recap as nr
    from models import Meal
    u = _user(db, monkeypatch, memory={"communication_preferences": [
        {"id": "m1", "text": CARBS_ASK, "ts": "2026-12-08T20:00:00+00:00"}]})
    db.add(Meal(user_id=u.id, eaten_at=_at(DAY, 12, 30), logged_at=_at(DAY, 12, 31), description="chicken rice bowl",
                calories=640, protein_g=45, carbs_g=70, fat_g=18))
    db.commit()
    said = "FOOD: chicken rice bowl · 640 cal · 45g protein · 70g carbs · 18g fat\nTOMORROW: squats"
    anthropic_stub.reply_with(lambda kw: ToolUse("send_recap", {"text": said}) if _recap_turns_one(kw) else None)
    assert nr.sweep(now=RECAP_AT) == 1
    (call,) = _recap_turns(anthropic_stub)
    seen = _system_text(call)
    assert CARBS_ASK in seen                                       # the standing ask is in front of the writer
    assert "12:30pm chicken rice bowl (640 cal, 45g protein, 70g carbs, 18g fat)" in seen
    assert "640 cal, 45g protein, 70g carbs and 18g fat eaten" in seen
    assert {t["name"] for t in call["tools"]} >= {"send_recap", "no_recap", "close_commitment", "open_commitment"}
    texts = _texts(db, u)
    assert len(texts) == 1 and texts[0][0] == "nightly_recap"
    assert "70g carbs" in texts[0][1] and "18g fat" in texts[0][1] and texts[0][1].endswith(nr.FIRST_NOTE)
    assert world["cards"] == [(u.id, "progress")] and world["old"] == []
    from models import Message
    assert db.query(Message).filter(Message.user_id == u.id, Message.message_type == "nightly_recap").one().sender == "nightly_recap"


def _recap_turns_one(kw) -> bool:
    return any("TONIGHT'S RECAP" in (b.get("text") or "") for b in (kw.get("system") or []) if isinstance(b, dict))


def test_everyone_else_keeps_the_recaps_own_writer(db, world, anthropic_stub, monkeypatch):
    import nightly_recap as nr
    from models import Meal
    u = _user(db, monkeypatch, listed=False)
    db.add(Meal(user_id=u.id, eaten_at=_at(DAY, 12), logged_at=_at(DAY, 12), description="bowl", calories=600, protein_g=40))
    db.commit()
    assert nr.sweep(now=RECAP_AT) == 1
    assert _recap_turns(anthropic_stub) == [] and world["old"] == ["line"]
    assert _texts(db, u)[0][1].startswith("old writer's line.")


def _legs(db, monkeypatch, *, follow_up_at):
    import commitments
    from models import Message
    u = _user(db, monkeypatch)
    db.add(Message(user_id=u.id, direction="in", body="legs at 8 tonight", message_type="freeform", created_at=_at(DAY, 17)))
    db.commit()
    c = commitments.open_(u.id, "user", "legs at 8 tonight", due_at=follow_up_at)
    return u, c["id"]


def test_the_legs_case_is_one_decision_and_one_text(db, world, anthropic_stub, monkeypatch):
    """Follow-up due 9:15pm, recap at 9:06pm, nothing logged: the coach sees the follow-up time as its own fact, asks
    about legs in the recap, and the follow-up does not go on its own."""
    import commitments
    import nightly_recap as nr
    from models import Commitment
    u, cid = _legs(db, monkeypatch, follow_up_at=_at(DAY, 21, 15))
    anthropic_stub.reply_with(lambda kw: ToolUse("send_recap", {
        "text": "Nothing logged today, and that's fine.\nHow did legs go?", "followed_up": [f"c{cid}"]})
        if _recap_turns_one(kw) else None)
    assert nr.sweep(now=RECAP_AT) == 1
    seen = _system_text(_recap_turns(anthropic_stub)[0])
    assert 'they said they would: "legs at 8 tonight"' in seen
    assert "The follow-up is set for 9:15pm: when to ask how it went" in seen and "not when they planned" in seen
    assert f"list c{cid} in followed_up" in seen
    assert "planned for 9:15" not in seen                          # the old fact that read the follow-up as the plan
    assert commitments.fire_due(now=_at(DAY, 21, 15)) == 0
    assert commitments.fire_due(now=_at(DAY, 21, 50)) == 0
    assert [t for t, _ in _texts(db, u)] == ["nightly_recap"] and world["followups"] == []
    db.expire_all()
    row = db.get(Commitment, cid)
    assert row.follow_ups == 1 and row.next_check_at is None and row.status == "open"   # asked; waits on their answer


def test_a_follow_up_due_in_the_hour_before_the_recap_waits_for_it_and_a_promise_does_not(db, world, anthropic_stub, monkeypatch):
    import commitments
    from models import Commitment
    u, cid = _legs(db, monkeypatch, follow_up_at=_at(DAY, 20, 50))
    mine = commitments.open_(u.id, "coach", "check how the new shoes feel", due_at=_at(DAY, 20, 50))
    assert commitments.fire_due(now=_at(DAY, 20, 50)) == 1           # the promise goes at its time
    assert world["followups"] == [["check how the new shoes feel"]]
    db.expire_all()
    theirs = db.get(Commitment, cid)
    assert theirs.next_check_at == _at(DAY, 21, 10)                 # the recap window opens at 9: it waits for it
    assert db.get(Commitment, mine["id"]).status == "done"


def test_a_follow_up_is_not_held_for_a_recap_that_will_not_go(db, world, anthropic_stub, monkeypatch):
    import commitments
    import nightly_recap as nr
    u, cid = _legs(db, monkeypatch, follow_up_at=_at(DAY, 20, 50))
    nr._set_pref(u.id, nightly_recap="off")
    assert commitments.fire_due(now=_at(DAY, 20, 50)) == 1


def test_the_coach_can_decide_on_no_recap_and_is_not_asked_again_that_evening(db, world, anthropic_stub, monkeypatch):
    import nightly_recap as nr
    from models import Message
    u = _user(db, monkeypatch)
    db.add(Message(user_id=u.id, direction="in", body="ugh rough day, leave me alone tonight", message_type="freeform",
                   created_at=_at(DAY, 18)))
    db.commit()
    anthropic_stub.reply_with(lambda kw: ToolUse("no_recap", {"reason": "they asked for space tonight"})
                              if _recap_turns_one(kw) else None)
    assert nr.sweep(now=RECAP_AT) == 0
    assert nr.sweep(now=RECAP_AT + timedelta(minutes=10)) == 0
    assert len(_recap_turns(anthropic_stub)) == 1 and _texts(db, u) == [] and world["cards"] == []
    db.expire_all()
    assert nr.due(db, db.get(type(u), u.id), RECAP_AT + timedelta(minutes=20)) == (False, "coach_declined_today")
    assert nr.due(db, db.get(type(u), u.id), RECAP_AT + timedelta(days=1))[1] != "coach_declined_today"


def test_no_decision_from_the_coach_falls_back_to_the_old_writer(db, world, anthropic_stub, monkeypatch):
    import nightly_recap as nr
    from models import Message
    u = _user(db, monkeypatch)
    db.add(Message(user_id=u.id, direction="in", body="long day", message_type="freeform", created_at=_at(DAY, 18)))
    db.commit()
    anthropic_stub.reply_with(lambda kw: Truncated() if _recap_turns_one(kw) else None)
    assert nr.sweep(now=RECAP_AT) == 1
    assert world["old"] == ["line"] and _texts(db, u)[0][1].startswith("old writer's line.")


def test_the_coach_can_close_a_commitment_the_day_settled_then_send(db, world, anthropic_stub, monkeypatch):
    import nightly_recap as nr
    from models import Commitment, Message
    u, cid = _legs(db, monkeypatch, follow_up_at=_at(DAY, 22, 45))
    db.add(Message(user_id=u.id, direction="in", body="legs done, brutal", message_type="freeform", created_at=_at(DAY, 20, 40)))
    db.commit()
    script = [ToolUse("close_commitment", {"id": f"c{cid}", "outcome": "did legs, said it was brutal"}, id="t1"),
              ToolUse("send_recap", {"text": "TRAINING: legs, brutal\nTOMORROW: walk it off"}, id="t2")]
    anthropic_stub.reply_with(lambda kw: script.pop(0) if _recap_turns_one(kw) and script else None)
    assert nr.sweep(now=RECAP_AT) == 1
    turns = _recap_turns(anthropic_stub)
    assert len(turns) == 2
    results = [b for m in turns[1]["messages"] if isinstance(m.get("content"), list) for b in m["content"]
               if isinstance(b, dict) and b.get("type") == "tool_result"]
    assert results and results[0]["content"].startswith("ok")
    db.expire_all()
    assert db.get(Commitment, cid).status == "done"


def test_the_coach_is_told_what_the_automatic_recap_is_only_where_it_writes_it(db, world, monkeypatch):
    from agent_loop import build_loop_context
    from models import User
    me = _user(db, monkeypatch)
    other = _user(db, monkeypatch, listed=False)
    assert "## THE NIGHTLY RECAP" in build_loop_context(db.get(User, me.id), db)
    assert "## THE NIGHTLY RECAP" not in build_loop_context(db.get(User, other.id), db)
    import nightly_recap as nr
    nr._set_pref(me.id, nightly_recap="off")
    db.expire_all()
    assert "## THE NIGHTLY RECAP" not in build_loop_context(db.get(User, me.id), db)


def test_the_event_lists_what_went_out_today_with_who_sent_it(db, world, monkeypatch):
    import coach_recap
    from models import Message, User
    u = _user(db, monkeypatch)
    db.add(Message(user_id=u.id, direction="out", body="morning. squats tonight?", message_type="heartbeat",
                   created_at=_at(DAY, 8, 5)))
    db.add(Message(user_id=u.id, direction="in", body="yep", message_type="freeform", created_at=_at(DAY, 8, 20)))
    db.add(Message(user_id=u.id, direction="out", body="drink water", message_type="water_reminder", created_at=_at(DAY, 15)))
    db.commit()
    text, folded = coach_recap.event(db, db.get(User, u.id), RECAP_AT, first=False)
    assert "- 8:05am, check-in: morning. squats tonight? (they texted after it)" in text
    assert "- 3:00pm, water reminder: drink water" in text and folded == []


def test_a_recap_of_one_labelled_line_is_laid_out_like_the_rest():
    """A quiet day: one labelled line and a question (the live legs case) is set out with the bold label, as a
    recap of several lines is; plain words go as they are."""
    import coach_recap
    from workouts.summary_card import bold
    assert coach_recap._shape("tomorrow: Rest day\nHow did legs go tonight?", 640) == \
        f"{bold('TOMORROW')}\n• Rest day\n\nHow did legs go tonight?"
    assert coach_recap._shape("How did legs go tonight?", 640) == "How did legs go tonight?"
