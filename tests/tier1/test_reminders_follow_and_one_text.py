"""Reminders follow what they do, and go out as one text per moment.

Production, 2026-12-27 (user 110, Asia/Bangkok). She already had a lunch reminder at 12:00, a dinner reminder at
7:00 pm and the program's gym ping at 1:00 pm. In the Sunday sit-down she asked: "would you mind remind me of that
intuitive eating after dessert of a meal". The only tool took a time on the clock, so the coach guessed: 1:30 pm and
7:45 pm, every day. Five reminders a day, two of them 30 and 45 minutes after another one, and neither tied to when
she actually eats.

Two builds, each with its own switch, each off for everyone and on for the trial list (trial.py):

REMINDER_FOLLOWS_ENABLED
  - set_reminder takes `after`: a meal or a workout, a delay, and the time of day from which one counts
  - `time` is then when it goes on a day nothing is logged
  - a meal logged at 12:40 moves that day's reminder to 12:40 plus the delay; the next day it is back at its time
  - on a reply turn the coach is told what is due within minutes, so it can say it there and drop that one

REMINDERS_ONE_TEXT_ENABLED
  - reminders of one person due within 45 minutes of each other go out as one text, written once from all of them
  - never folded into another text: a water rhythm, the program's gym ping, one still waiting for its meal,
    and a one-off before its time (they asked for that ping at that time)
  - setting a reminder near one they already have: the tool result says which, when and how many a day that makes

Off: every reminder is set and sent exactly as before.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import config
import trial
from tests.factories import make_user

TZ = ZoneInfo("Asia/Bangkok")
# Tomorrow, her time: far enough that nothing below is in the past, near enough that she is not a "quiet" person.
DAY = (datetime.now(TZ) + timedelta(days=1)).date()
EVERY_DAY = "mon,tue,wed,thu,fri,sat,sun"
LUNCH = "Lunch time: eggs or chicken, broccoli, rice or potato, then a protein drink"
DINNER = "Dinner time: protein, broccoli, rice or potato, then a protein drink"
SWEET = "Finished your planned sweet? Close the meal now: tea, brush your teeth, or a 10 minute walk."


def T(hour, minute=0, day_offset=0) -> datetime:
    d = DAY + timedelta(days=day_offset)
    return datetime(d.year, d.month, d.day, hour, minute, tzinfo=TZ).astimezone(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    for name in ("REMINDERS_ENABLED", "REMINDER_FOLLOWS_ENABLED", "REMINDERS_ONE_TEXT_ENABLED", "COACH_MOVES_PINGS_ENABLED",
                 "UPDATE_REMINDER_TOOL_ENABLED"):
        monkeypatch.setattr(config, name, True)
    monkeypatch.setattr(config, "REMINDER_SEES_THE_DAY_ENABLED", False)
    monkeypatch.setattr(config, "REMINDERS_ONE_TEXT_WINDOW_MIN", 45)
    monkeypatch.setattr(config, "REMINDER_NEAR_MIN", 120)
    monkeypatch.setattr(config, "REMINDER_IN_REPLY_MIN", 20)


def _her(db, **over):
    from models import Message
    kw = dict(onboarding_step=3, name="Sam", user_timezone="Asia/Bangkok", preferred_channel="sms", wake_time="06:30",
              sleep_time="23:00")
    kw.update(over)
    u = make_user(db, **kw)
    db.add(Message(user_id=u.id, direction="in", body="thanksss", message_type="freeform",
                   created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
    db.commit()
    return u


def _rem(db, u, text, hhmm, *, days=EVERY_DAY, source="model", every_hours=None, **follow):
    from models import Reminder
    h, m = (int(x) for x in hhmm.split(":"))
    r = Reminder(user_id=u.id, text=text, local_time=hhmm, recur_days=days, source=source, fire_at=T(h, m), active=True,
                 every_hours=every_hours, follows=follow.get("follows"), follow_delay_min=follow.get("delay"),
                 follows_from=follow.get("frm"))
    db.add(r)
    db.commit()
    return r.id


def _row(db, rid):
    from models import Reminder
    db.expire_all()
    return db.get(Reminder, rid)


def _meal(db, u, eaten, what="rice, chicken, vegetables"):
    from models import Meal
    db.add(Meal(user_id=u.id, description=what, calories=450, protein_g=35, eaten_at=eaten, logged_at=eaten, source="text"))
    db.commit()


def _texts(db, u):
    from models import Message
    db.expire_all()
    return [m.body for m in db.query(Message).filter_by(user_id=u.id, direction="out").order_by(Message.id)]


# ─── the tool ────────────────────────────────────────────────────────────────

def test_the_tool_takes_after_only_where_the_build_is_on(db, monkeypatch):
    import agent_loop
    import agent_tools
    me, other = _her(db), _her(db)
    monkeypatch.setattr(config, "REMINDER_FOLLOWS_ENABLED", False)
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({me.id}))
    base = agent_tools._set_reminder_base()
    assert "after" not in base["input_schema"]["properties"]
    assert agent_tools.set_reminder_tool() == base and agent_tools.set_reminder_tool(other) == base
    mine = agent_tools.set_reminder_tool(me)
    assert mine["input_schema"]["properties"]["after"]["properties"]["what"]["enum"] == ["meal", "workout"]
    assert mine["description"].startswith(base["description"]) and "Do not guess a clock time" in mine["description"]
    # The list everyone is sent (shared_tools.py) is what it was: the stored copy of the prompt is not written again.
    shared = {t["name"]: t for t in agent_loop.reply_tools(None) if isinstance(t, dict) and t.get("name")}
    theirs = {t["name"]: t for t in agent_loop.reply_tools(other) if isinstance(t, dict) and t.get("name")}
    own = {t["name"]: t for t in agent_loop.reply_tools(me) if isinstance(t, dict) and t.get("name")}
    assert shared["set_reminder"] == base and theirs["set_reminder"] == base
    assert "after" in own["set_reminder"]["input_schema"]["properties"]
    # Off for them, an `after` the model sends anyway is not read: a plain clock reminder, as before.
    out = agent_tools.handle_set_reminder(other.id, {"text": SWEET, "time": "13:30", "days": ["daily"],
                                                     "after": {"what": "meal", "delay_min": 30}})
    assert out.startswith("ok: reminder set")
    from models import Reminder
    r = db.query(Reminder).filter_by(user_id=other.id).one()
    assert r.follows is None and "after a meal" not in out


def test_set_after_a_meal_and_what_the_coach_is_shown(db):
    import agent_tools
    import reminders
    u = _her(db)
    out = agent_tools.handle_set_reminder(u.id, {"text": SWEET, "time": "13:30", "days": ["daily"],
                                                 "after": {"what": "meal", "delay_min": 30, "from": "11:00"}})
    from models import Reminder
    r = db.query(Reminder).filter_by(user_id=u.id).one()
    assert (r.follows, r.follow_delay_min, r.follows_from, r.local_time, r.recur_days) == ("meal", 30, "11:00", "13:30", EVERY_DAY)
    assert "30 min after a meal is logged from 11:00am on; at 1:30pm on a day none is" in out
    block = reminders.context_block(db.get(type(u), u.id), db)
    assert "30 min after a meal is logged from 11:00am on" in block and f"id={r.id}" in block


@pytest.mark.parametrize("after, time, days, every, wants", [
    ({"what": "nap"}, "13:30", ["daily"], None, "use 'meal' or 'workout'"),
    ({"what": "meal", "from": "14:00"}, "13:30", ["daily"], None, "must be earlier than time"),
    ({"what": "meal", "delay_min": 900}, "13:30", ["daily"], None, "0 to 240"),
    ({"what": "meal", "delay_min": "soon"}, "13:30", ["daily"], None, "whole number of minutes"),
    ({"what": "meal"}, None, None, 2, "not both"),
])
def test_an_after_that_cannot_work_is_an_error_the_coach_can_read(db, after, time, days, every, wants):
    import agent_tools
    u = _her(db)
    payload = {"text": SWEET, "after": after}
    if time:
        payload["time"] = time
    if days:
        payload["days"] = days
    if every:
        payload["every_hours"] = every
    out = agent_tools.handle_set_reminder(u.id, payload)
    assert out.startswith("error:") and wants in out
    from models import Reminder
    assert db.query(Reminder).filter_by(user_id=u.id).count() == 0


# ─── following a meal ────────────────────────────────────────────────────────

def test_lunch_logged_at_1240_moves_it_to_1310_and_tomorrow_it_is_back_at_its_time(db, sms_capture, anthropic_stub):
    import reminders
    u = _her(db)
    rid = _rem(db, u, SWEET, "13:30", follows="meal", delay=30, frm="11:00")
    assert reminders.follow_logged(T(12, 30)) == 0 and _row(db, rid).fire_at == T(13, 30)      # nothing logged yet
    _meal(db, u, T(12, 40))
    assert reminders.follow_logged(T(12, 41)) == 1
    r = _row(db, rid)
    assert r.fire_at == T(13, 10) and r.followed_at == T(12, 40)
    assert reminders.follow_logged(T(12, 50)) == 0                                             # once per day
    anthropic_stub.push("Sweet's done? Close the meal: tea, teeth or a short walk.")
    assert reminders.fire_due(T(13, 9)) == 0
    assert reminders.fire_due(T(13, 10, ) + timedelta(seconds=20)) == 1
    assert _texts(db, u) == ["Sweet's done? Close the meal: tea, teeth or a short walk."]
    r = _row(db, rid)
    assert r.active and r.sent_count == 1 and r.fire_at == T(13, 30, day_offset=1)             # not today's 1:30 pm
    assert reminders.fire_due(T(13, 31)) == 0 and len(_texts(db, u)) == 1


def test_nothing_logged_it_goes_at_its_time(db, sms_capture, anthropic_stub):
    import reminders
    u = _her(db)
    rid = _rem(db, u, SWEET, "13:30", follows="meal", delay=30, frm="11:00")
    _meal(db, u, T(8, 0), what="oats, egg, milk")                    # breakfast, before 11:00: not the meal it follows
    assert reminders.follow_logged(T(13, 0)) == 0
    anthropic_stub.push("Close the meal: tea, teeth or a short walk.")
    assert reminders.fire_due(T(13, 29)) == 0 and reminders.fire_due(T(13, 30) + timedelta(seconds=30)) == 1
    assert _row(db, rid).fire_at == T(13, 30, day_offset=1)


def test_a_meal_told_about_late_sends_it_on_that_sweep(db, sms_capture, anthropic_stub):
    """She texts at 1:00 pm that she ate at 12:00: 12:30 has passed, so it is due now."""
    import reminders
    u = _her(db)
    rid = _rem(db, u, SWEET, "13:30", follows="meal", delay=30, frm="11:00")
    _meal(db, u, T(12, 0))
    anthropic_stub.push("Close the meal: tea, teeth or a short walk.")
    assert reminders.fire_due(T(13, 0)) == 1
    r = _row(db, rid)
    assert r.followed_at == T(12, 0) and r.fire_at == T(13, 30, day_offset=1) and len(_texts(db, u)) == 1


def test_a_meal_close_to_its_time_moves_it_later(db):
    import reminders
    u = _her(db)
    rid = _rem(db, u, SWEET, "13:30", follows="meal", delay=30, frm="11:00")
    _meal(db, u, T(13, 20))
    assert reminders.follow_logged(T(13, 21)) == 1 and _row(db, rid).fire_at == T(13, 50)


def test_with_no_from_a_meal_in_the_three_hours_before_counts(db):
    import reminders
    u = _her(db)
    rid = _rem(db, u, SWEET, "19:45", follows="meal", delay=20)
    _meal(db, u, T(16, 30))                                          # more than three hours before 7:45 pm
    assert reminders.follow_logged(T(17, 0)) == 0
    _meal(db, u, T(19, 5))
    assert reminders.follow_logged(T(19, 6)) == 1 and _row(db, rid).fire_at == T(19, 25)


def test_after_a_workout(db):
    from models import Workout
    import reminders
    u = _her(db)
    rid = _rem(db, u, "protein within the hour: the shake and a banana", "15:00", follows="workout", delay=10, frm="12:00")
    _meal(db, u, T(12, 30))
    assert reminders.follow_logged(T(12, 40)) == 0                   # a meal is not a workout
    db.add(Workout(user_id=u.id, workout_type="lower", completed=True, date=T(14, 5), exercises=[]))
    db.commit()
    assert reminders.follow_logged(T(14, 6)) == 1 and _row(db, rid).fire_at == T(14, 15)


def test_one_the_coach_moved_for_today_is_left_where_the_coach_put_it(db):
    import ping_control
    import reminders
    u = _her(db)
    rid = _rem(db, u, SWEET, "13:30", follows="meal", delay=30, frm="11:00")
    assert "error" not in ping_control.move_next(u.id, rid, "14:15", now=T(11, 30))
    _meal(db, u, T(12, 40))
    assert reminders.follow_logged(T(12, 41)) == 0 and _row(db, rid).fire_at == T(14, 15)


def test_skipping_the_one_that_moved_does_not_bring_it_back_at_its_time_today(db):
    import ping_control
    import reminders
    u = _her(db)
    rid = _rem(db, u, SWEET, "13:30", follows="meal", delay=30, frm="11:00")
    _meal(db, u, T(12, 40))
    reminders.follow_logged(T(12, 41))
    assert "error" not in ping_control.skip_next(u.id, rid, now=T(12, 45))
    assert _row(db, rid).fire_at == T(13, 30, day_offset=1)


def test_off_for_them_a_row_that_follows_goes_at_its_clock_time(db, monkeypatch, sms_capture, anthropic_stub):
    import reminders
    u = _her(db)
    rid = _rem(db, u, SWEET, "13:30", follows="meal", delay=30, frm="11:00")
    monkeypatch.setattr(config, "REMINDER_FOLLOWS_ENABLED", False)
    _meal(db, u, T(12, 40))
    assert reminders.follow_logged(T(12, 41)) == 0 and _row(db, rid).fire_at == T(13, 30)
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({u.id}))
    assert trial.on("REMINDER_FOLLOWS_ENABLED", u)
    assert reminders.follow_logged(T(12, 42)) == 1 and _row(db, rid).fire_at == T(13, 10)


# ─── said in the reply ───────────────────────────────────────────────────────

def test_on_a_reply_turn_the_coach_is_told_what_is_due_within_minutes(db, monkeypatch):
    import reminders
    u = _her(db)
    rid = _rem(db, u, SWEET, "13:30", follows="meal", delay=30, frm="11:00")
    _rem(db, u, DINNER, "19:00")
    user = db.get(type(u), u.id)
    assert reminders.due_soon_line(user, db, now=T(12, 50)) is None                  # 40 minutes away
    line = reminders.due_soon_line(user, db, now=T(13, 18))
    assert line.startswith("## A REMINDER IS ABOUT TO GO WHILE THEY ARE HERE")
    assert SWEET in line and f"id={rid}" in line and DINNER not in line
    assert '{"skip": true}' in line and "cancel_reminder" in line
    monkeypatch.setattr(config, "REMINDER_FOLLOWS_ENABLED", False)
    assert reminders.due_soon_line(user, db, now=T(13, 18)) is None
    monkeypatch.setattr(config, "REMINDER_FOLLOWS_ENABLED", True)
    monkeypatch.setattr(config, "COACH_MOVES_PINGS_ENABLED", False)                  # it could not drop the one due
    assert reminders.due_soon_line(user, db, now=T(13, 18)) is None


# ─── one text per moment ─────────────────────────────────────────────────────

def test_two_due_within_45_minutes_go_out_as_one_text(db, sms_capture, anthropic_stub):
    import reminders
    u = _her(db)
    dinner = _rem(db, u, DINNER, "19:00")
    sweet = _rem(db, u, SWEET, "19:45")
    seen = {}

    def handler(kw):
        seen["ask"] = kw["messages"][0]["content"]
        return "Dinner time: protein and broccoli first. Around 7:45, one plated sweet, then tea to close."
    anthropic_stub.reply_with(handler)
    assert reminders.fire_due(T(19, 0) + timedelta(seconds=20)) == 1
    assert _texts(db, u) == ["Dinner time: protein and broccoli first. Around 7:45, one plated sweet, then tea to close."]
    assert "2 reminders for them are due around now" in seen["ask"] and DINNER in seen["ask"] and SWEET in seen["ask"]
    assert "ONE text that carries all of them" in seen["ask"] and "say that time" in seen["ask"]
    assert seen["ask"].index(DINNER) < seen["ask"].index(SWEET)
    d, s = _row(db, dinner), _row(db, sweet)
    assert (d.sent_count, s.sent_count) == (1, 1) and d.last_sent_at == s.last_sent_at
    assert d.fire_at == T(19, 0, day_offset=1) and s.fire_at == T(19, 45, day_offset=1)       # not today's 7:45 again
    assert reminders.fire_due(T(19, 46)) == 0 and len(_texts(db, u)) == 1


def test_two_due_at_the_same_minute_are_one_text(db, sms_capture, anthropic_stub):
    import reminders
    u = _her(db)
    a, b = _rem(db, u, "take creatine", "08:00"), _rem(db, u, "vitamin D with breakfast", "08:00", days=None)
    anthropic_stub.push("Creatine and your vitamin D with breakfast.")
    assert reminders.fire_due(T(8, 0) + timedelta(seconds=30)) == 1
    assert _texts(db, u) == ["Creatine and your vitamin D with breakfast."]
    assert _row(db, a).fire_at == T(8, 0, day_offset=1) and _row(db, b).active is False       # the one-off is done


def test_further_apart_than_the_window_they_stay_two_texts(db, sms_capture, anthropic_stub):
    import reminders
    u = _her(db)
    _rem(db, u, LUNCH, "12:00")
    _rem(db, u, SWEET, "13:30")
    anthropic_stub.push("Lunch time.", "Close the meal.")
    assert reminders.fire_due(T(12, 0) + timedelta(seconds=20)) == 1 and _texts(db, u) == ["Lunch time."]
    assert reminders.fire_due(T(13, 30) + timedelta(seconds=20)) == 1 and _texts(db, u) == ["Lunch time.", "Close the meal."]


def test_what_is_never_folded_into_another_text(db, sms_capture, anthropic_stub):
    """A water rhythm, the program's gym ping, and one still waiting for the meal it follows."""
    import reminders
    u = _her(db)
    lunch = _rem(db, u, LUNCH, "12:00")
    water = _rem(db, u, "drink water", "12:10", days=None, every_hours=2)
    gym = _rem(db, u, "gym", "12:30", source="program")
    waiting = _rem(db, u, SWEET, "12:40", follows="meal", delay=30, frm="11:00")
    seen = {}

    def handler(kw):
        seen["ask"] = kw["messages"][0]["content"]
        return "Lunch time: eggs or chicken, broccoli, then your protein drink."
    anthropic_stub.reply_with(handler)
    assert reminders.fire_due(T(12, 0) + timedelta(seconds=20)) == 1
    assert "reminders for them are due around now" not in seen["ask"]                         # written as one reminder
    assert _row(db, lunch).sent_count == 1
    for rid in (water, gym, waiting):
        assert not _row(db, rid).sent_count


