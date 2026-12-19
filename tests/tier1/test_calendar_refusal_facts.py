"""When Google refuses a calendar change, the coach is told what code knows.

Production 2026-12-18 (user 51): "Clear my calendar of all my classes since they finished now". The seven class
series were on the main calendar of his school Google account. The account connected here was his personal one,
which can see that calendar but cannot change it, so every delete came back 403. The result the coach got said only
"it's on a calendar they don't own or an event they were only invited to". From that it told him the classes were
"probably a class schedule someone shared with you" and to remove that calendar under "Other calendars", which
would have taken his whole school calendar out of view. Connecting the school account too was the way through.
"""
from __future__ import annotations

from tests.factories import make_user


def _connect(db, user, account):
    from models import Integration
    db.add(Integration(user_id=user.id, provider="gcal", account="", status="connected", external_id=account,
                       scopes="https://www.googleapis.com/auth/calendar.events", meta={}))
    db.commit()


def test_refused_delete_names_the_calendar_the_account_and_the_way_through(db):
    from agent_tools import _write_degrade
    from integrations import gcal
    u = make_user(db)
    _connect(db, u, "me.personal@gmail.com")
    out = _write_degrade(gcal.WriteForbidden(403), verb="delete", user_id=u.id, cal_id="me@school.edu")
    assert "nothing was deleted" in out
    assert "'me@school.edu'" in out and "me.personal@gmail.com" in out and "cannot change it" in out
    assert "send_connect_link" in out and "would take all of it out of view" in out
    assert "don't own" not in out and "invited" not in out


def test_a_shared_group_calendar_is_not_called_an_account(db):
    from agent_tools import _write_degrade
    from integrations import gcal
    u = make_user(db)
    _connect(db, u, "me.personal@gmail.com")
    out = _write_degrade(gcal.WriteForbidden(403), verb="move", user_id=u.id,
                         cal_id="abc123@group.calendar.google.com")
    assert "'abc123@group.calendar.google.com'" in out and "cannot change it" in out
    assert "send_connect_link" not in out and "is itself a google account" not in out


def test_their_own_calendar_or_an_unknown_one_keeps_the_old_line(db):
    from agent_tools import _write_degrade
    from integrations import gcal
    u = make_user(db)
    _connect(db, u, "me.personal@gmail.com")
    for cal in ("primary", "me.personal@gmail.com", None):
        out = _write_degrade(gcal.WriteForbidden(403), verb="delete", user_id=u.id, cal_id=cal)
        assert "only invited to" in out
    assert "only invited to" in _write_degrade(gcal.WriteForbidden(403), verb="delete")
