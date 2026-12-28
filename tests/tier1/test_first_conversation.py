"""The first conversation is about their goal (build plan step 3.1).

Founder, 2026-12-04: "we also want clear goals for each person, so that should be something
established and talked well through early on." And from prod the same day: of 25 people since
Oct 15 who texted at least twice and never finished setup, most still had about five things
unknown (what they eat, sleep, cooking, injuries, steps). Setup asked for too much before it
gave anything.

For the people the one loop is on for, with GOAL_FIRST_ENABLED:

  - the first text asks what they are going for (one question, using what the form said)
  - the coach works out the date (goal_dates) and says the reasoning
  - it asks them to walk through a normal day, then reasons about what to start with: food,
    movement, sleep or training. Not training by default (founder, 2026-12-04: "not everything
    should be about getting them into the gym right away ... perhaps even just going through a
    regular day/s or week with them")
  - the goal goes on file with that start, a one-month milestone and a small week one (set_goal)
  - then it asks only what that start needs. A training start needs days, time, what they train
    with and anything that hurts; a food start needs roughly what they eat now; sleep or movement
    needs nothing more.
  - setup is done when the goal is on file and those are in. The close fits the start: a week of
    sessions only when training is part of it.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

LATER = ("activity_level", "avg_steps", "cooking_situation", "diet", "wake_sleep", "existing_tools")


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    for name, value in (("GOAL_FIRST_ENABLED", True), ("GOAL_RECORD_ENABLED", True), ("INTAKE_IN_LOOP_ENABLED", True),
                        ("INTAKE_IN_LOOP_USER_IDS", frozenset()), ("INTAKE_IN_LOOP_SINCE", None),
                        ("WEEK_ONE_CLOSE_ENABLED", True), ("SINGLE_AGENT_LOOP_ENABLED", True),
                        ("ONBOARDING_RUNDOWN_ENABLED", False), ("WATER_OFFER_ENABLED", False),
                        ("PHOTON_PROVISIONING_ENABLED", False), ("EPISODIC_ENABLED", False)):
        monkeypatch.setattr(config, name, value)


def _new(db, **over):
    """Straight off the sign-up form: goal, experience, sex, age, what they do. Nothing else."""
    kw = dict(onboarding_step=1, name="Jordan", age=20, gender="male", goal="muscle_building", experience="intermediate",
              occupation="student at uc berkeley", occupation_kind="student", place_id="berkeley", school="uc berkeley",
              equipment=None, height_ft=None, height_in=None, weight_lbs=None, workout_days=None, workout_time=None,
              current_split=None, injuries=None, activity_level=None, avg_steps=None, cooking_situation=None,
              diet=None, wake_time=None, sleep_time=None, existing_tools=None, reported_intake=None,
              preferred_channel="sms", user_timezone="America/Los_Angeles")
    kw.update(over)
    return make_user(db, **kw)


WEEK_ONE_KNOWN = dict(onboarding_step=2, equipment="full_gym", height_ft=6, height_in=2, weight_lbs=165,
                      workout_days="mon,wed,fri", workout_time="18:00", injuries="none", reported_intake=2000)


def _out_types(db, user):
    from models import Message
    db.expire_all()
    return [m.message_type for m in db.query(Message).filter(Message.user_id == user.id, Message.direction == "out").order_by(Message.id)]


def _names(user, **kw):
    import onboarding_agent as oa
    return [f[0] for f in oa._get_missing_fields(user, **kw)]


def _said(db, user, text):
    from models import Message
    db.add(Message(user_id=user.id, direction="in", body=text, message_type="freeform",
                   created_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=30)))
    db.commit()


def _set_goal(db, user, words="bench 225 and actually look like i lift", focus=("training",), week="2 sessions", sessions=2):
    import goals
    _said(db, user, f"honestly i wanna {words}")
    r = goals.set_goal(user.id, destination=words, by_date=(date.today() + timedelta(days=150)).isoformat(),
                       by_label="end of spring semester", week_target=week, week_sessions=sessions, their_words=words,
                       focus=list(focus) if focus else None, approach="because")
    assert r["ok"], r
    db.expire_all()
    from models import User
    return db.get(User, user.id)


# ── who, and what setup still needs ───────────────────────────────────────────

def test_before_the_goal_only_the_goal_and_their_stats_are_open(db):
    """What else setup needs is not known until what they start with is chosen."""
    user = _new(db)
    assert _names(user) == ["goal_talk", "height_weight"]


@pytest.mark.parametrize("focus,want", [
    (("food",), {"height_weight", "current_intake"}),
    (("sleep",), {"height_weight"}),
    (("movement",), {"height_weight"}),
    (("training",), {"height_weight", "equipment", "workout_days", "workout_time", "injuries", "current_intake"}),
    (("food", "movement"), {"height_weight", "current_intake"}),
    (("sleep", "training"), {"height_weight", "equipment", "workout_days", "workout_time", "injuries", "current_intake"}),
])
def test_what_setup_still_needs_follows_what_they_start_with(db, focus, want):
    user = _new(db)
    user = _set_goal(db, user, focus=focus)
    assert set(_names(user)) == want and not set(_names(user)) & set(LATER)


def test_everything_else_is_still_read_when_they_mention_it(db):
    """Learned later is not ignored: the extractor's list still has all of it."""
    user = _new(db)
    assert set(LATER) <= set(_names(user, include_optional=True))


