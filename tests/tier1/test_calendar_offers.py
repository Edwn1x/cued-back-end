"""
The coach offers to put something on their calendar, two ways (founder, 2026-12-16).

"say i had it do some research and it came back with something that needed to be added to my calendar.
if it was something quick it could just have sent a text with a poll saying yes or no. if it brought a
lot of info it would have created a whole page, and in that would be an add to calendar button and i
could've just clicked it. the bigger challenge is the social intelligence of the agent being able to
decide and reason about these things."

So WHICH way (and whether to offer at all) is the coach's call: no rule here picks one. Code owns only
the facts and the guardrails:

- Guardrail: nothing is written without their yes. A TAP on a poll's "yes" is a yes; before this the
  confirm gate read the whole vote text ('[picked "yes" on the poll "…"]') and refused it as "does
  not say yes" — so a poll could never confirm anything. A tap on the page's button is a yes too.
- Fact: is their Google Calendar connected with add access? Then the page's button adds the event
  itself (once, however many taps). Otherwise the button is the hand-off it always was (an .ics for
  their calendar app + a Google link), and nothing claims it was added.
- The tools tell the coach which of those it is, so it never promises the wrong one.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

PLAN = "# what i found\n- the midterm covers chapters 4 to 7\n- no calculators\n- bring a blue book\n# how to prep\n- two practice exams, timed"
EVENT = {"title": "Chem midterm", "start_local": "2026-12-18T10:00", "end_local": "2026-12-18T12:00", "location": "Pimentel 1"}


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "HANDOFFS_ENABLED", True)
    monkeypatch.setattr(config, "HANDOFFS_BASE_URL", "https://app.test")
    monkeypatch.setattr(config, "PAGE_CARDS_ENABLED", False)          # delivery (card vs link) is test_profile_in_thread's
    monkeypatch.setattr(config, "CALENDAR_WRITE_ENABLED", True)
    monkeypatch.setattr(config, "CONFIRM_READS_REPLY_ENABLED", True)


@pytest.fixture
def gcal_writes(monkeypatch):
    """Capture gcal.create_event; set .error to an exception class to make Google refuse."""
    from integrations import gcal

    class _Writes(list):
        error = None

    made = _Writes()

    def fake_create(user_id, summary, start_dt, end_dt, description=None, **kw):
        if made.error:
            raise made.error()
        made.append({"user_id": user_id, "summary": summary, "start": start_dt, "end": end_dt,
                     "description": description, **kw})
        return {"id": f"evt{len(made)}", "htmlLink": "https://cal/evt"}

    monkeypatch.setattr(gcal, "create_event", fake_create)
    return made


def _connect(db, u, *, scopes=None):
    from integrations.gcal import WRITE_SCOPE
    from models import Integration
    db.add(Integration(user_id=u.id, provider="gcal", status="connected", external_id="ed@gmail.com", meta={},
                       scopes=WRITE_SCOPE if scopes is None else scopes))
    db.commit()


def _tool(u, name, args):
    from agent_tools import dispatch_tool
    return dispatch_tool(name, args, u.id)


def _token(out: str) -> str:
    m = re.search(r"https://app\.test/h/([A-Za-z0-9_-]+)", out)
    assert m, out
    return m.group(1)


# ── quick: a tap on the poll's yes is their yes ──────────────────────────────

@pytest.mark.parametrize("vote, reads", [
    ('[picked "yes" on the poll "add chem midterm fri 10am to ur calendar?"]', "yes"),
    ('[picked "yeah add it" on the poll "put the dentist on ur calendar?"]', "yes"),
    ('[picked "yes" on the poll "add it but not the review session?"]', "yes"),     # the question's own words don't count
    ('[picked "no" on the poll "add chem midterm fri 10am to ur calendar?"]', "no"),
    ('[picked "not now" on the poll "add chem midterm fri 10am to ur calendar?"]', "no"),
    ('[un-picked "yes" on the poll "add chem midterm fri 10am to ur calendar?"]', "other"),
    ('[picked "5:30" on the poll "gym time today?"]', "other"),
])
def test_a_poll_tap_is_read_by_what_they_picked(vote, reads):
    from agent_tools import reads_as
    assert reads_as(vote) == reads


def test_a_yes_tapped_on_a_poll_confirms_what_the_coach_staged(db):
    from agent_tools import _confirm_gate
    from models import Message
    u = make_user(db, onboarding_step=3)
    proposal = {"kind": "create", "summary": "Chem midterm", "start_utc": "2026-12-18T18:00:00"}

    def gate(confirmed, turn):
        return _confirm_gate(u.id, dict(proposal), confirmed=confirmed, message_id=turn, verb="created",
                             tool="create_calendar_event", reflect="adding 'Chem midterm' fri dec 18 10am",
                             match_keys=("summary", "start_utc"))
    asked = Message(user_id=u.id, direction="in", message_type="freeform", body="when is my chem midterm",
                    created_at=_utcnow() - timedelta(seconds=30))
    db.add(asked)
    db.commit()
    assert gate(False, asked.id).startswith("not created yet")
    tap = Message(user_id=u.id, direction="in", message_type="freeform", created_at=_utcnow() + timedelta(seconds=1),
                  body='[picked "yes" on the poll "add chem midterm fri 10am to ur calendar?"]')
    db.add(tap)
    db.commit()
    assert gate(True, tap.id) is None, "the tap is the yes: the write goes through"


def test_the_tools_tell_the_coach_it_may_ask_with_a_poll_and_when_not_to_offer():
    from agent_tools import CREATE_CALENDAR_EVENT_TOOL, SEND_POLL_TOOL
    d = " ".join(CREATE_CALENDAR_EVENT_TOOL["description"].split())
    assert "send_poll" in d and "their tap" in d
    assert "real date" in d, "only worth offering for something dated they'd lose by missing"
    assert "calendar" in " ".join(SEND_POLL_TOOL["description"].split())


# ── long: the page carries the event and a button ────────────────────────────

def test_connected_calendar_the_page_button_adds_it_itself_once(db, client, gcal_writes):
    from models import Event
    u = make_user(db, onboarding_step=3, user_timezone="America/Los_Angeles")
    _connect(db, u)
    out = _tool(u, "make_page", {"title": "Chem midterm: what to know", "content": PLAN, "event": EVENT})
    assert out.startswith("ok:")
    assert "adds it to their google calendar" in out and "until they tap" in out
    tok = _token(out)
    page = client.get(f"/h/{tok}").get_data(as_text=True)
    assert "Chem midterm" in page and "Friday, December 18" in page and "Pimentel 1" in page
    assert "Add to my calendar" in page and f"/h/{tok}/add" in page
    assert gcal_writes == [], "nothing is written by opening the page"

    r = client.post(f"/h/{tok}/add")
    assert r.status_code == 200 and r.get_json()["ok"] is True
    assert len(gcal_writes) == 1
    w = gcal_writes[0]
    assert w["user_id"] == u.id and w["summary"] == "Chem midterm" and w["location"] == "Pimentel 1"
    assert w["start"] == datetime(2026, 12, 18, 18, 0) and w["end"] == datetime(2026, 12, 18, 20, 0), "10am–noon Pacific, in UTC"
    db.expire_all()
    ev = db.query(Event).filter_by(user_id=u.id, source="gcal").one()
    assert ev.title == "Chem midterm" and ev.external_id == "ed@gmail.com:evt1", "mirrored where the sync will find it"

    again = client.post(f"/h/{tok}/add")
    assert again.get_json() == {"ok": True, "already": True} and len(gcal_writes) == 1, "a second tap adds nothing"
    after = client.get(f"/h/{tok}").get_data(as_text=True)
    assert 'class="added"' in after and "Add to my calendar" not in after, "the page says it is on their calendar"


@pytest.mark.parametrize("why, scopes", [
    ("no calendar connected", False),
    ("connected read-only", "https://www.googleapis.com/auth/calendar.events.readonly"),
])
def test_without_add_access_the_button_is_the_hand_off_it_always_was(db, client, gcal_writes, why, scopes):
    u = make_user(db, onboarding_step=3)
    if scopes:
        _connect(db, u, scopes=scopes)
    out = _tool(u, "make_page", {"title": "Chem midterm: what to know", "content": PLAN, "event": EVENT})
    assert out.startswith("ok:") and "adds it to their google calendar" not in out, why
    assert "their own calendar app" in out, why
    tok = _token(out)
    page = client.get(f"/h/{tok}").get_data(as_text=True)
    assert f"/h/{tok}.ics" in page and "calendar.google.com/calendar/render" in page, why
    assert "Add to my calendar" not in page, why
    ics = client.get(f"/h/{tok}.ics")
    assert ics.status_code == 200 and "SUMMARY:Chem midterm" in ics.get_data(as_text=True)
    r = client.post(f"/h/{tok}/add")
    assert r.status_code == 409 and r.get_json() == {"ok": False, "fallback": True} and gcal_writes == [], why


def test_google_refusing_the_write_never_reads_as_added(db, client, gcal_writes):
    from integrations import gcal
    u = make_user(db, onboarding_step=3)
    _connect(db, u)
    tok = _token(_tool(u, "make_page", {"title": "Chem midterm: what to know", "content": PLAN, "event": EVENT}))
    gcal_writes.error = gcal.WriteAccessDenied
    r = client.post(f"/h/{tok}/add")
    assert r.status_code == 409 and r.get_json() == {"ok": False, "fallback": True}
    assert 'class="added"' not in client.get(f"/h/{tok}").get_data(as_text=True)


def test_a_page_without_an_event_has_no_button_and_nothing_to_add(db, client, gcal_writes):
    u = make_user(db, onboarding_step=3)
    _connect(db, u)
    tok = _token(_tool(u, "make_page", {"title": "Grocery list", "content": PLAN}))
    assert "calendar" not in client.get(f"/h/{tok}").get_data(as_text=True).lower()
    assert client.post(f"/h/{tok}/add").status_code == 404 and gcal_writes == []


def test_a_bad_event_is_refused_before_a_page_exists(db):
    from models import Handoff
    u = make_user(db, onboarding_step=3)
    out = _tool(u, "make_page", {"title": "Chem midterm", "content": PLAN, "event": {"title": "Chem midterm", "start_local": "thursday"}})
    assert out.startswith("error:") and "start_local" in out
    assert db.query(Handoff).filter_by(user_id=u.id).count() == 0


def test_an_event_link_for_a_connected_user_gets_the_same_button(db, client, gcal_writes):
    u = make_user(db, onboarding_step=3)
    _connect(db, u)
    out = _tool(u, "calendar_link", dict(EVENT))
    assert "adds it to their google calendar" in out
    tok = _token(out)
    assert "Add to my calendar" in client.get(f"/h/{tok}").get_data(as_text=True)
    assert client.post(f"/h/{tok}/add").get_json()["ok"] is True and len(gcal_writes) == 1
