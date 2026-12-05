"""The first conversation is about their goal (build plan step 3.1).

Founder, 2026-12-04: "we also want clear goals for each person, so that should be something
established and talked well through early on." And from prod the same day: of 25 people since
Oct 15 who texted at least twice and never finished setup, most still had about five things
unknown (what they eat, sleep, cooking, injuries, steps). Setup asked for too much before it
gave anything.

For the people the one loop is on for, with GOAL_FIRST_ENABLED:

  - the first text asks what they are going for (one question, using what the form said)
  - the coach works out the date (goal_dates), says the reasoning, and puts the goal on file
    with a one-month milestone and a small week one (set_goal)
  - then it asks only what week one needs: height and weight, days and time, what they train
    with, anything that hurts. Steps, sleep, cooking, what they eat now, diet, apps: later.
  - setup is done when the goal is on file and week one's needs are in. The numbers start from
    what is known and the week-one close goes out, in the same turn when nothing else is open.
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


def _names(user, **kw):
    import onboarding_agent as oa
    return [f[0] for f in oa._get_missing_fields(user, **kw)]


def _said(db, user, text):
    from models import Message
    db.add(Message(user_id=user.id, direction="in", body=text, message_type="freeform",
                   created_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=30)))
    db.commit()


def _set_goal(db, user, words="bench 225 and actually look like i lift"):
    import goals
    _said(db, user, f"honestly i wanna {words}")
    r = goals.set_goal(user.id, destination=words, by_date=(date.today() + timedelta(days=150)).isoformat(),
                       by_label="end of spring semester", week_target="2 sessions", week_sessions=2, their_words=words)
    assert r["ok"], r
    db.expire_all()
    from models import User
    return db.get(User, user.id)


# ── who, and what setup still needs ───────────────────────────────────────────

def test_only_what_week_one_needs_is_asked_for_and_the_goal_comes_first(db):
    user = _new(db)
    names = _names(user)
    assert names[0] == "goal_talk"
    assert set(names) == {"goal_talk", "equipment", "height_weight", "workout_days", "workout_time", "injuries",
                          "current_intake"}
    assert not set(names) & set(LATER)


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

def test_the_first_text_asks_what_they_are_going_for(db, sms_capture):
    import onboarding_agent as oa
    user = _new(db, onboarding_step=0)
    assert oa.send_onboarding_hook(user.id) is True
    text = sms_capture[0][1]
    assert text.startswith("hey Jordan, it's cued. ur in.") and "building muscle" in text
    assert text.count("?") == 1 and "how's ur day going" not in text and "quick setup" not in text


def test_with_no_goal_on_the_form_it_still_asks_one_thing(db, sms_capture):
    import onboarding_agent as oa
    user = _new(db, onboarding_step=0, goal=None)
    oa.send_onboarding_hook(user.id)
    text = sms_capture[0][1]
    assert text.count("?") == 1 and "going for" in text and "None" not in text


def test_everyone_else_gets_todays_first_text(db, sms_capture, monkeypatch):
    import onboarding_agent as oa
    monkeypatch.setattr(config, "GOAL_FIRST_ENABLED", False)
    user = _new(db, onboarding_step=0)
    oa.send_onboarding_hook(user.id)
    assert "how's ur day going" in sms_capture[0][1]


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
    for gone in ("u cooking most nights", "Sleep: ONE ask", "a few texts to get to know them"):
        assert gone not in block
    # steps, sleep and cooking are named as things NOT to ask for now
    assert "learned later" in block.lower()


def test_once_the_goal_is_on_file_the_block_says_so(db):
    user = _new(db, onboarding_step=2)
    user = _set_goal(db, user)
    block = _block(db, user)
    assert "goal is on file" in block.lower() and "what they want out of this" not in block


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
    assert "cal and" in b[1] and b[2].replace(" - ", " · ").startswith("week one: mon ")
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
    assert "this week the target is 2 of those." in week and week.count("?") == 1
