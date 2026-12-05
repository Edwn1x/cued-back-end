"""Naming two weekdays is not asking to train on them.

Build simulation, 2026-12-04: the week had gone out ("mon push · tue pull · wed legs · thu push ·
fri pull · sat legs … that work?"), then the first card, dated the wrong day. The person wrote
"Wait the card says tue" / "I already lifted today. Tomorrows wed". handle_days_reply saw two
weekdays in a text sent within the pending window, rebuilt the program on those two days and
answered "locked: tue full body · wed full body at 8am. i'll ping u those days at 8am".

A list of days is taken as the answer only when the text reads as one: the days plus the few
words people use to ask for them ("can we do mon wed fri instead"). Anything saying more than
that is the coach's turn, which has the PROGRAM block and adjust_program.
"""
from __future__ import annotations

import pytest

import config
from tests.tier1.test_program_builder import _brief_user
from tests.tier1.test_program_days_reply_bounds import _coach

SIM = "Wait the card says tue\nI already lifted today. Tomorrows wed"


@pytest.mark.parametrize("text,is_request", [
    ("mon wed fri", True),
    ("can we do mon wed fri instead", True),
    ("id rather do tuesday and thursday", True),
    ("how about mon, wed and sat", True),
    ("tue thu sat pls", True),
    ("actually lets do monday wednesday friday", True),
    (SIM, False),
    ("i have class tue and thu till 6 so idk", False),
    ("mon wed fri work best for me bc i have lab tue thu", False),
    ("my buddy lifts sat and sun, can he join", False),
    ("is the gym open sat and sun", False),
])
def test_what_reads_as_asking_for_days(text, is_request):
    from workouts.program import reads_as_days_request
    assert reads_as_days_request(text) is is_request, text


def _days(db, uid):
    from models import User
    db.expire_all()
    return list((db.get(User, uid).program or {}).get("days") or {})


def test_the_simulated_text_leaves_the_program_alone(db, sms_capture):
    from workouts.program import send_program_brief, handle_days_reply
    u = _brief_user(db)
    send_program_brief(u.id)
    before = _days(db, u.id)
    _coach(u, "here's ur first card, legs day", message_type="workout_intro")
    assert handle_days_reply(u.id, SIM) is None
    assert _days(db, u.id) == before and len(before) > 2


def test_the_same_holds_right_after_the_question(db, sms_capture):
    """Also while the week's question still has the floor: a remark about two days is not a pick."""
    from workouts.program import send_program_brief, handle_days_reply
    u = _brief_user(db)
    send_program_brief(u.id)
    before = _days(db, u.id)
    assert handle_days_reply(u.id, "i have class tue and thu till 6 so idk") is None
    assert _days(db, u.id) == before


def test_a_real_pick_still_rebuilds_the_week(db, sms_capture):
    from workouts.program import send_program_brief, handle_days_reply
    u = _brief_user(db)
    send_program_brief(u.id)
    _coach(u, "yeah physics does that lol")
    line = handle_days_reply(u.id, "can we do mon wed fri instead")
    assert line and line.startswith("locked: ") and _days(db, u.id) == ["mon", "wed", "fri"]


def test_switched_off_any_two_days_are_a_pick_again(db, sms_capture, monkeypatch):
    from workouts.program import send_program_brief, handle_days_reply
    monkeypatch.setattr(config, "PROGRAM_DAYS_MENTION_GUARD_ENABLED", False)
    u = _brief_user(db)
    send_program_brief(u.id)
    assert (handle_days_reply(u.id, SIM) or "").startswith("locked: ")