def test_with_the_goal_on_file_and_week_one_known_nothing_is_left(db):
    user = _new(db, **WEEK_ONE_KNOWN)
    assert _names(user) == ["goal_talk"]
    user = _set_goal(db, user)
    assert _names(user) == []


def test_the_numbers_come_out_of_what_is_known(db):
    """No steps, no activity level, no sleep, no intake: targets still compute."""
    from macro_calculator import calculate_targets
    user = _new(db, **WEEK_ONE_KNOWN)
    t = calculate_targets(user)
    assert 1800 < t["calories"] < 4000 and 90 < t["protein"] < 250


@pytest.mark.parametrize("off", ["GOAL_FIRST_ENABLED", "GOAL_RECORD_ENABLED", "INTAKE_IN_LOOP_ENABLED"])
def test_switched_off_it_is_todays_list(db, monkeypatch, off):
    import goal_first
    monkeypatch.setattr(config, off, False)
    user = _new(db)
    assert not goal_first.enabled_for(user)
    names = _names(user)
    assert "goal_talk" not in names and "avg_steps" in names and "wake_sleep" in names


def test_people_who_signed_up_before_the_switch_keep_todays_setup(db, monkeypatch):
    import goal_first
    since = datetime(2026, 12, 5, 2, 50, 1)
    monkeypatch.setattr(config, "INTAKE_IN_LOOP_SINCE", since)
    assert not goal_first.enabled_for(_new(db, created_at=since - timedelta(days=1)))
    assert goal_first.enabled_for(_new(db, created_at=since + timedelta(minutes=1)))


# ── the first text ────────────────────────────────────────────────────────────

def test_the_first_two_texts_are_a_hello_and_the_goal_question(db, sms_capture):
    """The founder's wording, 2026-12-04."""
    import onboarding_agent as oa
    user = _new(db, onboarding_step=0)
    assert oa.send_onboarding_hook(user.id) is True
    assert [b for _p, b in sms_capture] == [
        "Hey Jordan, it's your cued coach! \U0001F44B",
        "You put down building muscle on the form. To get a better understanding of your goals, what does that "
        "actually look like for you a few months from now?"]
    assert _out_types(db, user) == ["onboarding_hello", "onboarding"]
    assert oa._coach_turns(user.id) == 0                # the hello is not a setup turn


def test_with_no_goal_on_the_form_it_still_asks_one_thing(db, sms_capture):
    import onboarding_agent as oa
    user = _new(db, onboarding_step=0, goal=None)
    oa.send_onboarding_hook(user.id)
    hello, ask = [b for _p, b in sms_capture]
    assert hello.startswith("Hey Jordan, it's your cued coach!")
    assert ask.count("?") == 1 and "going for" in ask and "None" not in ask and "form" not in ask


