"""How much they eat: still asked, never a limiter, and answered by the log too (intake_from_logs.py).

Founder, 2026-12-10: "do we really need to keep asking the 'do you know how many cals you normally eat?' i feel like
no one has known and we can find a better approach for this that isnt blocking the complete set up thing".
Then, on a first version that dropped the question: "wait no i feel like we should still ask it but it shouldnt be a
limiter. we also need to use the polls more".

  - setup does not wait for it
  - about a day into coaching it goes out once as a one-tap poll; the tap is stored by code
  - after three full days logged the coach sees their real average beside the target
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _day(db, user, days_ago, meals):
    """meals: [(hour offset into the day, calories, protein)]."""
    from models import Meal
    from timefmt import local_day_bounds
    start, _ = local_day_bounds(user)
    for hour, cal, pro in meals:
        at = start - timedelta(days=days_ago) + timedelta(hours=hour)
        db.add(Meal(user_id=user.id, description="meal", calories=cal, protein_g=pro, eaten_at=at, logged_at=at, source="text"))
    db.commit()


FULL = [(8, 400, 25), (13, 600, 35), (19, 700, 40)]          # 1,700 cal, 100g protein


def test_setup_no_longer_waits_on_the_question_only_with_the_switch(db, monkeypatch):
    import onboarding_agent as oa
    u = make_user(db, onboarding_step=2, reported_intake=None)
    monkeypatch.setattr(config, "INTAKE_FROM_LOGS_ENABLED", False)
    assert "current_intake" in [f[0] for f in oa._get_missing_fields(u)]
    monkeypatch.setattr(config, "INTAKE_FROM_LOGS_ENABLED", True)
    assert "current_intake" not in [f[0] for f in oa._get_missing_fields(u)]


def test_three_full_days_give_their_real_average_and_today_is_left_out(db, monkeypatch):
    import intake_from_logs as il
    from models import get_session, User
    monkeypatch.setattr(config, "INTAKE_FROM_LOGS_ENABLED", True)
    u = make_user(db, onboarding_step=3, calorie_target=2450, protein_target=125, reported_intake=None,
                  user_timezone="America/Los_Angeles")
    for d in (1, 2, 3):
        _day(db, u, d, FULL)
    _day(db, u, 0, [(1, 3000, 10)])                                # today is not over: never part of the average
    s = get_session()
    try:
        user = s.get(User, u.id)
        assert il.observed(user, s) == {"days": 3, "calories": 1700, "protein": 100}
        line = il.fact_line(user, s)
    finally:
        s.close()
    assert "3 full days" in line and "averaging 1,700 cal and 100g protein" in line and "they were never asked" in line
    assert "Their target is 2,450, 750 above that" in line and "set_targets (current_intake)" in line


def test_a_day_with_one_snack_is_not_what_they_eat(db, monkeypatch):
    """Otherwise someone who logs only dinner reads as eating 600 a day."""
    import intake_from_logs as il
    from models import get_session, User
    monkeypatch.setattr(config, "INTAKE_FROM_LOGS_ENABLED", True)
    u = make_user(db, onboarding_step=3, calorie_target=2200, reported_intake=None, user_timezone="America/Los_Angeles")
    _day(db, u, 1, FULL)
    _day(db, u, 2, FULL)
    _day(db, u, 3, [(19, 600, 30)])                                # one meal
    _day(db, u, 4, [(12, 300, 10), (12.5, 200, 5), (13, 100, 2)])  # three items, one sitting
    s = get_session()
    try:
        user = s.get(User, u.id)
        assert il.observed(user, s) is None                        # only two full days
        line = il.fact_line(user, s)
    finally:
        s.close()
    assert "nobody knows yet how much they eat" in line and "a starting number" in line


def test_a_close_target_is_said_to_be_close_and_a_stated_number_wins(db, monkeypatch):
    import intake_from_logs as il
    from models import get_session, User
    monkeypatch.setattr(config, "INTAKE_FROM_LOGS_ENABLED", True)
    u = make_user(db, onboarding_step=3, calorie_target=1800, reported_intake=None, user_timezone="America/Los_Angeles")
    told = make_user(db, onboarding_step=3, calorie_target=2400, reported_intake=2000, user_timezone="America/Los_Angeles")
    for d in (1, 2, 3):
        _day(db, u, d, FULL)
        _day(db, told, d, FULL)
    s = get_session()
    try:
        assert "Their target of 1,800 is close to it" in il.fact_line(s.get(User, u.id), s)
        assert il.fact_line(s.get(User, told.id), s) is None       # they said what they eat: that line is already shown
    finally:
        s.close()


def test_switch_off_nothing_is_added_and_the_line_reaches_the_coach_when_on(db, monkeypatch):
    import intake_from_logs as il
    from agent_loop import build_loop_context
    from models import get_session, User
    u = make_user(db, onboarding_step=3, calorie_target=2450, reported_intake=None, user_timezone="America/Los_Angeles")
    for d in (1, 2, 3):
        _day(db, u, d, FULL)
    s = get_session()
    try:
        monkeypatch.setattr(config, "INTAKE_FROM_LOGS_ENABLED", False)
        assert il.fact_line(s.get(User, u.id), s) is None
        assert "from their own log" not in build_loop_context(s.get(User, u.id), s)
        monkeypatch.setattr(config, "INTAKE_FROM_LOGS_ENABLED", True)
        assert "from their own log: 3 full days" in build_loop_context(s.get(User, u.id), s)
    finally:
        s.close()


# ── still asked, as a one-tap poll, after setup ──────────────────────────────

@pytest.fixture
def polls_on(monkeypatch):
    import polls
    import sms
    for f in ("INTAKE_FROM_LOGS_ENABLED", "SEND_POLL_TOOL_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SEND_POLL_USER_IDS", frozenset())
    monkeypatch.setattr(sms, "_resolve_channel", lambda user_id: "imessage")
    sent = []

    def fake_send(user_id, title, options, *, topic=None, source="coach"):
        from models import Message, get_session
        s = get_session()
        try:
            s.add(Message(user_id=user_id, direction="out", message_type="poll", provider_sid=f"poll-{len(sent) + 1}",
                          body=polls.poll_row_body(title, list(options), topic), created_at=_now()))
            s.commit()
        finally:
            s.close()
        sent.append((user_id, title, list(options), topic, source))
        return "ok: poll sent"
    monkeypatch.setattr(polls, "send_poll_to_user", fake_send)
    return sent


def _done(db, hours_ago, **over):
    kw = dict(onboarding_step=3, reported_intake=None, calorie_target=2200, user_timezone="America/Los_Angeles",
              preferred_channel="imessage", onboarding_completed_at=_now() - timedelta(hours=hours_ago))
    kw.update(over)
    return make_user(db, **kw)


def test_the_ask_goes_out_once_as_a_poll_about_a_day_in(db, polls_on):
    import intake_from_logs as il
    from models import get_session, User
    fresh, day_in, told = _done(db, 2), _done(db, 26), _done(db, 26, reported_intake=2000)
    s = get_session()
    try:
        assert not il.ask_due(s, s.get(User, fresh.id))                    # not in the minutes after setup closes
        assert not il.ask_due(s, s.get(User, told.id))                     # they already said
        assert il.ask_due(s, s.get(User, day_in.id))
        assert il.send_ask(day_in.id)
        s.expire_all()
        assert il.asked(s, s.get(User, day_in.id)) and not il.ask_due(s, s.get(User, day_in.id))    # once
    finally:
        s.close()
    (uid, title, options, topic, source) = polls_on[0]
    assert title == "About how much do you eat on a normal day?" and topic == il.ASK_TOPIC and source == "setup"
    assert options == ["Under 1,500 cal", "1,500 to 2,000", "Over 2,000", "No idea, help me figure it out"]
    assert len(options) <= 4 and all(len(o) <= 40 for o in options)


def test_it_is_the_setup_sequences_last_step_and_nothing_waits_on_it(db, polls_on, monkeypatch):
    import setup_sequence
    from models import get_session, User
    u = _done(db, 26)
    s = get_session()
    try:
        monkeypatch.setattr(setup_sequence, "_intake_due", lambda session, user, now: True)
        assert "intake" in setup_sequence.next_step.__doc__
    finally:
        s.close()
    assert setup_sequence.run_step(u.id, "intake", trigger="test") == "intake:poll" and polls_on


@pytest.mark.parametrize("option,stored", [("Under 1,500 cal", 1300), ("1,500 to 2,000", 1750), ("Over 2,000", 2300),
                                           ("No idea, help me figure it out", 0), ("2,000–2,500", 2250)])
def test_a_tap_is_stored_by_code_as_their_answer(db, polls_on, option, stored):
    import intake_from_logs as il
    from models import get_session, User
    u = _done(db, 26)
    il.send_ask(u.id)
    s = get_session()
    try:
        assert il.on_vote(s, s.get(User, u.id), {"poll_id": "poll-1", "option": option, "selected": True}) == stored
        s.expire_all()
        assert s.get(User, u.id).reported_intake == stored
        assert not il.ask_due(s, s.get(User, u.id))                        # answered, "No idea" included: never re-asked
    finally:
        s.close()


def test_a_vote_on_another_poll_or_an_untap_changes_nothing(db, polls_on):
    import intake_from_logs as il
    import polls
    from models import get_session, User
    u = _done(db, 26)
    polls.send_poll_to_user(u.id, "What time tonight?", ["6pm", "7pm"], topic="gym time")
    s = get_session()
    try:
        assert il.on_vote(s, s.get(User, u.id), {"poll_id": "poll-1", "option": "7pm", "selected": True}) is None
        il.send_ask(u.id)
        assert il.on_vote(s, s.get(User, u.id), {"poll_id": "poll-2", "option": "Over 2,000", "selected": False}) is None
        s.expire_all()
        assert s.get(User, u.id).reported_intake is None
    finally:
        s.close()


def test_the_coach_is_told_who_asks_and_never_to_re_ask(db, polls_on, monkeypatch):
    import intake_from_logs as il
    import sms
    from models import get_session, User
    u = _done(db, 2)
    s = get_session()
    try:
        assert "A one-tap poll asking it goes out on its own about a day in: do not ask it yourself" in il.fact_line(s.get(User, u.id), s)
        il.send_ask(u.id)
        s.expire_all()
        assert "A poll asking it is in their thread right now" in il.fact_line(s.get(User, u.id), s)
        il.on_vote(s, s.get(User, u.id), {"poll_id": "poll-1", "option": "No idea, help me figure it out", "selected": True})
        s.expire_all()
        line = il.fact_line(s.get(User, u.id), s)
        assert "said they have no idea and want help figuring it out: do not ask again" in line and "a few full days logged" in line
        monkeypatch.setattr(sms, "_resolve_channel", lambda user_id: "sms")           # a phone that cannot take a poll
        other = _done(db, 2, preferred_channel="sms")
        line = il.fact_line(s.get(User, other.id), s)
        assert "ask once in a few words" in line and "nothing waits on the answer" in line
        assert not il.ask_due(s, s.get(User, other.id), _now() + timedelta(days=2))
    finally:
        s.close()


def test_no_tap_is_saved_as_not_answered_once_the_poll_has_aged_out(db, polls_on):
    """Founder, 2026-12-11: "just save it as not answered, its similiar enough to the coaching being told they have
    no idea but just without them explicitly saying that"."""
    import intake_from_logs as il
    from models import get_session, User
    u = _done(db, 26)
    il.send_ask(u.id)
    s = get_session()
    try:
        user = s.get(User, u.id)
        assert not il.unanswered(s, user) and not il.settle_unanswered(s, user)            # still open: nothing saved yet
        later = _now() + timedelta(hours=config.POLL_LIFETIME_HOURS, minutes=1)
        assert il.unanswered(s, user, later)
        assert not il.ask_due(s, user, later)                                              # the sweep's check saves it
        s.expire_all()
        user = s.get(User, u.id)
        assert user.features_introduced["intake_ask"] == "not_answered" and user.reported_intake is None
        line = il.fact_line(user, s)
        assert "did not answer. Treat that like not knowing: do not ask again" in line
        assert not il.ask_due(s, user, later + timedelta(days=3))                          # never sent a second time
    finally:
        s.close()
    assert len(polls_on) == 1


