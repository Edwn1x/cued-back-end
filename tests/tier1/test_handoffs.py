"""Things the coach hands them outside the thread (HANDOFFS_ENABLED): a page, an email draft, a calendar link.

Production, 2026-12-03 (user 56): she overslept and missed getting a project scored. The coach wrote the note to her
TA across three bubbles and ended "fill in the name and send it"; she had asked "can u help me draft a google doc".
Simulated runs asked for a launch video script and got it as a wall of bubbles. And someone who has not connected a
calendar could not be handed an event at all.

One link in the thread for each. Nothing is sent for them and no account is touched: they tap, their own app opens.
"""
from __future__ import annotations

import re

import pytest

import config
from tests.factories import make_user

TA_BODY = ("Hi Professor Chen,\n\nI'm so sorry, I overslept and missed discussion today, so I couldn't get my project "
           "scored. Could I get it scored at office hours or at the next section?\n\nThank you,\nSarah")


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "HANDOFFS_ENABLED", True)
    monkeypatch.setattr(config, "HANDOFFS_BASE_URL", "https://app.test")


def _tool(u, name, args):
    from agent_tools import dispatch_tool
    return dispatch_tool(name, args, u.id)


def _link(out: str) -> str:
    m = re.search(r"https://app\.test/h/([A-Za-z0-9_-]+)", out)
    assert m, out
    return m.group(1)


# ── a page ───────────────────────────────────────────────────────────────────

def test_a_long_answer_becomes_one_link_and_a_page_they_can_copy(db, client):
    u = make_user(db, onboarding_step=3)
    plan = ("# Monday\n- Math 3B: problem set 9, two hours\n- CS 61A: review lecture 30\n\n# Tuesday\n"
            "Practice midterm, timed.\nThen go over what you missed.")
    out = _tool(u, "make_page", {"title": "Finals week study plan", "content": plan})
    assert out.startswith("ok:") and "ONE short line" in out and "Do not paste the content" in out
    r = client.get(f"/h/{_link(out)}")
    page = r.get_data(as_text=True)
    assert r.status_code == 200 and "Finals week study plan" in page
    assert "<h2>Monday</h2>" in page and "<li>Math 3B: problem set 9, two hours</li>" in page
    assert "Practice midterm, timed.\nThen go over what you missed." in page and ">Copy<" in page
    assert "noindex" in r.headers.get("X-Robots-Tag", "") and "no-store" in r.headers.get("Cache-Control", "")


def test_what_the_coach_wrote_cannot_inject_markup(db, client):
    u = make_user(db, onboarding_step=3)
    out = _tool(u, "make_page", {"title": "<script>alert(1)</script>", "content": "- <img src=x onerror=alert(1)>\n" + "x" * 40})
    page = client.get(f"/h/{_link(out)}").get_data(as_text=True)
    assert "<script>alert(1)</script>" not in page and "<img src=x" not in page and "&lt;img src=x" in page


def test_a_short_answer_stays_in_the_thread_and_a_book_is_refused(db):
    u = make_user(db, onboarding_step=3)
    assert "short enough to just text" in _tool(u, "make_page", {"title": "x", "content": "eat more protein"})
    assert "too long for one page" in _tool(u, "make_page", {"title": "x", "content": "a" * 12001})


# ── an email draft ───────────────────────────────────────────────────────────

def test_an_email_to_a_ta_opens_in_their_own_mail_app(db, client):
    u = make_user(db, onboarding_step=3, name="Sarah")
    out = _tool(u, "draft_email", {"to": "chen@berkeley.edu", "subject": "Missed discussion today, project scoring",
                                   "body": TA_BODY})
    assert out.startswith("ok:") and "you have not sent anything" in out and "chen@berkeley.edu" in out
    page = client.get(f"/h/{_link(out)}").get_data(as_text=True)
    assert "Open in Mail" in page and "Copy message" in page and "Nothing is sent until you press send" in page
    href = re.search(r'href="(mailto:[^"]+)"', page).group(1)
    assert href.startswith("mailto:chen@berkeley.edu?subject=Missed%20discussion%20today%2C%20project%20scoring&amp;body=Hi%20Professor%20Chen")
    assert "%0A%0A" in href                                                  # the blank lines survive


def test_with_no_address_they_add_it(db, client):
    u = make_user(db, onboarding_step=3)
    out = _tool(u, "draft_email", {"subject": "Extension on problem set 9", "body": TA_BODY})
    assert "they add the recipient" in out
    page = client.get(f"/h/{_link(out)}").get_data(as_text=True)
    assert 'href="mailto:?subject=' in page and "(you add the address)" in page


def test_a_bad_address_is_refused_not_guessed(db):
    u = make_user(db, onboarding_step=3)
    out = _tool(u, "draft_email", {"to": "Professor Chen", "subject": "Hi", "body": TA_BODY})
    assert out.startswith("error:") and "Leave `to` out" in out


# ── a calendar link ──────────────────────────────────────────────────────────