def test_everyone_else_gets_todays_first_text(db, sms_capture, monkeypatch):
    import onboarding_agent as oa
    monkeypatch.setattr(config, "GOAL_FIRST_ENABLED", False)
    user = _new(db, onboarding_step=0)
    oa.send_onboarding_hook(user.id)
    assert "How's your day going" in sms_capture[0][1]


# ── what the coach is told on a setup turn ────────────────────────────────────

def _block(db, user, missing=None):
    import intake
    import onboarding_agent as oa
    missing = oa._get_missing_fields(user) if missing is None else missing
    intake.begin_turn(user.id, {"mode": "friend", "missing": missing, "card_missing": [], "user_row": user})
    try:
        return intake.context_block(user)
    finally:
        intake.end_turn(user.id)


def test_the_setup_block_is_about_the_goal_and_week_one(db):
    user = _new(db, onboarding_step=2)
    block = _block(db, user)
    assert "goal_dates" in block and "set_goal" in block
    assert "say the reasoning" in block.lower() or "reasoning out loud" in block.lower()
    assert "week one" in block.lower()
    assert "walk me through a normal day" in block and "NOT training by default" in block and "focus" in block
    for gone in ("u cooking most nights", "Sleep: ONE ask", "a few texts to get to know them"):
        assert gone not in block
    assert "learned later" in block.lower()


def test_once_the_goal_is_on_file_the_block_says_so(db):
    user = _new(db, onboarding_step=2)
    user = _set_goal(db, user)
    block = _block(db, user)
    assert "goal is on file" in block.lower() and "THE GOAL COMES FIRST" not in block


def test_the_goal_tools_are_on_a_setup_turn(db):
    import goals
    import intake
    user = _new(db, onboarding_step=2)
    tools = goals.tools() + [{"name": "set_targets"}, {"name": "log_meal"}]
    intake.begin_turn(user.id, {"mode": "friend", "missing": [], "card_missing": []})
    try:
        kept = [t["name"] for t in intake.filter_tools(user.id, tools)]
    finally:
        intake.end_turn(user.id)
    assert kept == ["goal_dates", "set_goal", "update_goal_milestones", "log_meal"]


# ── when setup closes ─────────────────────────────────────────────────────────

@pytest.fixture
def loop(monkeypatch):
    """The agent loop, replaced by a function the test supplies."""
    import agent_loop
    box = {"fn": lambda user, body: "ok", "calls": 0}

    def _run(user, combined_body, message_type, **kw):
        box["calls"] += 1
        return box["fn"](user, combined_body)
    monkeypatch.setattr(agent_loop, "run_agent_loop", _run)
    return box


def _turn(db, user, text, anthropic_stub):
    import intake
    from models import User
    anthropic_stub.reply_with(lambda kw: "{}")
    _said(db, user, text)
    db.expire_all()
    return intake.handle_turn(db.get(User, user.id), text, "freeform")


def _bodies(sms_capture):
    return [b for _p, b in sms_capture]


def test_setup_does_not_close_without_a_goal_even_when_everything_else_is_known(db, loop, sms_capture, anthropic_stub):
    from models import User
    user = _new(db, **WEEK_ONE_KNOWN)
    loop["fn"] = lambda u, body: "ok so what are u actually going for, a few months out?"
    assert _turn(db, user, "sup", anthropic_stub) is True
    db.expire_all()
    assert db.get(User, user.id).onboarding_step < 3 and loop["calls"] == 1


def test_setting_the_goal_with_nothing_else_open_closes_setup_in_the_same_turn(db, loop, sms_capture, anthropic_stub):
    from models import User
    user = _new(db, **WEEK_ONE_KNOWN)
    words = "bench 225 and actually look like i lift"

    def _coach(u, body):
        import goals
        r = goals.set_goal(u.id, destination=words, by_date=(date.today() + timedelta(days=150)).isoformat(),
                           by_label="end of spring semester", week_target="2 sessions", week_sessions=2, their_words=words)
        assert r["ok"], r
        return "locked: bench 225 by end of spring. this week is just 2 sessions."
    loop["fn"] = _coach
    sms_capture.clear()
    assert _turn(db, user, f"yeah {words}", anthropic_stub) is True
    b = _bodies(sms_capture)
    assert b[0] == "locked: bench 225 by end of spring. this week is just 2 sessions."     # nothing glued on
    assert "cal and" in b[1] and b[2].replace(" - ", " · ").startswith("Week one: mon ")
    assert sum(x.count("?") for x in b) == 1
    db.expire_all()
    row = db.get(User, user.id)
    assert row.onboarding_step == 3 and row.calorie_target