def test_a_one_off_they_asked_for_at_a_time_is_not_sent_early_inside_another_text(db, sms_capture, anthropic_stub):
    import reminders
    u = _her(db)
    dinner = _rem(db, u, DINNER, "19:00")
    call = _rem(db, u, "call mom", "19:30", days=None)
    anthropic_stub.push("Dinner time.", "Time to call your mom.")
    assert reminders.fire_due(T(19, 0) + timedelta(seconds=20)) == 1 and _texts(db, u) == ["Dinner time."]
    assert _row(db, call).active and not _row(db, call).sent_count and _row(db, dinner).sent_count == 1
    assert reminders.fire_due(T(19, 30) + timedelta(seconds=20)) == 1
    assert _texts(db, u) == ["Dinner time.", "Time to call your mom."] and _row(db, call).active is False


def test_one_that_followed_its_meal_is_folded_once_its_time_is_close(db, sms_capture, anthropic_stub):
    import reminders
    u = _her(db)
    dinner = _rem(db, u, DINNER, "19:00")
    sweet = _rem(db, u, SWEET, "19:45", follows="meal", delay=30, frm="17:30")
    _meal(db, u, T(18, 40))                                           # she ate early: the sweet one moves to 7:10 pm
    anthropic_stub.push("Dinner's done, so: one plated sweet, then tea to close the meal.")
    assert reminders.fire_due(T(19, 0) + timedelta(seconds=20)) == 1
    assert len(_texts(db, u)) == 1 and _row(db, dinner).sent_count == 1 and _row(db, sweet).sent_count == 1
    assert _row(db, sweet).fire_at == T(19, 45, day_offset=1)


