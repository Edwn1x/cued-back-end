"""Day one is for watching: the close asks to see a normal day of eating and gives no number (day_one.py).

What the founder does by hand. Right after code's close told a new person "2850 cal and 125g protein a day to start",
he sent, five times in nine days: "For today I just want you to send me pics of all the food you eat, snacks and
drinks included. I want to get a basic understanding of what a day of eating looks like for you."
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.tier1.test_week_one_close import _ready, _close, _bodies


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    for name, value in (("WEEK_ONE_CLOSE_ENABLED", True), ("INTAKE_IN_LOOP_ENABLED", True),
                        ("INTAKE_IN_LOOP_USER_IDS", frozenset()), ("INTAKE_IN_LOOP_SINCE", None),
                        ("ONBOARDING_RUNDOWN_ENABLED", False), ("WATER_OFFER_ENABLED", False),
                        ("PHOTON_PROVISIONING_ENABLED", False), ("CARD_SETUP_ENABLED", True),
                        ("EPISODIC_ENABLED", False), ("DAY_ONE_OBSERVE_ENABLED", True)):
        monkeypatch.setattr(config, name, value, raising=False)


@pytest.fixture
def card(monkeypatch):
    import workouts.start as start
    import workouts.card_setup as cs
    monkeypatch.setattr(start, "start_workout_session", lambda uid, *a, **kw: {"surface": "card"})
    monkeypatch.setattr(cs, "run_onboarding_setup", lambda uid, **kw: "sent")


@pytest.fixture
def sequence(monkeypatch):
    import setup_sequence as ss
    monkeypatch.setattr(ss, "kickoff", lambda uid: None)


def _row(db, uid):
    from models import User
    db.expire_all()
    return db.get(User, uid)


def _at_noon(monkeypatch):
    import day_one
    monkeypatch.setattr(day_one, "close_line", lambda user, now=None, targets=None: day_one.LINE)


def test_the_close_asks_for_a_day_of_eating_in_his_words_and_gives_no_number(db, sms_capture, card, sequence, monkeypatch):
    import day_one
    _at_noon(monkeypatch)
    u = _ready(db)
    _close(u, reaction="A comfortable 5k at 8:45 is a good base for a half")
    out = _bodies(sms_capture)
    assert out[0] == "A comfortable 5k at 8:45 is a good base for a half. " + day_one.LINE
    assert "cal and" not in out[0] and "protein" not in out[0] and "we adjust in a few weeks" not in out[0]
    assert out[1].startswith("week one:")                                   # their week still goes
    assert day_one.is_open(_row(db, u.id))


def test_a_close_late_at_night_asks_for_tomorrow():
    import day_one
    from types import SimpleNamespace
    u = SimpleNamespace(user_timezone="America/Los_Angeles")
    assert day_one.close_line(u, datetime(2026, 12, 13, 20, 0)) == day_one.LINE                 # noon Pacific
    assert day_one.close_line(u, datetime(2026, 12, 14, 6, 30)) == day_one.LINE_TOMORROW        # 10:30 pm Pacific


def test_while_watching_nothing_puts_a_target_beside_a_total(db, sms_capture, card, sequence, monkeypatch):
    import day_one
    import day_recap
    import heartbeat
    import off_plan
    from agent_loop import build_loop_context
    from models import Meal
    _at_noon(monkeypatch)
    monkeypatch.setattr(config, "OFF_PLAN_FLOORS_ENABLED", True)
    u = _ready(db)
    _close(u)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(Meal(user_id=u.id, description="eggs and home fries", calories=945, protein_g=45, eaten_at=now, logged_at=now, source="photo"))
    db.commit()
    u = _row(db, u.id)
    ctx = build_loop_context(u, db)
    assert "## DAY ONE IS FOR WATCHING" in ctx and "they have not heard it" in ctx and "1 item logged so far, the first day still going" in ctx
    assert "calories: 945" in ctx and "remaining vs target" not in ctx
    assert heartbeat._daily_briefing_parts(u, db)["nutrition"]["tgt"] == ""
    # The day the meal is in, said outright: in the small hours a recap "right now" is about yesterday
    # (day_recap.day_bounds), and a meal logged at the real clock would not be in it.
    totals = day_recap.facts(db, u, bounds=(now - timedelta(hours=1), now + timedelta(hours=1)))["totals"]
    assert "945 cal" in totals and "have not been shared yet" in totals and "to target" not in totals
    assert off_plan.facts(u, db) is None


def test_once_both_numbers_have_been_said_everything_reads_targets_again(db, sms_capture, card, sequence, monkeypatch):
    import day_one
    from agent_loop import build_loop_context
    from models import Meal, Message
    _at_noon(monkeypatch)
    u = _ready(db)
    _close(u)
    u = _row(db, u.id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    db.add(Meal(user_id=u.id, description="lunch", calories=700, protein_g=40, eaten_at=now, logged_at=now, source="text"))
    db.add(Message(user_id=u.id, direction="out", message_type="freeform", created_at=now,
                   body=f"You're at 700 cal and 40g protein so far."))
    db.commit()
    assert day_one.is_open(_row(db, u.id)) and "DAY ONE IS FOR WATCHING" in build_loop_context(_row(db, u.id), db)
    said = (f"From what you ate yesterday, I'd start you at {u.calorie_target:,} cal and {u.protein_target}g protein a day. "
            "We adjust from there.")
    db.add(Message(user_id=u.id, direction="out", message_type="heartbeat", body=said, created_at=now + timedelta(seconds=5)))
    db.commit()
    ctx = build_loop_context(_row(db, u.id), db)                              # the context build is what notices
    assert "DAY ONE IS FOR WATCHING" not in ctx and "remaining vs target" in ctx
    assert not day_one.is_open(_row(db, u.id))


def test_once_a_full_day_is_in_the_coach_is_told_to_share_the_numbers_now(db, sms_capture, card, sequence, monkeypatch):
    import day_one
    from agent_loop import build_loop_context
    from models import Meal
    from timefmt import local_day_bounds
    _at_noon(monkeypatch)
    u = _ready(db, onboarding_step=3, calorie_target=2300, protein_target=164)
    day_one.start(u.id, now=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=2))
    u = _row(db, u.id)
    start_today, _ = local_day_bounds(u)
    for hrs, cal, pro in ((14, 630, 54), (9, 560, 34), (4, 880, 60)):
        at = start_today - timedelta(hours=hrs)
        db.add(Meal(user_id=u.id, description="a meal", calories=cal, protein_g=pro, eaten_at=at, logged_at=at, source="photo"))
    db.commit()
    ctx = build_loop_context(_row(db, u.id), db)
    assert "## YOU HAVE SEEN A DAY OF THEIR EATING: SHARE THEIR NUMBERS NOW" in ctx and "DAY ONE IS FOR WATCHING" not in ctx
    assert "2,070 cal and 148g protein logged" in ctx and "2,300 cal and 164g protein a day" in ctx
    assert "remaining vs target" not in ctx                                                      # still unshared


def test_someone_who_asked_for_food_to_be_left_out_is_not_asked_for_a_day_of_it(db, sms_capture, card, sequence, monkeypatch):
    import coaching_scope
    import day_one
    monkeypatch.setattr(config, "FOCUS_HONOURED_ENABLED", True)
    u = _ready(db)
    coaching_scope.set_scope(u.id, "food", False, "im just here to track my workouts")
    _close(_row(db, u.id))
    out = _bodies(sms_capture)
    assert len(out) == 1 and out[0].startswith("week one:")
    assert not day_one.is_open(_row(db, u.id))


def test_switched_off_the_close_gives_the_numbers_as_before(db, sms_capture, card, sequence, monkeypatch):
    import day_one
    monkeypatch.setattr(config, "DAY_ONE_OBSERVE_ENABLED", False)
    u = _ready(db)
    _close(u)
    assert "protein a day" in _bodies(sms_capture)[0] and not day_one.is_open(_row(db, u.id))


def _seen_day(db, u, meals):
    from models import Meal
    from timefmt import local_day_bounds
    start_today, _ = local_day_bounds(u)
    for hrs, cal, pro in meals:
        at = start_today - timedelta(hours=hrs)
        db.add(Meal(user_id=u.id, description="a meal", calories=cal, protein_g=pro, eaten_at=at, logged_at=at, source="photo"))
    db.commit()


def test_a_formula_far_above_the_day_seen_starts_from_that_day(db, sms_capture, card, sequence, monkeypatch):
    """Live 2026-12-15 (user 115): "Yesterday came to 2,020 cal and 186g protein. From that, I'd start you at 3,500"."""
    import day_one
    from agent_loop import build_loop_context
    _at_noon(monkeypatch)
    u = _ready(db, onboarding_step=3, calorie_target=3500, protein_target=143, goal="muscle_building")
    day_one.start(u.id, now=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=2))
    u = _row(db, u.id)
    _seen_day(db, u, ((14, 545, 55), (9, 1210, 85), (4, 265, 46)))          # 2,020 cal, 186g
    ctx = build_loop_context(_row(db, u.id), db)
    assert "2,020 cal and 186g protein logged" in ctx
    assert "current_intake=2020" in ctx and "about 2,400 cal" in ctx
    assert "too far to start from" in ctx


def test_a_cut_is_never_stepped_up_from_the_day_seen(db, sms_capture, card, sequence, monkeypatch):
    import day_one
    from agent_loop import build_loop_context
    _at_noon(monkeypatch)
    u = _ready(db, onboarding_step=3, calorie_target=1900, protein_target=125, goal="fat_loss")
    day_one.start(u.id, now=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=2))
    u = _row(db, u.id)
    _seen_day(db, u, ((14, 400, 20), (9, 500, 25), (4, 300, 10)))           # 1,200 cal
    ctx = build_loop_context(_row(db, u.id), db)
    assert "SHARE THEIR NUMBERS NOW" in ctx and "current_intake=" not in ctx