def test_setting_the_goal_with_something_still_open_keeps_going_and_asks_for_that(db, loop, sms_capture, anthropic_stub):
    from models import User
    user = _new(db, **{**WEEK_ONE_KNOWN, "injuries": None})
    words = "bench 225 and actually look like i lift"

    def _coach(u, body):
        import goals
        goals.set_goal(u.id, destination=words, by_date=(date.today() + timedelta(days=150)).isoformat(),
                       week_target="2 sessions", their_words=words)
        return "locked: bench 225 by end of spring."            # forgot to ask the next thing
    loop["fn"] = _coach
    sms_capture.clear()
    _turn(db, user, f"yeah {words}", anthropic_stub)
    b = _bodies(sms_capture)
    assert len(b) == 1 and b[0].startswith("locked: bench 225 by end of spring.")
    assert "anything that hurts" in b[0] and "want out of this" not in b[0]      # the backstop asks what is REALLY still open
    db.expire_all()
    assert db.get(User, user.id).onboarding_step < 3


def test_stating_a_goal_that_mentions_lifting_is_not_asking_for_a_workout(db, loop, sms_capture, anthropic_stub):
    """The loose check ("lift", "plan", "routine") would end setup on "i wanna look like i lift"."""
    from models import User
    user = _new(db, **WEEK_ONE_KNOWN)
    loop["fn"] = lambda u, body: "ok. fall's basically over so i'd aim at end of spring, may 14. that the right target?"
    _turn(db, user, "i wanna bench 225 and actually look like i lift", anthropic_stub)
    db.expire_all()
    assert db.get(User, user.id).onboarding_step < 3 and loop["calls"] == 1


def test_a_clear_request_for_a_workout_still_gets_one_first(db, loop, sms_capture, anthropic_stub, monkeypatch):
    import workouts.start as start
    from models import User
    started = []
    monkeypatch.setattr(start, "start_workout_session", lambda uid, *a, **kw: started.append(uid) or {"surface": "messages"})
    anthropic_stub.reply_with(lambda kw: "{}" if "Extract any fitness" in str(kw["messages"][0]["content"]) else "ok ur there.")
    user = _new(db, **WEEK_ONE_KNOWN)
    import intake
    _said(db, user, "im at the gym rn can i get a workout")
    db.expire_all()
    intake.handle_turn(db.get(User, user.id), "im at the gym rn can i get a workout", "freeform")
    db.expire_all()
    assert started == [user.id] and db.get(User, user.id).onboarding_step == 3 and loop["calls"] == 0


def test_what_they_eat_now_is_asked_so_the_first_number_lands_near_it(db):
    """Sim 2026-12-04: without it the close said "3950 cal a day to start" to someone eating 2000."""
    from macro_calculator import calculate_targets
    user = _new(db, **{**WEEK_ONE_KNOWN, "reported_intake": None, "workout_days": "mon,tue,wed,thu,fri,sat"})
    user = _set_goal(db, user)
    assert "current_intake" in _names(user)
    full = calculate_targets(user)["calories"]
    user.reported_intake = 2000
    ramped = calculate_targets(user)
    assert ramped["calories"] < full and ramped.get("ramp")


def test_the_week_says_how_many_of_its_days_are_this_weeks_target(db, sms_capture, anthropic_stub):
    """Sim 2026-12-04: a 6-day week right after "this week all u need is 3 sessions" → "Thought u said 3 this week?"."""
    import onboarding_agent as oa
    user = _new(db, **{**WEEK_ONE_KNOWN, "workout_days": "mon,tue,wed,thu,fri,sat"})
    user = _set_goal(db, user)                                   # week target: 2 sessions
    sms_capture.clear()
    assert oa._complete_onboarding(user, "ok") is True
    week = _bodies(sms_capture)[1]
    assert "This week the target is 2 of those." in week and week.count("?") == 1