def test_a_group_the_coach_calls_moot_is_skipped_only_when_all_of_it_repeats(db, sms_capture, anthropic_stub):
    import reminders
    u = _her(db)
    a, b = _rem(db, u, DINNER, "19:00"), _rem(db, u, SWEET, "19:30")
    anthropic_stub.push("SKIP: she already ate and had her sweet")
    assert reminders.fire_due(T(19, 0) + timedelta(seconds=20)) == 0 and _texts(db, u) == []
    assert _row(db, a).fire_at == T(19, 0, day_offset=1) and _row(db, b).fire_at == T(19, 30, day_offset=1)
    assert not _row(db, a).sent_count and not _row(db, b).sent_count
    # With a one-off in it the text always goes, in the reminders' own words.
    v = _her(db)
    _rem(db, v, DINNER, "19:00")
    _rem(db, v, "call the clinic about Thursday", "19:00", days=None)
    anthropic_stub.push("SKIP: nothing to say")
    assert reminders.fire_due(T(19, 0) + timedelta(seconds=20)) == 1
    assert _texts(db, v) == [f"Reminder: {DINNER}; call the clinic about Thursday"]


def test_off_two_due_together_are_two_texts_as_before(db, monkeypatch, sms_capture, anthropic_stub):
    import reminders
    monkeypatch.setattr(config, "REMINDERS_ONE_TEXT_ENABLED", False)
    u = _her(db)
    _rem(db, u, DINNER, "19:00")
    _rem(db, u, SWEET, "19:00")
    asks = []

    def handler(kw):
        asks.append(kw["messages"][0]["content"])
        return f"text {len(asks)}"
    anthropic_stub.reply_with(handler)
    assert reminders.fire_due(T(19, 0) + timedelta(seconds=20)) == 2
    assert _texts(db, u) == ["text 1", "text 2"] and all("Earlier they asked you to remind them" in a for a in asks)


