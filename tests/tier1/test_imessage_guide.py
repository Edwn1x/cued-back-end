"""The one guide to what the thread can do (imessage_guide.py), and three things it can now reach for: putting its own
text right, a calendar file, and an effect (own_texts.py, handoffs.py).

Founder, 2026-12-20: the coach "should know all of the capabilities of imessage and how they can be used to make the
interactions with users better quality overall and frictionless".
"""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone

import pytest

import config
from tests._fake_anthropic import ToolUse
from tests.factories import make_user
from tests.tier1.test_reactions_and_replies import SECRET, SIDECAR, _inbound, _rows, imessage_on, sidecar  # noqa: F401


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "HANDOFFS_ENABLED", True)
    monkeypatch.setattr(config, "HANDOFFS_BASE_URL", "https://app.test")
    monkeypatch.setattr(config, "TEXT_EDIT_ENABLED", True)
    monkeypatch.setattr(config, "TEXT_EFFECTS_ENABLED", True)
    monkeypatch.setattr(config, "CALENDAR_FILE_ENABLED", True)


def _person(db, **kw):
    return make_user(db, preferred_channel=kw.pop("channel", "imessage"), onboarding_step=kw.pop("step", 3), **kw)


def _coach_said(db, user, body, *, minutes_ago=2, sid="spc-out-1", message_type="freeform", channel="imessage"):
    from models import get_session, Message
    s = get_session()
    try:
        m = Message(user_id=user.id, direction="out", body=body, message_type=message_type, channel=channel,
                    provider_sid=sid, created_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=minutes_ago))
        s.add(m); s.commit()
        return m.id
    finally:
        s.close()


def _tool(user, name, args):
    from agent_tools import dispatch_tool
    return dispatch_tool(name, args, user.id)


# ── the guide ────────────────────────────────────────────────────────────────

def test_it_only_speaks_of_what_is_in_hand():
    from imessage_guide import build
    assert build("Sam", ["log_meal", "web_search"]) == ""
    only_poll = build("Sam", ["send_poll"])
    assert "least Sam has to do" in only_poll and "send_poll" in only_poll
    for absent in ("react_to_message", "edit_my_text", "send_with_effect", "calendar_link", "send_chart", "reply_in_thread"):
        assert absent not in only_poll, absent


def test_every_part_names_a_tool_the_coach_can_really_call():
    import agent_tools, imessage_guide
    for needs, text in imessage_guide.PARTS:
        assert text.strip() and all(n in agent_tools._HANDLERS for n in needs), needs


def test_the_calendar_part_goes_when_the_coach_can_write_to_their_calendar():
    from imessage_guide import build
    assert "calendar_link" in build("Sam", ["send_poll", "calendar_link"])
    assert "calendar_link" not in build("Sam", ["send_poll", "calendar_link"], can_write_calendar=True)


def _what_the_model_got(anthropic_stub, driver, user, text="yo"):
    seen = []
    def handler(kw):
        seen.append(kw)
        return "ok"
    anthropic_stub.reply_with(handler)
    driver.send(user, text)
    kw = next(k for k in seen if len(k.get("tools") or []) > 5)
    system = kw["system"]
    return kw, (system if isinstance(system, str) else "\n".join(b["text"] for b in system))


def test_the_coach_reads_it_on_a_real_turn_after_the_shared_prompt(db, driver, imessage_on, sidecar, anthropic_stub):
    from agent_loop import _voice_prompt
    user = _person(db, name="Sam Lee")
    kw, system = _what_the_model_got(anthropic_stub, driver, user)
    names = {t.get("name") for t in kw["tools"]}
    assert {"edit_my_text", "send_with_effect", "react_to_message"} <= names
    assert system.count("## HOW TO SEND IT") == 1 and "least Sam has to do" in system
    assert "HOW TO SEND IT" not in _voice_prompt(), "it differs per person, so it can't sit in the copy everyone shares"
    assert "react_to_message" not in _voice_prompt() and "send_poll" not in open("prompts/voice.md").read()


