"""Asked for fewer texts while standing pings are on: the coach asks about the pings, it does not stay silent on them.

Simulated 2026-12-05 (and production the day before, user 51): "this is kind of annoying ngl" → "I'll stay quiet
unless you text me". The water GIFs kept arriving every three hours, fourteen of them over the next two days.

The founder's rule (2026-11-04) is that standing pings are never paused or cancelled on the coach's own judgement:
"we should ask them if they want them to stop because what if they are actually using them?". So when check-ins
are turned down and a standing ping is on, the tool tells the coach to ask about it in that same reply, and not
to say it will "stay quiet" while they keep coming.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from tests.factories import make_user


def _ping(db, u, every_hours=3, active=True, text="drink water"):
    from models import Reminder
    db.add(Reminder(user_id=u.id, text=text, every_hours=every_hours, active=active, local_time="09:00",
                    fire_at=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1)))
    db.commit()


def _less(u):
    from agent_tools import dispatch_tool
    return dispatch_tool("set_checkin_level", {"level": "less"}, u.id)


def test_with_a_standing_ping_on_the_coach_is_told_to_ask_about_it(db):
    u = make_user(db, onboarding_step=3)
    _ping(db, u)
    out = _less(u)
    assert out.startswith("ok:")
    assert "every 3 hours" in out and "ask" in out and "stay quiet" in out
    assert "do not cancel" in out.lower()


def test_with_no_standing_ping_nothing_is_added(db):
    u = make_user(db, onboarding_step=3)
    _ping(db, u, active=False)
    out = _less(u)
    assert out.startswith("ok:") and "standing" not in out and "every 3 hours" not in out


def test_turning_check_ins_up_does_not_raise_it(db):
    from agent_tools import dispatch_tool
    u = make_user(db, onboarding_step=3)
    _ping(db, u)
    assert "every 3 hours" not in dispatch_tool("set_checkin_level", {"level": "more"}, u.id)


def test_it_is_asked_once_not_every_time_the_level_is_touched(db):
    """Replayed 2026-12-05: the coach set "less" on four turns in a row, and each time the tool told it to ask about
    the water pings. It asked twice; the second "Do you still want the water reminders?" got "Alr fuck you"."""
    u = make_user(db, onboarding_step=3)
    _ping(db, u)
    first = _less(u)
    assert "every 3 hours" in first
    again = _less(u)
    assert again.startswith("ok:") and "every 3 hours" not in again and "already" in again



def _owe(db, u):
    """What agent_loop._back_off_backstop leaves behind: the level turned down in code, the question never asked."""
    from models import User
    row = db.get(User, u.id)
    row.checkin_level = "less"
    row.features_introduced = {**(row.features_introduced or {}), "pings_ask_owed": True}
    db.commit()


def test_when_code_turned_it_down_the_question_is_still_asked_once(db):
    """Independent review, 2026-12-05: the coach says "I'll leave you alone" without calling the tool, code sets
    the level to less, and then "already less" meant the standing-ping question was never asked at all."""
    from models import User
    u = make_user(db, onboarding_step=3)
    _ping(db, u)
    _owe(db, u)
    first = _less(u)
    assert "every 3 hours" in first and "ask" in first and "was already less" in first
    db.expire_all()
    assert "pings_ask_owed" not in (db.get(User, u.id).features_introduced or {})
    again = _less(u)
    assert "every 3 hours" not in again and "nothing to ask again" in again


def test_owed_with_the_ping_since_stopped_asks_nothing(db):
    from models import User
    u = make_user(db, onboarding_step=3)
    _ping(db, u, active=False)
    _owe(db, u)
    out = _less(u)
    assert "every 3 hours" not in out and "nothing to ask again" in out
    db.expire_all()
    assert "pings_ask_owed" not in (db.get(User, u.id).features_introduced or {})


def test_turning_it_back_up_clears_what_was_owed(db):
    from agent_tools import dispatch_tool
    from models import User
    u = make_user(db, onboarding_step=3)
    _ping(db, u)
    _owe(db, u)
    assert "every 3 hours" not in dispatch_tool("set_checkin_level", {"level": "normal"}, u.id)
    db.expire_all()
    assert "pings_ask_owed" not in (db.get(User, u.id).features_introduced or {})