# ─── the fact in the tool result ─────────────────────────────────────────────

def test_setting_one_near_another_says_so_as_her_day_was(db):
    """Her day on 2026-12-27: lunch 12:00, gym 1:00 pm, dinner 7:00 pm, and the two the coach added."""
    import agent_tools
    u = _her(db)
    lunch, gym, dinner = _rem(db, u, LUNCH, "12:00"), _rem(db, u, "gym", "13:00", days="mon,tue,thu,fri", source="program"), _rem(db, u, DINNER, "19:00")
    out = agent_tools.handle_set_reminder(u.id, {"text": SWEET, "time": "13:30", "days": ["daily"]})
    first, note = out.split("\n", 1)
    assert first.startswith("ok: reminder set") and "1:30pm" in first
    assert "they now have 4 reminders" in note
    assert f"12:00pm 'Lunch time: eggs or chicken, broccoli, rice or pot' (id={lunch})" in note
    assert f"The nearest is 'gym' (id={gym}), 30 minutes before this one" in note
    assert "put the line on that reminder instead (update_reminder" in note and "go out as one text" in note
    out = agent_tools.handle_set_reminder(u.id, {"text": SWEET, "time": "19:45", "days": ["daily"]})
    note = out.split("\n", 1)[1]
    assert "they now have 5 reminders" in note and f"(id={dinner}), 45 minutes before this one" in note