# ── not the gym by default ────────────────────────────────────────────────────

def test_what_they_start_with_is_one_or_two_of_four_things(db):
    import goals
    user = _new(db)
    _said(db, user, "i wanna lose like 15 lbs")
    base = dict(destination="lose 15 lbs", by_date=(date.today() + timedelta(days=150)).isoformat(),
                week_target="swap one drink a day", their_words="lose like 15 lbs")
    assert "focus must be" in goals.set_goal(user.id, **base, focus=["gym"])["error"]
    assert "two at most" in goals.set_goal(user.id, **base, focus=["food", "sleep", "movement"])["error"]
    r = goals.set_goal(user.id, **base, focus=["food"], approach="the drinks are ~450 cal a day")
    assert r["ok"] and r["goal"]["focus"] == ["food"] and r["goal"]["approach"].startswith("the drinks")


def test_the_coach_is_told_the_first_change_is_not_about_training(db):
    import goals
    user = _new(db)
    user = _set_goal(db, user, words="lose like 15 lbs", focus=("food",), week="swap one drink a day", sessions=None)
    block = goals.context_block(user)
    assert "starting with: food" in block and "the first change is NOT about training" in block
    assert "If they train anyway, help when they bring it up" in block      # a lifter who starts with food still lifts
    lifter = _set_goal(db, _new(db), focus=("training",))
    assert "NOT about training" not in goals.context_block(lifter)


def test_a_food_start_closes_on_the_numbers_and_no_week_of_sessions(db, sms_capture):
    import onboarding_agent as oa
    from models import User
    user = _new(db, **WEEK_ONE_KNOWN)
    user = _set_goal(db, user, words="lose like 15 lbs", focus=("food",), week="swap one drink a day", sessions=None)
    sms_capture.clear()
    assert oa._complete_onboarding(user, "ok") is True
    b = _bodies(sms_capture)
    assert len(b) == 1 and "cal and" in b[0] and "week one:" not in b[0]
    db.expire_all()
    row = db.get(User, user.id)
    assert row.onboarding_step == 3 and row.calorie_target and not (row.program or {}).get("days")


def test_a_sleep_start_closes_without_reciting_anything(db, sms_capture):
    import onboarding_agent as oa
    from models import User
    user = _new(db, **WEEK_ONE_KNOWN)
    user = _set_goal(db, user, words="stop feeling dead all day", focus=("sleep",), week="phone down by 12:30", sessions=None)
    sms_capture.clear()
    assert oa._complete_onboarding(user, "ok") is True
    assert _bodies(sms_capture) == []
    db.expire_all()
    row = db.get(User, user.id)
    assert row.onboarding_step == 3 and row.calorie_target          # the numbers exist for when food comes up


def test_someone_not_training_yet_gets_no_gym_text(db):
    import gym_beats
    user = _set_goal(db, _new(db, **WEEK_ONE_KNOWN), words="lose like 15 lbs", focus=("food",), week="swap one drink", sessions=None)
    assert (gym_beats.audience_skip_reason(user, db) or "").startswith("goal_focus=food")
    lifter = _set_goal(db, _new(db, **WEEK_ONE_KNOWN), focus=("training",))
    assert not (gym_beats.audience_skip_reason(lifter, db) or "").startswith("goal_focus")
    nobody = _new(db, **WEEK_ONE_KNOWN)                               # no goal on file: as before
    assert not (gym_beats.audience_skip_reason(nobody, db) or "").startswith("goal_focus")


