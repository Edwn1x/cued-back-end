"""Google Calendar: only the calendars they keep switched on are read (integrations/gcal_sync.py, calendar_use.py).

Production 2026-12-13 (user 133), eight minutes after sign-up: 1,247 events imported, 12 of them his. The other
1,235 were on two calendars he owns and keeps unticked in his own Google Calendar: a fraternity's class schedule
and commitments, each entry titled with another member's name.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

MAIN = "aadish@school.test"
FRAT = "c_classes@group.calendar.google.com"
CLUB = "c_club@group.calendar.google.com"
CALS = [{"id": MAIN, "summary": MAIN, "primary": True, "selected": True, "accessRole": "owner"},
        {"id": FRAT, "summary": "Alpha Upsilon Classes", "accessRole": "owner"},                       # owned, switched off
        {"id": CLUB, "summary": "WAB Calendar (Board-Wide Events)", "selected": True, "accessRole": "writer"}]


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
def google(db, monkeypatch):
    from integrations import base, gcal
    from models import get_session, Integration
    monkeypatch.setattr(config, "GCAL_ENABLED", True)
    monkeypatch.setattr(config, "GCAL_SHOWN_CALENDARS_ONLY_ENABLED", True)
    u = make_user(db, onboarding_step=3)
    s = get_session()
    try:
        s.add(Integration(user_id=u.id, provider="gcal", status="connected", meta={}, external_id=MAIN))
        s.commit()
    finally:
        s.close()
    soon = datetime.now(timezone.utc) + timedelta(days=2)
    pulled = []

    def _events(tok, cid, sync_token=None, time_min=None, time_max=None):
        pulled.append(cid)
        title = {MAIN: "Dental appointment", FRAT: "[SASHA BAUHS] BEPP 2500", CLUB: "Board meeting"}[cid]
        return ([{"id": "e1", "status": "confirmed", "summary": title, "start": {"dateTime": _iso(soon)},
                  "end": {"dateTime": _iso(soon + timedelta(hours=1))}}], None)
    monkeypatch.setattr(base, "get_valid_access_token", lambda uid, prov, **kw: "AT")
    monkeypatch.setattr(gcal, "list_calendars", lambda tok: [dict(c) for c in CALS])
    monkeypatch.setattr(gcal, "list_events", _events)
    return u, pulled, soon


def _titles(user_id):
    from models import get_session, Event
    s = get_session()
    try:
        return sorted(e.title for e in s.query(Event).filter(Event.user_id == user_id, Event.deleted_at.is_(None)))
    finally:
        s.close()


def test_a_calendar_they_keep_switched_off_is_not_read_and_what_it_brought_in_is_removed(google):
    from events import upsert_external_event
    from integrations import gcal_sync
    u, pulled, soon = google
    start = soon.astimezone(timezone.utc).replace(tzinfo=None)
    for i in range(3):                                              # what the first sync had already imported
        upsert_external_event(u.id, source="gcal", external_id=f"{FRAT}:old{i}", title=f"[OWEN LUDWIG] class {i}",
                              occurred_at=start + timedelta(hours=i), ends_at=start + timedelta(hours=i + 1))
    res = gcal_sync.sync_user(u.id)
    assert pulled == [MAIN, FRAT, CLUB]                             # looked at once, to know how much is on it; nothing kept
    assert _titles(u.id) == ["Board meeting", "Dental appointment"]
    assert res["pruned"] == 3
    gcal_sync.sync_user(u.id)
    assert pulled[3:] == [MAIN, CLUB]                               # after that it is not even asked for


def test_owning_a_calendar_is_not_the_test_and_their_main_one_is_always_read():
    from integrations.gcal_sync import uses
    assert uses({"id": "x", "primary": True}) and uses({"id": "primary"})
    assert not uses({"id": FRAT, "accessRole": "owner"})
    assert not uses({"id": FRAT, "accessRole": "owner", "selected": False})
    assert uses({"id": CLUB, "accessRole": "reader", "selected": True})
    assert uses({"id": FRAT}, {FRAT: True}) and not uses({"id": CLUB, "selected": True}, {CLUB: False})


def test_the_coach_is_told_which_it_is_not_reading_and_can_change_that_when_they_ask(google, db, monkeypatch):
    import calendar_use
    from agent_loop import build_loop_context
    from integrations import gcal_sync
    from models import User
    u, pulled, soon = google
    gcal_sync.sync_user(u.id)
    ctx = build_loop_context(db.get(User, u.id), db)
    assert "## WHICH OF THEIR GOOGLE CALENDARS YOU ARE READING" in ctx
    assert "NOT reading: 'Alpha Upsilon Classes'" in ctx and "reading: their main calendar, 'WAB Calendar (Board-Wide Events)'" in ctx
    monkeypatch.setattr(calendar_use.threading, "Thread", lambda target, daemon=None: type("T", (), {"start": lambda self: target()})())
    out = calendar_use.handle_set_calendar_use(u.id, {"calendar": "alpha upsilon", "use": True, "their_words": "use my frat calendar too"})
    assert out.startswith("ok: reading 'Alpha Upsilon Classes' from now on")
    assert "[SASHA BAUHS] BEPP 2500" in _titles(u.id)                  # saved, and the sync that followed read it
    out = calendar_use.handle_set_calendar_use(u.id, {"calendar": "WAB", "use": False, "their_words": "ignore the board one"})
    assert out.startswith("ok: no longer reading")
    assert _titles(u.id) == ["Dental appointment", "[SASHA BAUHS] BEPP 2500"]
    assert calendar_use.handle_set_calendar_use(u.id, {"calendar": MAIN, "use": False, "their_words": "x y"}).startswith("error: that is their main calendar")
    assert calendar_use.handle_set_calendar_use(u.id, {"calendar": "sports", "use": True, "their_words": "x y"}).startswith("error: no calendar by that name")


def test_nothing_is_said_when_every_calendar_is_read(db, monkeypatch):
    import calendar_use
    from integrations import base, gcal, gcal_sync
    from models import get_session, Integration, User
    monkeypatch.setattr(config, "GCAL_ENABLED", True)
    monkeypatch.setattr(config, "GCAL_SHOWN_CALENDARS_ONLY_ENABLED", True)
    u = make_user(db, onboarding_step=3)
    s = get_session()
    try:
        s.add(Integration(user_id=u.id, provider="gcal", status="connected", meta={}, external_id=MAIN))
        s.commit()
    finally:
        s.close()
    monkeypatch.setattr(base, "get_valid_access_token", lambda uid, prov, **kw: "AT")
    monkeypatch.setattr(gcal, "list_calendars", lambda tok: [dict(CALS[0])])
    monkeypatch.setattr(gcal, "list_events", lambda tok, cid, **kw: ([], None))
    gcal_sync.sync_user(u.id)
    assert calendar_use.context_block(db.get(User, u.id), db) is None


def test_switched_off_every_calendar_is_read_as_before(google, monkeypatch):
    import calendar_use
    from integrations import gcal_sync
    u, pulled, soon = google
    monkeypatch.setattr(config, "GCAL_SHOWN_CALENDARS_ONLY_ENABLED", False)
    gcal_sync.sync_user(u.id)
    assert pulled == [MAIN, FRAT, CLUB] and "[SASHA BAUHS] BEPP 2500" in _titles(u.id)
    assert calendar_use.tools() == []


# ── they know, and they decide (founder 2026-12-13: "this requires his knowledge and then he can decide") ─────

COMMIT = "c_commitments@group.calendar.google.com"
THREE = CALS + [{"id": COMMIT, "summary": "Alpha Upsilon Commitments", "accessRole": "owner"}]


@pytest.fixture
def asked(google, monkeypatch):
    """The account with two switched-off calendars that hold events, synced once; sends are recorded."""
    import calendar_use
    import polls
    import sms
    from integrations import gcal, gcal_sync
    from models import get_session, Message
    u, pulled, soon = google
    monkeypatch.setattr(gcal, "list_calendars", lambda tok: [dict(c) for c in THREE])
    real = gcal.list_events

    def _events(tok, cid, **kw):
        if cid == COMMIT:
            return ([{"id": f"c{i}", "status": "confirmed", "summary": f"[HAILEY VAN] practice {i}",
                      "start": {"dateTime": _iso(soon)}, "end": {"dateTime": _iso(soon + timedelta(hours=1))}} for i in range(2)], None)
        return real(tok, cid, **kw)
    monkeypatch.setattr(gcal, "list_events", _events)
    sent = []
    monkeypatch.setattr(sms, "send_sms", lambda phone, body, **k: sent.append(("text", k.get("message_type"), body)) or {"ok": True})

    def _poll(user_id, title, options, *, topic=None, source="coach"):
        sent.append(("poll", topic, title, list(options)))
        s = get_session()
        try:
            s.add(Message(user_id=user_id, direction="out", message_type="poll", provider_sid="POLL1",
                          body=polls.numbered_list(title, options) if False else f'[poll "{title}" ({topic}): {" / ".join(options)}]'))
            s.commit()
        finally:
            s.close()
        return "ok: sent"
    monkeypatch.setattr(polls, "send_poll_to_user", _poll)
    monkeypatch.setattr(calendar_use.threading, "Thread", lambda target, daemon=None: type("T", (), {"start": lambda self: target()})())
    gcal_sync.sync_user(u.id)
    return u, sent


def test_switched_off_calendars_that_hold_events_are_asked_about_once_by_name(asked, db):
    import calendar_use
    u, sent = asked
    due = calendar_use.pending(u.id, db)
    assert sorted((c["name"], c["events"]) for c in due) == [("Alpha Upsilon Classes", 1), ("Alpha Upsilon Commitments", 2)]
    assert calendar_use.ask_if_due(u.id) is True
    kind, mtype, body = sent[0]
    assert (kind, mtype) == ("text", calendar_use.ASK_TYPE)
    assert body == ("Hey btw, one thing about your calendar. Your Google account also has two other calendars on it: Alpha Upsilon "
                    "Classes and Alpha Upsilon Commitments. You keep them switched off in Google Calendar, so I'm assuming I should "
                    "leave them out of your schedule for now. Just confirm for me real quick:")
    assert sent[1] == ("poll", "which calendars", "Want me to plan around those two calendars?",
                       ["No, leave them out", "Yes, use both", "Just one of them"])
    db.expire_all()
    assert calendar_use.pending(u.id, db) == [] and calendar_use.ask_if_due(u.id) is False and len(sent) == 2


def test_the_exact_words_can_be_given_and_they_are_what_goes(asked):
    import calendar_use
    u, sent = asked
    words = "Hey btw, one thing about your calendar. Just confirm for me rq:"
    assert calendar_use.send_ask(u.id, text=words, message_type="admin")
    assert sent[0] == ("text", "admin", words) and sent[1][0] == "poll"


@pytest.mark.parametrize("option,want_use,titles", [
    ("No, leave them out", False, ["Board meeting", "Dental appointment"]),
    ("Yes, use both", True, ["Board meeting", "Dental appointment", "[HAILEY VAN] practice 0", "[HAILEY VAN] practice 1", "[SASHA BAUHS] BEPP 2500"]),
])
def test_their_tap_is_their_decision(asked, db, option, want_use, titles):
    import calendar_use
    from models import Integration, User
    u, sent = asked
    calendar_use.send_ask(u.id)
    out = calendar_use.on_vote(db, db.get(User, u.id), {"poll_id": "POLL1", "option": option, "selected": True})
    assert out == ("use" if want_use else "leave_out")
    db.expire_all()
    m = db.query(Integration).filter(Integration.user_id == u.id).one().meta
    assert m["gcal_use"] == {FRAT: want_use, COMMIT: want_use}
    assert _titles(u.id) == sorted(titles)
    assert calendar_use.pending(u.id, db) == []                           # decided: never asked again


def test_just_one_of_them_changes_nothing_and_goes_to_the_coach(asked, db):
    import calendar_use
    from models import Integration, User
    u, sent = asked
    calendar_use.send_ask(u.id)
    assert calendar_use.on_vote(db, db.get(User, u.id), {"poll_id": "POLL1", "option": "Just one of them", "selected": True}) == "ask_which"
    db.expire_all()
    assert not (db.query(Integration).filter(Integration.user_id == u.id).one().meta.get("gcal_use"))
    assert calendar_use.on_vote(db, db.get(User, u.id), {"poll_id": "OTHER", "option": "Yes", "selected": True}) is None
    assert calendar_use.on_vote(db, db.get(User, u.id), {"poll_id": "POLL1", "option": "Yes, use both", "selected": False}) is None


def test_the_wording_fits_one_two_or_many():
    import calendar_use
    one = [{"name": "Club Events"}]
    assert "one other calendar on it: Club Events. You keep it switched off" in calendar_use.ask_text(one)
    assert calendar_use.poll(one) == ("Want me to plan around that calendar?", ["No, leave it out", "Yes, use it"])
    three = [{"name": "A"}, {"name": "B"}, {"name": "C"}]
    assert "three other calendars on it: A, B and C. You keep them" in calendar_use.ask_text(three)
    assert calendar_use.poll(three) == ("Want me to plan around those calendars?", ["No, leave them out", "Yes, use them all", "Just some of them"])
