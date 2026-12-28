"""Setup closes with "here's your week one": two bubbles, one question.

Today's close (build simulations, 2026-12-04): a reaction bubble, a long summary with a link,
three program bubbles (the week, every exercise, how progression works), and on their next
text a connect offer, a water offer, the card pitch, the card and its tour. 7 to 10 texts in
one go, three of them asking something. Someone who asked for a workout at the gym got the
"got any number at all?" ask, the feature rundown and a connect offer before the card.

The new close (step 3.2 of the build plan), for the people the one loop is on for:

  bubble 1   their reaction (if any) and the numbers
  bubble 2   week one: the days, when the first session is, ONE question

The exercise list lives on the card (someone on SMS is told how to get it as text). "How it
moves" waits for the first card. A session set before they are awake is asked about. When a
workout is owed, bubble 1 goes and then the card, built on starting guesses, with nothing
else in between.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

import config
from tests.factories import make_user


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    for name, value in (("WEEK_ONE_CLOSE_ENABLED", True), ("INTAKE_IN_LOOP_ENABLED", True),
                        ("INTAKE_IN_LOOP_USER_IDS", frozenset()), ("INTAKE_IN_LOOP_SINCE", None),
                        ("ONBOARDING_RUNDOWN_ENABLED", False), ("WATER_OFFER_ENABLED", False),
                        ("PHOTON_PROVISIONING_ENABLED", False), ("CARD_SETUP_ENABLED", True),
                        ("EPISODIC_ENABLED", False)):
        monkeypatch.setattr(config, name, value)


@pytest.fixture
def card(monkeypatch):
    """Starting a workout session, recorded instead of run."""
    import workouts.start as start
    import workouts.card_setup as cs
    calls = []
    monkeypatch.setattr(start, "start_workout_session",
                        lambda uid, *a, **kw: calls.append((uid, kw)) or {"surface": "card"})
    monkeypatch.setattr(cs, "run_onboarding_setup", lambda uid, **kw: calls.append(("setup card", uid)) or "sent")
    return calls


@pytest.fixture
def sequence(monkeypatch):
    import setup_sequence as ss
    calls = []
    monkeypatch.setattr(ss, "kickoff", lambda uid: calls.append(uid) or None)
    return calls


def _ready(db, **over):
    kw = dict(onboarding_step=2, name="Jordan", age=20, gender="male", height_ft=6, height_in=2, weight_lbs=165,
              goal="muscle_building", experience="intermediate", equipment="full_gym", occupation="physics major",
              activity_level="sedentary", avg_steps=7000, workout_days="mon,tue,wed,thu,fri,sat", workout_time="18:00",
              current_split="ppl", cooking_situation="frat meals", diet="omnivore", injuries="none",
              wake_time="09:00", sleep_time="01:00", existing_tools="none", reported_intake=2000,
              preferred_channel="sms", user_timezone="America/Los_Angeles")
    kw.update(over)
    return make_user(db, **kw)


def _close(user, **kw):
    import onboarding_agent as oa
    return oa._complete_onboarding(user, "sounds good", **kw)


def _bodies(sms_capture):
    return [b for _p, b in sms_capture]


def _out_types(db, user):
    from models import Message
    db.expire_all()
    return [m.message_type for m in db.query(Message).filter(Message.user_id == user.id, Message.direction == "out").order_by(Message.id)]


def test_two_bubbles_and_one_question(db, sms_capture, card, sequence):
    from models import User
    user = _ready(db)
    assert _close(user) is True
    b = _bodies(sms_capture)
    assert len(b) == 2
    assert "cal and" in b[0] and "g protein a day" in b[0] and "?" not in b[0]
    # on SMS the dots between days are sent as dashes (GSM-7), as the old brief's were
    assert b[1].replace(" - ", " · ").startswith("Week one: mon push · tue pull · wed legs · thu push · fri pull · sat legs at 6pm. First one's ")
    assert b[1].count("?") == 1 and "".join(b).count("?") == 1
    for gone in ("bench press", "how it moves", "ok so far this is what i have", "http"):
        assert gone not in "\n".join(b)
    assert _out_types(db, user) == ["onboarding", "program_brief"]
    db.expire_all()
    row = db.get(User, user.id)
    assert row.onboarding_step == 3 and row.calorie_target and (row.program or {}).get("days")


def test_nothing_else_goes_until_they_answer(db, sms_capture, card, sequence):
    user = _ready(db)
    _close(user)
    assert card == [] and sequence == [] and len(sms_capture) == 2


def test_their_reaction_rides_in_the_first_bubble(db, sms_capture, card, sequence):
    user = _ready(db)
    _close(user, reaction="frat meals work fine, we just add on top.")
    b = _bodies(sms_capture)
    assert len(b) == 2 and b[0].startswith("frat meals work fine, we just add on top. ")
    assert "cal and" in b[0]


def test_the_numbers_are_the_same_ones_the_old_summary_gave(db, sms_capture, card, sequence):
    """A ramp from what they eat now is still said, in the same words."""
    user = _ready(db)
    _close(user)
    b0 = _bodies(sms_capture)[0]
    assert b0.startswith("You're at about 2000 cal now, so ") and "we step up to it as the scale moves" in b0
    assert b0.endswith("Text me what you eat or send a pic and I log it from there")


def test_a_session_before_they_are_awake_is_asked_about(db, sms_capture, card, sequence):
    from models import User
    from workouts.program import handle_days_reply
    user = _ready(db, workout_time="08:00", wake_time="09:30")
    _close(user)
    b1 = _bodies(sms_capture)[1]
    assert "at 8am" in b1 and "up at 9:30" in b1 and b1.count("?") == 1 and "later" in b1
    db.expire_all()
    assert (db.get(User, user.id).program or {}).get("ask") == "time"
    # a bare yes or no to a question about the TIME is not "lock those days": the coach answers it
    assert handle_days_reply(user.id, "yes") is None
    assert handle_days_reply(user.id, "nah 8 is fine") is None


def test_a_guessed_wake_time_is_said_as_a_guess(db, sms_capture, card, sequence):
    user = _ready(db, workout_time="08:00", wake_time="11:00", sleep_estimated=True)
    _close(user)
    b1 = _bodies(sms_capture)[1]
    assert "I guessed you're up around 11" in b1 and "you said" not in b1 and b1.count("?") == 1


def test_a_time_that_fits_gets_the_plain_question_and_a_yes_locks_it(db, sms_capture, card, sequence):
    from workouts.program import handle_days_reply
    user = _ready(db)                                  # up at 9, trains at 6pm
    _close(user)
    b1 = _bodies(sms_capture)[1]
    assert b1.endswith("That work?") and "up at" not in b1
    assert (handle_days_reply(user.id, "Yes") or "").startswith("Locked in.")


@pytest.mark.parametrize("now,done_today,want", [
    (datetime(2027, 1, 5, 11, 0), False, ("tue", "today")),          # tuesday morning, session at 6pm
    (datetime(2027, 1, 5, 19, 30), False, ("wed", "tomorrow")),      # tuesday, past the session time
    (datetime(2027, 1, 5, 11, 0), True, ("wed", "tomorrow")),        # they already trained today
    (datetime(2027, 1, 9, 20, 0), False, ("mon", "monday")),         # saturday night → monday
])
def test_when_the_first_session_is(now, done_today, want):
    import week_one
    prog = {"days": {d: "push" for d in ("mon", "tue", "wed", "thu", "fri", "sat")},
            "times": {d: "18:00" for d in ("mon", "tue", "wed", "thu", "fri", "sat")}}
    assert week_one.first_session(prog, now, done_today=done_today)[:2] == want


def test_a_session_with_no_clock_time_is_not_today_late_at_night():
    import week_one
    prog = {"days": {"tue": "upper", "thu": "lower"}, "times": {"tue": "", "thu": ""}}
    assert week_one.first_session(prog, datetime(2027, 1, 5, 14, 0))[:2] == ("tue", "today")
    assert week_one.first_session(prog, datetime(2027, 1, 5, 23, 0))[:2] == ("thu", "thursday")


def _bubble(first_label, **kw):
    import week_one
    from types import SimpleNamespace
    prog = {"split": "ppl", "days_source": "stated", "days": {"mon": "push", "tue": "pull", "wed": "legs"},
            "times": {"mon": "18:00", "tue": "18:00", "wed": "18:00"}}
    user = SimpleNamespace(wake_time=None, sleep_estimated=False)
    return week_one.week_bubble(user, prog, channel="imessage", local_now=datetime(2027, 1, 5, 11, 0),
                                first_label=first_label, **kw)[0]


def test_the_first_day_is_named_only_when_the_card_would_be_the_same_day():
    """Sim 2026-12-04: "first one's tomorrow, legs", then "here's ur first card, pull day" (the card
    follows what they last trained). When the two differ the line says when and nothing more."""
    assert "First one's today, pull." in _bubble("pull")
    assert "First one's today, pull." in _bubble(None)
    assert "First one's tomorrow." in _bubble("pull", done_today=True)          # calendar says legs, the card would say pull
    assert "First one's tomorrow, legs." in _bubble("legs", done_today=True)


def test_only_the_early_day_is_named_when_the_days_have_different_times():
    import week_one
    from types import SimpleNamespace
    prog = {"days": {"mon": "upper", "thu": "lower"}, "times": {"mon": "08:00", "thu": "18:00"}}
    user = SimpleNamespace(wake_time="09:30", sleep_estimated=False)
    assert week_one.too_early(user, prog) == ("08:00", "09:30", "mon")
    text, ask = week_one.week_bubble(user, {**prog, "split": "upper_lower", "days_source": "stated"}, channel="imessage",
                                     local_now=datetime(2027, 1, 5, 11, 0))
    assert ask == "time" and "mon's at 8am" in text and "these are at" not in text and text.count("?") == 1
    same = {"days": prog["days"], "times": {"mon": "08:00", "thu": "08:00"}}
    assert week_one.too_early(user, same) == ("08:00", "09:30", None)


def test_someone_on_sms_is_told_how_to_get_the_exercises(db, sms_capture, card, sequence, monkeypatch):
    import week_one
    from workouts.program import handle_days_reply
    user = _ready(db)
    monkeypatch.setattr(week_one, "_channel", lambda uid: "sms")
    _close(user)
    b1 = _bodies(sms_capture)[1]
    assert "Say 'list'" in b1 and b1.count("?") == 1
    line = handle_days_reply(user.id, "list")
    assert line and "push = bench press" in line and "legs = squat" in line


def test_someone_on_imessage_is_not(db, sms_capture, card, sequence, monkeypatch):
    import week_one
    user = _ready(db)
    monkeypatch.setattr(week_one, "_channel", lambda uid: "imessage")
    _close(user)
    assert "say 'list'" not in _bodies(sms_capture)[1]


def test_a_workout_that_is_owed_gets_the_numbers_then_the_card(db, sms_capture, card, sequence):
    from models import User
    user = _ready(db, cooking_situation=None, wake_time=None, sleep_time=None)     # the early exit
    _close(user, early=True, reaction="ok, no overhead pressing for now.")
    b = _bodies(sms_capture)
    assert len(b) == 1 and b[0].startswith("ok, no overhead pressing for now. ") and "cal and" in b[0]
    # a live session on starting guesses: no "got any number at all?", and not the at-home setup card
    assert card == [(user.id, {"no_anchors": True})]
    assert sequence == []
    db.expire_all()
    assert (db.get(User, user.id).program or {}).get("days")     # the week exists; it is just not recited now


def test_food_only_people_get_one_bubble_with_one_question(db, sms_capture, card, sequence, monkeypatch):
    import onboarding_agent as oa
    monkeypatch.setattr(oa, "_is_nutrition_only", lambda u: True)
    monkeypatch.setattr(oa, "_determine_coaching_branch", lambda u: "nutrition_only")
    user = _ready(db)
    _close(user)
    b = _bodies(sms_capture)
    assert len(b) == 1 and b[0].count("?") == 1 and "cal and" in b[0]


def test_switched_off_it_is_todays_close(db, sms_capture, card, sequence, monkeypatch):
    monkeypatch.setattr(config, "WEEK_ONE_CLOSE_ENABLED", False)
    user = _ready(db)
    _close(user)
    assert _bodies(sms_capture)[0].startswith("Ok so far this is what I have")


def test_only_for_the_people_the_one_loop_is_on_for(db, sms_capture, card, sequence, monkeypatch):
    import week_one
    since = datetime(2026, 12, 5, 2, 50, 1)
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_SINCE", since)
    old = _ready(db, created_at=since - timedelta(days=2))
    new = _ready(db, created_at=since + timedelta(minutes=3))
    assert week_one.enabled_for(new) and not week_one.enabled_for(old)
    new.onboarding_step = 3
    assert week_one.enabled_for(new)                     # the close runs as setup ends; the step must not matter
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_ENABLED", False)
    assert not week_one.enabled_for(new)


def test_a_reaction_without_a_full_stop_does_not_run_into_the_numbers(db, sms_capture, card, sequence):
    user = _ready(db, cooking_situation=None)
    _close(user, early=True, reaction="ur workout's coming right after this")
    assert _bodies(sms_capture)[0].startswith("ur workout's coming right after this. ")


def test_a_food_only_person_who_asked_for_a_workout_still_gets_it(db, sms_capture, card, sequence, monkeypatch):
    import onboarding_agent as oa
    monkeypatch.setattr(oa, "_is_nutrition_only", lambda u: True)
    user = _ready(db)
    _close(user, early=True, reaction="ur workout's coming.")
    assert card == [(user.id, {"no_anchors": True})] and len(_bodies(sms_capture)) == 1


def test_the_coach_is_told_the_week_was_never_shown_after_an_owed_workout(db, sms_capture, card, sequence):
    from models import User
    from workouts.program import program_context
    user = _ready(db, cooking_situation=None)
    _close(user, early=True)
    db.expire_all()
    row = db.get(User, user.id)
    assert (row.program or {}).get("ask") == "later"
    block = program_context(row)
    assert "have NOT been shown this week" in block and "u asked 'those days work" not in block


def test_the_coach_is_told_the_question_was_about_the_time(db, sms_capture, card, sequence):
    from models import User
    from workouts.program import program_context
    user = _ready(db, workout_time="08:00", wake_time="09:30")
    _close(user)
    db.expire_all()
    block = program_context(db.get(User, user.id))
    assert "whether the session TIME works" in block and "u asked 'those days work" not in block


@pytest.mark.parametrize("text", ["list", "yeah send the list", "send me the exercises"])
def test_the_list_offer_stands_after_they_said_yes(db, sms_capture, card, sequence, monkeypatch, text):
    import week_one
    from workouts.program import handle_days_reply
    user = _ready(db)
    monkeypatch.setattr(week_one, "_channel", lambda uid: "sms")
    _close(user)
    assert (handle_days_reply(user.id, "Yes") or "").startswith("Locked in.")
    line = handle_days_reply(user.id, text)
    assert line and "push = bench press" in line


def test_a_grocery_list_weeks_later_is_not_the_exercise_list(db, sms_capture, card, sequence, monkeypatch):
    import week_one
    from models import User
    from workouts.program import handle_days_reply
    user = _ready(db)
    monkeypatch.setattr(week_one, "_channel", lambda uid: "sms")
    _close(user)
    db.expire_all()
    row = db.get(User, user.id)
    row.onboarding_completed_at = row.onboarding_completed_at - timedelta(days=10)
    db.commit()
    assert handle_days_reply(user.id, "can u make me a grocery list") is None


def test_after_a_reaction_bare_numbers_are_introduced(db, sms_capture, card, sequence):
    user = _ready(db, reported_intake=0)                      # asked, no idea: no ramp, so the sentence starts with a number
    _close(user, reaction="get that thumb looked at first.")
    b0 = _bodies(sms_capture)[0]
    assert b0.startswith("get that thumb looked at first. Your numbers: ") and "cal and" in b0