def test_a_food_start_set_this_turn_closes_with_the_coachs_line_and_the_numbers(db, loop, sms_capture, anthropic_stub):
    from models import User
    user = _new(db, **{**WEEK_ONE_KNOWN, "workout_days": None, "equipment": None, "injuries": None})
    words = "lose like 15 lbs"

    def _coach(u, body):
        import goals
        r = goals.set_goal(u.id, destination=words, by_date=(date.today() + timedelta(days=150)).isoformat(),
                           week_target="swap one drink a day for the zero version", their_words=words,
                           focus=["food"], approach="the drinks are ~450 cal a day")
        assert r["ok"], r
        return "ok so we start with the drinks, not the gym. this week just swap one a day for the zero version."
    loop["fn"] = _coach
    sms_capture.clear()
    assert _turn(db, user, f"i wanna {words}", anthropic_stub) is True
    b = _bodies(sms_capture)
    assert b[0].startswith("ok so we start with the drinks") and len(b) == 2 and "cal and" in b[1]
    assert all("week one:" not in x and "what days" not in x for x in b)      # no days, no gym, nothing glued on
    db.expire_all()
    assert db.get(User, user.id).onboarding_step == 3


def test_what_they_say_wins_over_the_forms_goal_for_the_numbers(db):
    """The form's tick is a starting guess: "building muscle" ticked, then "tbh i just wanna lose like
    15 lbs". The category the numbers are computed from follows what they said."""
    import goals
    from macro_calculator import calculate_targets
    from models import User
    user = _new(db, **{**WEEK_ONE_KNOWN, "reported_intake": None, "weight_lbs": 190, "height_ft": 5, "height_in": 7})
    bulk = calculate_targets(user)["calories"]
    _said(db, user, "tbh i just wanna lose like 15 lbs")
    base = dict(destination="lose like 15 lbs", by_date=(date.today() + timedelta(days=120)).isoformat(),
                week_target="swap one drink a day", their_words="lose like 15 lbs", focus=["food"])
    assert "goal_kind must be" in goals.set_goal(user.id, **base, goal_kind=["shredded"])["error"]
    assert goals.set_goal(user.id, **base, goal_kind=["fat_loss"])["ok"]
    db.expire_all()
    row = db.get(User, user.id)
    assert row.goal == "fat_loss" and calculate_targets(row)["calories"] < bulk
    assert goals.get(row)["kind_before"] == "muscle_building"


def test_the_day_walkthrough_question_is_not_a_repeat_of_the_date_question(db):
    """Sim 2026-12-04: the date question's lead-in said "usually sleep or food"; 26 seconds later the
    walkthrough question ("what u eat … when u crash") was stripped as a repeat of it."""
    import onboarding_agent as oa
    prev = ("i'd lose some fat while lifting and fix whatever's draining u, which is usually sleep or food. i'd aim at "
            "end of april, apr 30, that's 16 weeks, does that date work for u?")
    reply = "ok apr 30 it is. walk me through a normal day for u, wake up to sleep: what u eat, when u move, when u crash"
    user = _new(db, onboarding_step=2)
    absorbed = oa.Absorbed(user, {}, {}, None, prev, oa._get_missing_fields(user), "sure")
    from sms import send_sms
    send_sms(user.phone, prev, user_id=user.id, message_type="onboarding")          # sent seconds ago
    text, action = oa.shape_reply(absorbed, reply, mode="friend")
    assert action == "send" and text == reply
    assert oa.is_duplicate_question(reply, prev) is True                             # everyone else: the old guard
    assert oa.is_duplicate_question(reply, prev, topics=False) is False
    assert oa.is_duplicate_question(prev, prev, topics=False) is True                # the same words again is still a repeat


def test_no_training_gap_is_raised_for_someone_not_training_yet(db):
    """The heartbeat's "N days, no workout" signal is for people who committed to sessions."""
    import heartbeat
    from datetime import datetime as _dt, timezone as _tz
    week_ago = _dt.now(_tz.utc).replace(tzinfo=None) - timedelta(days=9)
    lifter = _set_goal(db, _new(db, **WEEK_ONE_KNOWN, created_at=week_ago), focus=("training",))
    assert heartbeat._training_gap_signal(lifter, db)                       # nine days in, nothing logged: a gap
    eater = _set_goal(db, _new(db, **WEEK_ONE_KNOWN, created_at=week_ago), words="lose like 15 lbs", focus=("food",),
                      week="swap one drink", sessions=None)
    assert heartbeat._training_gap_signal(eater, db) is None