def test_nothing_near_and_the_result_is_what_it_was(db, monkeypatch):
    import agent_tools
    u = _her(db)
    _rem(db, u, LUNCH, "12:00")
    _rem(db, u, "drink water", "07:00", days=None, every_hours=2)
    far = agent_tools.handle_set_reminder(u.id, {"text": "go run", "time": "18:30", "days": ["tue", "thu"]})
    assert "\n" not in far and far.startswith("ok: reminder set — 'go run' — tue/thu 6:30pm")
    monkeypatch.setattr(config, "REMINDERS_ONE_TEXT_ENABLED", False)
    near = agent_tools.handle_set_reminder(u.id, {"text": SWEET, "time": "12:30", "days": ["daily"]})
    assert "\n" not in near and near.startswith("ok: reminder set")


# ─── her day, old and new ────────────────────────────────────────────────────

def test_her_day_as_it_would_go(db, sms_capture, anthropic_stub):
    """The lunch and dinner reminders as they are, and the "close the meal" one following each meal she logs.
    She logs lunch at 12:40 and dinner at 7:20 pm. Each cue lands half an hour after she ate, not on a guessed clock."""
    import reminders
    u = _her(db)
    _rem(db, u, LUNCH, "12:00")
    _rem(db, u, DINNER, "19:00")
    after_lunch = _rem(db, u, SWEET, "13:30", follows="meal", delay=30, frm="11:00")
    after_dinner = _rem(db, u, SWEET, "20:30", follows="meal", delay=30, frm="17:30")
    anthropic_stub.reply_with(lambda kw: "ok")
    sent_at = []
    for minute in range(11 * 60, 21 * 60 + 1):
        now = T(minute // 60, minute % 60) + timedelta(seconds=5)
        if minute == 12 * 60 + 40 or minute == 19 * 60 + 20:
            _meal(db, u, T(minute // 60, minute % 60))
        if reminders.fire_due(now):
            sent_at.append(f"{minute // 60}:{minute % 60:02d}")
    assert sent_at == ["12:00", "13:10", "19:00", "19:50"]
    assert _row(db, after_lunch).fire_at == T(13, 30, day_offset=1) and _row(db, after_dinner).fire_at == T(20, 30, day_offset=1)
