"""Admin → Metrics: the people behind "Active Today" and "Engaged Today", and a message feed
that goes back further than 50 (founder, 2026-12-09: "i want to see who the recent users who
sent messages are under 'active today' and 'engaged today'", "see more recent messages").

"Today" on the page is the Pacific day. It was UTC midnight, so from 4 pm Pacific the
Active Today card dropped everyone who had texted earlier that day."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from tests.factories import make_user

_LA = ZoneInfo("America/Los_Angeles")


def _utc(dt):
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


def _pacific_midnight():
    return datetime.now(_LA).replace(hour=0, minute=0, second=0, microsecond=0)


def _card(html, label):
    i = html.index(label)
    return html[i:html.index('<div class="stat-card">', i) if '<div class="stat-card">' in html[i:] else i + 3000]


def test_active_today_names_who_texted_on_the_pacific_day_newest_first(db, client):
    from models import Message
    early = make_user(db, name="Early Bird")
    late = make_user(db, name="Late")
    yesterday = make_user(db, name="Yesterday")
    quiet = make_user(db, name="Quiet")
    start = _pacific_midnight()
    db.add_all([
        Message(user_id=early.id, direction="in", body="up", message_type="freeform", created_at=_utc(start + timedelta(seconds=1))),
        Message(user_id=late.id, direction="in", body="hey", message_type="freeform", created_at=_utc(datetime.now(_LA)) - timedelta(seconds=2)),
        Message(user_id=late.id, direction="in", body="again", message_type="freeform", created_at=_utc(datetime.now(_LA)) - timedelta(seconds=1)),
        Message(user_id=yesterday.id, direction="in", body="night", message_type="freeform", created_at=_utc(start - timedelta(minutes=1))),
        Message(user_id=quiet.id, direction="out", body="morning", message_type="heartbeat", created_at=_utc(datetime.now(_LA)) - timedelta(seconds=1)),
    ])
    db.commit()
    card = _card(client.get("/admin/classic").get_data(as_text=True), "Active Today")
    assert ">2<" in card                                          # the count is the same two people
    names = re.findall(r'<a href="/admin/user/(\d+)"[^>]*>\s*([^<]+?)\s*<span>', card)
    assert names == [(str(late.id), "Late"), (str(early.id), "Early")]      # newest first, first names
    assert 'title="2 texts today"' in card and 'title="1 text today"' in card
    assert "Yesterday" not in card and "Quiet" not in card


def test_engaged_today_names_say_what_each_person_did(db):
    from admin_engagement import engagement
    from models import get_session, Message, Meal, User
    now = _utc(datetime.now(_LA).replace(hour=19, minute=0, second=0, microsecond=0))
    logger_ = make_user(db, name="Lou Logger")
    replier = make_user(db, name="Rae")
    dead = make_user(db, name="Dee")
    db.add_all([
        Meal(user_id=logger_.id, description="eggs", calories=300, logged_at=now - timedelta(hours=2), eaten_at=now - timedelta(hours=2), source="text"),
        Message(user_id=logger_.id, direction="in", body="eggs", message_type="freeform", created_at=now - timedelta(hours=2)),
        Message(user_id=replier.id, direction="out", body="u up?", message_type="heartbeat", created_at=now - timedelta(minutes=33)),
        Message(user_id=replier.id, direction="in", body="ya", message_type="freeform", created_at=now - timedelta(minutes=30)),
    ])
    db.commit()
    s = get_session()
    try:
        e = engagement(s, s.query(User).all(), s.query(Message).all(), now=now)
    finally:
        s.close()
    people = e["today_people"]
    assert [p["name"] for p in people] == ["Rae", "Lou"]                    # newest first; Dee did nothing
    rae, lou = people
    assert lou["core"] and lou["engaged"] and lou["texted"]
    assert rae["texted"] and not rae["engaged"] and not rae["core"]         # answered a ping: texted, not engaged
    assert lou["at"] == "5:00 PM" and rae["at"] == "6:30 PM"                # the console's clock, Pacific
    assert e["today"]["engaged"] == sum(1 for p in people if p["engaged"]) == 1
    assert dead.id not in [p["id"] for p in people]


def test_engaged_today_card_lists_only_the_engaged(db, client):
    from models import Message, Meal
    now = _utc(datetime.now(_LA)) - timedelta(seconds=1)
    lou = make_user(db, name="Lou")
    rae = make_user(db, name="Rae")
    db.add_all([
        Meal(user_id=lou.id, description="eggs", calories=300, logged_at=now, eaten_at=now, source="text"),
        Message(user_id=rae.id, direction="out", body="u up?", message_type="heartbeat", created_at=now - timedelta(seconds=30)),
        Message(user_id=rae.id, direction="in", body="ya", message_type="freeform", created_at=now),
    ])
    db.commit()
    card = _card(client.get("/admin/classic").get_data(as_text=True), "Engaged Today")
    assert f'/admin/user/{lou.id}' in card and "logged ·" in card
    assert f'/admin/user/{rae.id}' not in card                             # texted only: under Active Today, not here


def test_the_feeds_go_back_past_fifty_and_can_show_only_what_users_sent(db, client):
    from models import Message
    u = make_user(db, name="Chatty")
    t0 = _utc(datetime.now(_LA)) - timedelta(hours=3)
    db.add_all([Message(user_id=u.id, direction="in" if i % 3 == 0 else "out", body=f"line {i}", message_type="freeform",
                        created_at=t0 + timedelta(seconds=i)) for i in range(130)])
    db.commit()
    html = client.get("/admin/classic").get_data(as_text=True)
    feed = html[html.index('data-feed="activity"'):]
    feed = feed[:feed.index("</div>\n  </div>\n</div>")] if "</div>\n  </div>\n</div>" in feed else feed
    assert feed.count('class="msg-item"') >= 130                            # every row is on the page (was 50)
    assert 'data-dir="in"' in feed and 'data-dir="out"' in feed
    assert html.count('data-feed-filter="in"') == 2 and "From users only" in html
    assert "line 0<" in feed or "line 0\n" in feed or "line 0 " in feed     # the oldest of the 130 is there


def test_empty_page_still_renders(db, client):
    html = client.get("/admin/classic").get_data(as_text=True)
    assert "Active Today" in html and "Engaged Today" in html and "No messages yet." in html