def test_an_sms_thread_is_never_told_about_imessage_things(db, driver, imessage_on, sidecar, anthropic_stub):
    user = _person(db, channel="sms")
    kw, system = _what_the_model_got(anthropic_stub, driver, user)
    import shared_tools
    names = set(shared_tools.offered(kw))   # everyone is sent one list; an SMS thread's request withdraws these
    assert not names & {"edit_my_text", "send_with_effect", "react_to_message"}
    assert "edit_my_text" not in system and "send_with_effect" not in system and "a tapback and no text" not in system


# ── putting its own text right ───────────────────────────────────────────────

def test_a_wrong_word_is_changed_in_place_and_the_first_wording_is_kept(db, imessage_on, sidecar):
    user = _person(db)
    _coach_said(db, user, "Good session.", sid="spc-old", minutes_ago=6)
    _coach_said(db, user, "Rest up. Tomorrow is legs, so eat a real dinner.")
    out = _tool(user, "edit_my_text", {"find": "tomorrow  is legs", "replace": "tomorrow is push"})
    assert out.startswith("ok:") and "tomorrow is push, so eat a real dinner" in out
    (route, sent), = sidecar
    assert route == "edit" and sent["message_id"] == "spc-out-1" and "is push" in sent["text"] and "legs" not in sent["text"]
    row = _rows(db, user)[-1]
    assert row.body == sent["text"] and row.edited_from == "Rest up. Tomorrow is legs, so eat a real dinner."
    _tool(user, "edit_my_text", {"find": "a real dinner", "replace": "a big dinner"})
    assert _rows(db, user)[-1].edited_from.startswith("Rest up. Tomorrow is legs"), "the first wording, not the second"


def test_an_edit_changes_the_words_named_and_nothing_else(db, imessage_on, sidecar):
    """The rest of the text reaches the phone exactly as it stood: a middle initial stays an initial, "a.m." stays
    lowercase. Until 2026-12-27 an edited text was re-spelled on its way out, like every other text."""
    user = _person(db)
    _coach_said(db, user, "Dinner with W Holt at 7. Run at 6 a.m. tomorrow, ok?")
    _tool(user, "edit_my_text", {"find": "at 7", "replace": "at 8"})
    (route, sent), = sidecar
    assert route == "edit" and sent["text"] == "Dinner with W Holt at 8. Run at 6 a.m. tomorrow, ok?"


@pytest.mark.parametrize("body,kw,find,why", [
    ("Tomorrow is legs.", {"minutes_ago": 20}, "Tomorrow is legs", "too old"),
    ("Tomorrow is legs.", {}, "Tomorrow is pull", "none of your recent texts"),
    ("Legs today, legs Friday.", {}, "legs", "more than once"),
    ("[sent picture: menu — https://x.test/a.png]", {"message_type": "image"}, "menu", "none of your recent texts"),
    ("How did legs go?", {"message_type": "poll"}, "legs", "none of your recent texts"),
])
def test_what_it_will_not_touch(db, imessage_on, sidecar, body, kw, find, why):
    user = _person(db)
    _coach_said(db, user, body, **kw)
    out = _tool(user, "edit_my_text", {"find": find, "replace": "push"})
    assert out.startswith("error:") and why in out
    assert not sidecar and _rows(db, user)[-1].body == body


def test_an_edit_that_did_not_go_through_leaves_our_copy_alone(db, imessage_on, monkeypatch):
    import sms
    def refuse(*a):
        raise RuntimeError("sidecar /edit 502")
    monkeypatch.setattr(sms, "_edit_imessage", refuse)
    user = _person(db)
    _coach_said(db, user, "Tomorrow is legs.")
    out = _tool(user, "edit_my_text", {"find": "legs", "replace": "push"})
    assert out.startswith("error:") and "correct it in words" in out
    row = _rows(db, user)[-1]
    assert row.body == "Tomorrow is legs." and row.edited_from is None


# ── an effect ────────────────────────────────────────────────────────────────

def _effect_turn(db, user, anthropic_stub, text="185!!! finally"):
    import app
    _inbound(db, user, text, f"spc-in-{text}")
    anthropic_stub.push(ToolUse("send_with_effect", {"effect": "confetti", "for_what": "first 185 bench"}),
                        "185 on the bench. That's a first.\n---\nWhat did the last rep feel like?")
    app.process_buffered_message(user.id, text, "freeform")