def test_an_event_for_someone_with_no_calendar_connected(db, client):
    u = make_user(db, onboarding_step=3, user_timezone="America/Los_Angeles")
    out = _tool(u, "calendar_link", {"title": "Math 3B midterm", "start_local": "2026-12-09T14:00",
                                     "end_local": "2026-12-09T15:30", "location": "Chem 1179", "notes": "Bring a blue book, no notes"})
    assert out.startswith("ok:") and "Nothing is on their calendar until they tap it" in out
    token = _link(out)
    page = client.get(f"/h/{token}").get_data(as_text=True)
    assert "Wednesday, December 9, 2 pm to 3:30 pm" in page and "Chem 1179" in page
    assert "Add to Calendar" in page and "calendar.google.com/calendar/render" in page
    r = client.get(f"/h/{token}.ics")
    ics = r.get_data(as_text=True)
    assert r.status_code == 200 and r.mimetype == "text/calendar"
    assert "DTSTART:20261209T220000Z" in ics and "DTEND:20261209T233000Z" in ics            # 2 pm Pacific, in UTC
    assert "SUMMARY:Math 3B midterm" in ics and "LOCATION:Chem 1179" in ics
    assert "DESCRIPTION:Bring a blue book\\, no notes" in ics and ics.endswith("END:VCALENDAR\r\n")


def test_a_due_date_is_an_all_day_item_and_a_timed_event_defaults_to_an_hour(db, client):
    u = make_user(db, onboarding_step=3, user_timezone="America/New_York")
    due = _link(_tool(u, "calendar_link", {"title": "WRIT peer review due", "start_local": "2026-12-11"}))
    ics = client.get(f"/h/{due}.ics").get_data(as_text=True)
    assert "DTSTART;VALUE=DATE:20261211" in ics and "DTEND;VALUE=DATE:20261212" in ics
    assert "Friday, December 11" in client.get(f"/h/{due}").get_data(as_text=True)
    hour = _link(_tool(u, "calendar_link", {"title": "Office hours", "start_local": "2026-12-10T10:00"}))
    ics = client.get(f"/h/{hour}.ics").get_data(as_text=True)
    assert "DTSTART:20261210T150000Z" in ics and "DTEND:20261210T160000Z" in ics           # 10 am Eastern, one hour


@pytest.mark.parametrize("args,why", [
    ({"title": "x", "start_local": "next tuesday"}, "start_local must be"),
    ({"title": "x", "start_local": "2026-12-09T14:00", "end_local": "2026-12-09T13:00"}, "not after the start"),
    ({"title": "x", "start_local": "2026-12-09T14:00", "end_local": "2026-12-10"}, "same format"),
    ({"title": "", "start_local": "2026-12-09"}, "needs a title"),
])
def test_a_date_the_coach_got_wrong_is_refused(db, args, why):
    u = make_user(db, onboarding_step=3)
    out = _tool(u, "calendar_link", args)
    assert out.startswith("error:") and why in out


# ── the link itself ──────────────────────────────────────────────────────────

def test_the_link_is_a_random_token_and_a_wrong_one_is_nothing(db, client):
    u = make_user(db, onboarding_step=3)
    a = _link(_tool(u, "make_page", {"title": "One", "content": "x" * 60}))
    b = _link(_tool(u, "make_page", {"title": "Two", "content": "x" * 60}))
    assert a != b and len(a) >= 14 and str(u.id) not in (a[:3], b[:3])
    assert client.get("/h/notarealtoken123").status_code == 404
    assert client.get(f"/h/{a}.ics").status_code == 404                     # a page is not an event


def test_opening_it_is_recorded(db, client):
    from models import Handoff
    u = make_user(db, onboarding_step=3)
    token = _link(_tool(u, "make_page", {"title": "One", "content": "x" * 60}))
    client.get(f"/h/{token}")
    client.get(f"/h/{token}")
    db.expire_all()
    row = db.query(Handoff).filter(Handoff.token == token).one()
    assert row.opens == 2 and row.opened_at is not None and row.kind == "page"


def test_a_runaway_loop_cannot_fill_the_table(db):
    import handoffs
    u = make_user(db, onboarding_step=3)
    for i in range(handoffs.PER_DAY_MAX):
        assert _tool(u, "make_page", {"title": f"Page {i}", "content": "x" * 60}).startswith("ok:")
    assert "already made for them in the last day" in _tool(u, "make_page", {"title": "One more", "content": "x" * 60})


def test_switched_off_there_are_no_tools_and_no_pages(db, client, monkeypatch):
    import handoffs
    u = make_user(db, onboarding_step=3)
    token = _link(_tool(u, "make_page", {"title": "One", "content": "x" * 60}))
    monkeypatch.setattr(config, "HANDOFFS_ENABLED", False)
    assert handoffs.tools() == [] and client.get(f"/h/{token}").status_code == 404
    assert _tool(u, "make_page", {"title": "One", "content": "x" * 60}).startswith("error:")


def test_the_table_is_created_on_deploy_and_the_tools_are_in_the_index():
    import capability_index as ci
    import migrate
    assert any("CREATE TABLE IF NOT EXISTS handoffs" in s for s in migrate.MIGRATIONS)
    rows = {r["id"]: r for r in ci.ROWS}
    assert rows["pages"]["tools"] == ("make_page",) and rows["email_drafts"]["tools"] == ("draft_email",)
    assert rows["calendar_links"]["tools"] == ("calendar_link",) and rows["pages"]["flag"] == "HANDOFFS_ENABLED"