def test_a_tap_after_it_was_saved_as_not_answered_still_counts(db, polls_on):
    import intake_from_logs as il
    from models import get_session, User
    u = _done(db, 26)
    il.send_ask(u.id)
    s = get_session()
    try:
        il.settle_unanswered(s, s.get(User, u.id), _now() + timedelta(hours=9))
        assert il.on_vote(s, s.get(User, u.id), {"poll_id": "poll-1", "option": "1,500 to 2,000", "selected": True}) == 1750
        s.expire_all()
        assert s.get(User, u.id).reported_intake == 1750 and not il.unanswered(s, s.get(User, u.id))
    finally:
        s.close()


# ── the log already answering it (2026-12-14, user 133: the poll went out after a whole day of food photos) ──

def test_no_poll_once_a_full_day_is_logged_and_the_coach_is_told_not_to_ask(db, polls_on):
    import intake_from_logs as il
    from models import get_session, User
    logged, thin = _done(db, 26), _done(db, 26)
    _day(db, logged, 1, FULL)
    _day(db, thin, 1, [(13, 500, 20)])                       # one snack is not a day of eating
    s = get_session()
    try:
        assert not il.ask_due(s, s.get(User, logged.id))
        assert il.ask_due(s, s.get(User, thin.id))
        line = il.fact_line(s.get(User, logged.id), s)
        assert "their log will answer it" in line and "do not ask" in line
    finally:
        s.close()
    assert polls_on == []


def test_a_full_day_today_counts_too(db, polls_on):
    import intake_from_logs as il
    from models import get_session, User
    u = _done(db, 26)
    _day(db, u, 0, FULL)                                     # a whole day sent on the day itself (user 133)
    s = get_session()
    try:
        assert il._full_days(s, s.get(User, u.id), _now() - timedelta(days=il.LOOKBACK_DAYS)) == 1
        assert not il.ask_due(s, s.get(User, u.id))
    finally:
        s.close()


def test_no_poll_while_day_one_is_open(db, polls_on, monkeypatch):
    import day_one
    import intake_from_logs as il
    from models import get_session, User
    monkeypatch.setattr(config, "DAY_ONE_OBSERVE_ENABLED", True)
    u = _done(db, 26, features_introduced={"day_one": {"at": (_now() - timedelta(hours=26)).isoformat(), "told_at": None}})
    s = get_session()
    try:
        assert day_one.is_open(s.get(User, u.id))
        assert not il.ask_due(s, s.get(User, u.id))
    finally:
        s.close()