def test_the_effect_lands_with_the_first_bubble_only_and_then_rests(db, imessage_on, sidecar, anthropic_stub):
    user = _person(db)
    _effect_turn(db, user, anthropic_stub)
    sends = [j for r, j in sidecar if r == "send"]
    assert sends[0].get("effect") == "confetti" and all("effect" not in j for j in sends[1:])
    assert [r.effect for r in _rows(db, user)][0] == "confetti"
    out = _tool(user, "send_with_effect", {"effect": "fireworks", "for_what": "squat PR"})
    assert out.startswith("error:") and "rare" in out
    from models import Message
    db.query(Message).filter(Message.effect.isnot(None)).update({"created_at": datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=8)})
    db.commit()
    assert _tool(user, "send_with_effect", {"effect": "fireworks", "for_what": "squat PR"}).startswith("ok:")


def test_it_needs_something_they_did(db, imessage_on, sidecar):
    user = _person(db)
    assert "for_what" in _tool(user, "send_with_effect", {"effect": "confetti", "for_what": " "})
    assert _tool(user, "send_with_effect", {"effect": "glitter", "for_what": "x"}).startswith("error: effect must be")
    assert _tool(_person(db, channel="sms", phone="+15550001199"), "send_with_effect", {"effect": "confetti", "for_what": "x"}).startswith("error: their thread")


# ── a calendar file ──────────────────────────────────────────────────────────

FINALS = {"title": "Chem 1A final", "start_local": "2027-05-10T08:00", "end_local": "2027-05-10T11:00", "location": "RSF Field House",
          "also": [{"title": "Math 1B final", "start_local": "2027-05-12T19:00", "end_local": "2027-05-12T22:00"},
                   {"title": "Essay due", "start_local": "2027-05-13"}]}


def _flush(user):
    from agent_tools import flush_after_reply, peek_turn_state
    return flush_after_reply(user.id, peek_turn_state(user.id))


def test_a_finals_week_goes_out_as_one_file_after_the_reply(db, imessage_on, sidecar):
    user = _person(db, user_timezone="America/Los_Angeles")
    out = _tool(user, "calendar_link", FINALS)
    assert out.startswith("ok:") and "https://" not in out and "don't say it is added" in out
    assert "Math 1B final, Wednesday, May 12, 7 pm to 10 pm" in out and "Essay due, Thursday, May 13" in out
    assert not sidecar, "nothing goes ahead of the reply"
    assert _flush(user) == 1
    (route, sent), = sidecar
    ics = base64.b64decode(sent["data_base64"]).decode()
    assert (route, sent["mime_type"], sent["name"]) == ("send-attachment", "text/calendar", "Chem 1A final and 2 more.ics")
    assert ics.count("BEGIN:VEVENT") == ics.count("END:VEVENT") == 3 and ics.count("END:VCALENDAR") == 1
    import icalendar
    events = list(icalendar.Calendar.from_ical(ics).walk("VEVENT"))
    assert [str(e["SUMMARY"]) for e in events] == ["Chem 1A final", "Math 1B final", "Essay due"]
    assert len({str(e["UID"]) for e in events}) == 3
    assert events[0]["DTSTART"].dt == datetime(2027, 5, 10, 15, 0, tzinfo=timezone.utc)                   # 8 am Pacific
    assert "[sent calendar file: Chem 1A final" in _rows(db, user)[-1].body


def test_the_link_goes_when_the_file_cannot(db, client, imessage_on, monkeypatch):
    import re, sms
    def refuse(*a):
        raise RuntimeError("sidecar /send-attachment 502")
    texts = []
    monkeypatch.setattr(sms, "_send_imessage_attachment", refuse)
    monkeypatch.setattr(sms, "send_sms", lambda phone, body, **kw: texts.append(body))
    user = _person(db)
    _tool(user, "calendar_link", FINALS)
    _flush(user)
    token = re.search(r"/h/([\w-]+)$", texts[0]).group(1)
    page = client.get(f"/h/{token}").get_data(as_text=True)
    assert "Math 1B final" in page and "Wednesday, May 12" in page and "Add to Calendar" in page
    assert "calendar.google.com" not in page, "Google's link holds one date; the file holds them all"


