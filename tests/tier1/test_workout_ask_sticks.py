"""A workout asked for during setup is owed until it is sent.

Build simulation, 2026-12-04 (both setup flows): "im at the gym rn can i get a workout" →
"card's coming as soon as i know one thing: any injuries" → they answered → "ur card is coming
in just a few texts. u eating mostly at the dining hall or cooking?" and three more questions.
The card came five minutes and two more "can i just get the workout" later, to someone standing
in a gym.

close_state looked for the request only in the text being answered. The answer to the one
thing the card needed ("right shoulder feels weird") is not a request, so setup went back to
its list. Now a clear request in the last half hour still counts.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.tier1.test_berkeley_friend_onboarding import _is_extract, _new_signup
from tests.tier1.test_onboarding_restructure_1 import _bodies, _coach_said, reactions, _flags  # noqa: F401 (fixtures)

ASK = "im at the gym rn can i get a workout"
CARD_ASK = "ok ur there, that's the hard part. card's coming as soon as i know one thing: any injuries or anything that hurts?"
ANSWER = "right shoulder feels weird sometimes from volleyball"


@pytest.mark.parametrize("text", [
    ASK, "can i get a workout card?", "Okay so send me a workout card for leg day",
    "No I want to start now. I'm at rsf. Send me the workout card", "just send the workout",
    "im at the gym", "what should i do today", "i need a routine for today", "give me my card",
])
def test_a_clear_request(text):
    import onboarding_agent as oa
    assert oa.is_workout_request(text)


@pytest.mark.parametrize("text", [
    "i lift 4 days a week", "my routine is push pull legs", "went to the gym this morning",
    "i have a routine already", "i usually train at the rsf", ANSWER, "what's a good protein bar",
])
def test_talking_about_training_is_not_a_request(text):
    import onboarding_agent as oa
    assert not oa.is_workout_request(text)


def _they_said(db, user, text, minutes_ago=1):
    from models import Message
    at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=minutes_ago)
    db.add(Message(user_id=user.id, direction="in", body=text, message_type="freeform", created_at=at))
    db.commit()


def _at_the_gym(db, **over):
    """Stats and days known; injuries (card-critical) and the rest of the list unknown."""
    kw = dict(onboarding_step=2, name="Morgan", age=20, gender="female", height_ft=5, height_in=7, weight_lbs=145,
              workout_days="mon,tue,thu,fri", occupation="student", experience="beginner", equipment="full_gym")
    kw.update(over)
    return _new_signup(db, **kw)


def _answering(anthropic_stub, extracted='{"injuries": "right shoulder, from volleyball"}', reply="got it, volleyball is rough on shoulders."):
    anthropic_stub.reply_with(lambda kw: extracted if _is_extract(kw) else reply)


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(config, "ONBOARDING_RUNDOWN_ENABLED", False)


def test_the_answer_to_the_one_thing_the_card_needed_closes_setup(db, anthropic_stub, sms_capture, reactions, quiet):
    import onboarding_agent as oa
    from models import User
    user = _at_the_gym(db)
    _they_said(db, user, ASK)
    _coach_said(user, CARD_ASK)
    sms_capture.clear()
    _answering(anthropic_stub)
    assert oa.handle_onboarding_reply(user, ANSWER) is True
    db.expire_all()
    row = db.get(User, user.id)
    assert row.onboarding_step == 3 and "shoulder" in (row.injuries or "")
    assert any(b.startswith("ok so far this is what i have") for b in _bodies(sms_capture))


def test_without_a_request_setup_goes_on_as_before(db, anthropic_stub, sms_capture, reactions, quiet):
    import onboarding_agent as oa
    user = _at_the_gym(db)
    _coach_said(user, "any injuries or anything that hurts?")
    sms_capture.clear()
    _answering(anthropic_stub, reply="got it. u cooking most nights or is it dining hall")
    assert oa.handle_onboarding_reply(user, ANSWER) is False


def test_a_request_from_this_morning_is_not_still_owed(db, anthropic_stub, sms_capture, reactions, quiet):
    import onboarding_agent as oa
    user = _at_the_gym(db)
    _they_said(db, user, ASK, minutes_ago=config.ONBOARDING_WORKOUT_ASK_WINDOW_MIN + 5)
    _coach_said(user, CARD_ASK)
    sms_capture.clear()
    _answering(anthropic_stub, reply="got it. u cooking most nights or is it dining hall")
    assert oa.handle_onboarding_reply(user, ANSWER) is False


def test_while_the_card_still_needs_something_that_is_all_it_asks_for(db, anthropic_stub, sms_capture, reactions, quiet, caplog):
    import onboarding_agent as oa
    user = _at_the_gym(db, workout_days=None)            # days AND injuries missing
    _they_said(db, user, ASK)
    _coach_said(user, "card's coming, just need what days u can train and anything that hurts")
    sms_capture.clear()
    seen = {}

    def _handler(kw):
        if _is_extract(kw):
            return '{"injuries": "right shoulder"}'
        seen["instruction"] = kw["messages"][0]["content"]
        return "got it. last one for the card: what days can u train"
    anthropic_stub.reply_with(_handler)
    with caplog.at_level(logging.INFO):
        assert oa.handle_onboarding_reply(user, ANSWER) is False
    assert any("mode=card_ask" in r.getMessage() for r in caplog.records)
    assert "how many days per week" in seen["instruction"] and "any injuries" not in seen["instruction"]


def test_switched_off_the_request_lasts_one_text(db, anthropic_stub, sms_capture, reactions, quiet, monkeypatch):
    import onboarding_agent as oa
    monkeypatch.setattr(config, "ONBOARDING_WORKOUT_ASK_STICKS_ENABLED", False)
    user = _at_the_gym(db)
    _they_said(db, user, ASK)
    _coach_said(user, CARD_ASK)
    sms_capture.clear()
    _answering(anthropic_stub, reply="got it. u cooking most nights or is it dining hall")
    assert oa.handle_onboarding_reply(user, ANSWER) is False