def test_sms_and_setup_still_get_the_link(db, imessage_on, sidecar):
    for u in (_person(db, channel="sms", phone="+15550001188"), _person(db, step=1, phone="+15550001177")):
        assert "https://app.test/h/" in _tool(u, "calendar_link", {"title": "Dentist", "start_local": "2027-01-12T15:00"})


@pytest.mark.parametrize("titles, name", [
    (["Dentist"], "Dentist.ics"),
    (["Chem 1A final", "Math 1B final"], "Chem 1A final and 1 more.ics"),
    (["Lunch w/ Sam: 12:30?"], "Lunch w Sam 12 30.ics"),
    (["  "], "Event.ics"),
    (["Orientation for every new transfer student at the RSF"], "Orientation for every new transfer.ics"),
])
def test_the_file_is_named_after_the_event_in_words(titles, name):
    from handoffs import file_name
    assert file_name(titles) == name


def test_the_reply_says_how_to_add_it(db, imessage_on, sidecar):
    out = _tool(_person(db), "calendar_link", {"title": "Dentist", "start_local": "2027-01-12T15:00"})
    assert "tap the file, then Add" in out and "one short line" in out


def _offer_on(monkeypatch):
    monkeypatch.setattr(config, "GCAL_ENABLED", True)
    monkeypatch.setattr(config, "CALENDAR_CONNECT_OFFER_ENABLED", True)


def test_the_first_calendar_ask_offers_google_calendar_once(db, imessage_on, sidecar, monkeypatch):
    from models import User
    _offer_on(monkeypatch)
    user = _person(db)
    first = _tool(user, "calendar_link", {"title": "Dentist", "start_local": "2027-01-12T15:00"})
    assert "Google Calendar" in first and "send_connect_link with gcal" in first and "Don't ask again" in first
    db.expire_all()
    assert (db.get(User, user.id).features_introduced or {}).get("calendar_connect_offered")
    again = _tool(user, "calendar_link", {"title": "Haircut", "start_local": "2027-01-14T11:00"})
    assert again.startswith("ok:") and "Google Calendar" not in again


def test_the_link_path_offers_it_too(db, imessage_on, sidecar, monkeypatch):
    _offer_on(monkeypatch)
    out = _tool(_person(db, channel="sms", phone="+15550001166"), "calendar_link",
                {"title": "Dentist", "start_local": "2027-01-12T15:00"})
    assert "https://app.test/h/" in out and "send_connect_link with gcal" in out


def test_no_offer_when_a_calendar_is_connected_or_google_calendar_is_off(db, imessage_on, sidecar, monkeypatch):
    from models import Integration
    _offer_on(monkeypatch)
    read_only = _person(db, phone="+15550001155")
    db.add(Integration(user_id=read_only.id, provider="gcal", status="connected", external_id="x@gmail.com", meta={}, scopes=""))
    db.commit()
    assert "send_connect_link" not in _tool(read_only, "calendar_link", {"title": "Dentist", "start_local": "2027-01-12T15:00"})
    monkeypatch.setattr(config, "GCAL_ENABLED", False)
    assert "send_connect_link" not in _tool(_person(db, phone="+15550001144"), "calendar_link",
                                             {"title": "Dentist", "start_local": "2027-01-12T15:00"})


def test_one_bad_date_makes_nothing(db, imessage_on, sidecar):
    from models import Handoff
    user = _person(db)
    out = _tool(user, "calendar_link", {**FINALS, "also": [{"title": "Math final", "start_local": "wednesday"}]})
    assert out.startswith("error: 'Math final'") and "Nothing was made" in out
    assert db.query(Handoff).filter_by(user_id=user.id).count() == 0 and _flush(user) == 0


def test_guessing_as_options_is_told_only_to_a_coach_that_can_send_a_poll():
    """Founder, 2026-12-22: guess from what you know and let them tap, with a way out. It is part of the poll's guide,
    so a coach with no poll in hand never reads it."""
    from imessage_guide import GUESS, build
    with_poll = build("Sam", ["send_poll", "react_to_message"])
    assert GUESS in with_poll and "somewhere else" in GUESS and "looking it up this turn" in GUESS
    assert GUESS not in build("Sam", ["react_to_message", "edit_my_text"])
