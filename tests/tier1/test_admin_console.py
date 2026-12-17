"""The console redesign (2026-12-16): /admin is a Home that says what needs a human, then the
growth numbers, then today; /admin/people is everyone in one table; /admin/search feeds the
shared person search; every page shares one sidebar; the person page labels failed sends; the
old dashboard lives on at /admin/classic with its tabs in the URL."""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone

from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _msg(db, u, direction, body, minutes_ago, **kw):
    from models import Message
    m = Message(user_id=u.id, direction=direction, body=body, message_type=kw.pop("message_type", "freeform"),
                created_at=_now() - timedelta(minutes=minutes_ago), **kw)
    db.add(m)
    return m


def _section(html, title):
    i = html.index(f'class="section-title">{title}<')
    j = html.find('class="section-title"', i + 1)
    return html[i: j if j > -1 else i + 4000]


def test_home_lists_who_is_waiting_on_a_reply_and_not_who_we_answered(db, client):
    waiting = make_user(db, name="Waiting Wes")
    answered = make_user(db, name="Answered Ann")
    fresh = make_user(db, name="Fresh Fay")            # texted a minute ago: not "waiting" yet
    failed_reply = make_user(db, name="Failed Fin")    # our reply failed: still waiting
    _msg(db, waiting, "out", "how was the gym", 120)
    _msg(db, waiting, "in", "good! what should i eat tonight", 45)
    _msg(db, answered, "in", "done with legs", 40)
    _msg(db, answered, "out", "nice. logged it", 39)
    _msg(db, fresh, "in", "hey", 1)
    _msg(db, failed_reply, "in", "you there?", 30)
    _msg(db, failed_reply, "out", "yep", 29, delivery_status="failed", channel="imessage")
    db.commit()
    html = client.get("/admin").get_data(as_text=True)
    box = _section(html, "Waiting on a reply")
    assert "Waiting Wes" in box and "what should i eat tonight" in box and "/admin/user/%d#conversation" % waiting.id in box
    assert "Failed Fin" in box
    assert "Answered Ann" not in box and "Fresh Fay" not in box


def test_home_shows_failed_sends_stalls_quiet_people_and_the_waitlist(db, client):
    from models import User
    f = make_user(db, name="Flaky Flo")
    _msg(db, f, "out", "water break", 60, delivery_status="failed", channel="imessage")
    _msg(db, f, "out", "water break", 50, delivery_status="failed", channel="imessage")
    stuck = make_user(db, name="Stuck Sam", onboarding_step=1)
    stuck.created_at = _now() - timedelta(days=2)
    q = make_user(db, name="Quiet Quinn")
    _msg(db, q, "in", "see u monday", 60 * 24 * 5)
    _msg(db, q, "out", "how was the weekend", 60 * 24 * 2)
    db.add(User(phone="+15550199999", name="Wait Listed", waitlist_status="pending", onboarding_step=0))
    db.commit()
    html = client.get("/admin").get_data(as_text=True)
    assert "Flaky Flo" in _section(html, "Sends that failed")
    assert ">2<" in _section(html, "Sends that failed")
    assert "Stuck Sam" in _section(html, "Stuck in setup") and "step 1 of 3" in html
    quiet = _section(html, "Going quiet")
    assert "Quiet Quinn" in quiet and "5 days" in quiet
    assert "Wait Listed" in _section(html, "Waitlist")


def test_home_all_clear_and_growth_numbers_on_an_empty_db(client):
    r = client.get("/admin")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "Nothing needs you right now" in html
    for label in ("Engaged today", "Engaged, last 7 days", "Sign-ups, last 7 days", "API cost today", "No messages yet today.",
                  "Live people", "Stuck in setup", "Pings answered within an hour", "Meals logged today"):
        assert label in html


def test_home_feed_marks_a_failed_send(db, client):
    u = make_user(db, name="Feed Fran")
    _msg(db, u, "in", "morning", 5)
    _msg(db, u, "out", "never landed", 4, delivery_status="failed")
    db.commit()
    html = client.get("/admin").get_data(as_text=True)
    feed = html[html.index("Today's messages"):]
    assert "never landed" in feed and 'class="fd out failed"' in feed and ">failed<" in feed
    assert "Feed Fran" in _section(html, "Texted today")


def test_people_filters_by_status_and_offers_the_row_actions(db, client):
    from models import Meal, User
    live = make_user(db, name="Live Lou")
    _msg(db, live, "in", "hi", 30)
    db.add(Meal(user_id=live.id, description="eggs", calories=300, logged_at=_now(), eaten_at=_now()))
    make_user(db, name="Setup Sue", onboarding_step=1)
    db.add(User(phone="+15550188888", name="Queue Quentin", waitlist_status="pending", onboarding_step=0))
    gone = make_user(db, name="Gone Gil")
    db.commit()
    from account_lifecycle import archive_user
    archive_user(gone.id)
    html = client.get("/admin/people").get_data(as_text=True)
    assert "Live Lou" in html and "Setup Sue" in html and "setup 1/3" in html
    assert "Queue Quentin" not in html and "Gone Gil" not in html
    row = html[html.index("Live Lou"):html.index("</tr>", html.index("Live Lou"))]
    assert ">active<" in row and ">1<" in row                      # texted + one meal this week
    wl = client.get("/admin/people?status=waitlist").get_data(as_text=True)
    assert "Queue Quentin" in wl and "activate-waitlist" in wl and "remove-waitlist" in wl and "Live Lou" not in wl
    ar = client.get("/admin/people?status=archived").get_data(as_text=True)
    assert "Gone Gil" in ar and "'restore'" in ar
    assert client.get("/admin/people?status=nonsense").status_code == 200


def test_search_finds_by_name_number_and_id_including_archived(db, client):
    a = make_user(db, name="Priya Shah", full_name="Priya Shah")
    b = make_user(db, name="Old Account")
    db.commit()
    last4 = b.phone[-4:]
    from account_lifecycle import archive_user
    archive_user(b.id)
    by_name = client.get("/admin/search?q=pri").get_json()["results"]
    assert [r["id"] for r in by_name] == [a.id] and by_name[0]["url"] == f"/admin/user/{a.id}"
    by_digits = client.get(f"/admin/search?q={a.phone[-4:]}").get_json()["results"]
    assert a.id in [r["id"] for r in by_digits]
    archived = client.get(f"/admin/search?q={last4}").get_json()["results"]
    assert archived and archived[0]["status"] == "archived"
    assert client.get(f"/admin/search?q={a.id}").get_json()["results"][0]["id"] == a.id
    assert client.get("/admin/search?q=").get_json() == {"results": []}


def test_every_page_shares_the_sidebar_and_search(db, client):
    u = make_user(db, name="Shell Shay")
    db.commit()
    for path in ("/admin", "/admin/people", "/admin/system", "/admin/heartbeat", "/admin/consolidation",
                 "/admin/adoption", "/admin/insights", "/admin/referrals", f"/admin/user/{u.id}"):
        html = client.get(path).get_data(as_text=True)
        assert 'class="side"' in html and 'id="gsearch"' in html and "cued-admin-theme" in html, path
        assert 'href="/admin/retention"' in html and 'href="/admin/costs"' in html, path
    home = client.get("/admin").get_data(as_text=True)
    assert '<a class="nv here" href="/admin" aria-current="page"><span>Home</span>' in home


def test_person_page_labels_failed_sends_and_has_the_actions(db, client):
    u = make_user(db, name="Lin")
    _msg(db, u, "out", "hey Lin, it's cued", 10, delivery_status="failed", channel="imessage")
    _msg(db, u, "out", "hey Lin, it's cued", 9, delivery_status="sent", channel="sms")
    db.commit()
    html = client.get(f"/admin/user/{u.id}").get_data(as_text=True)
    assert html.count("bubble out failed") == 1
    assert "failed (imessage), never reached them" in html
    assert f'archiveUser({u.id}' in html and "showTab('brain')" in html and ">Message<" in html
    assert "if (location.hash) showTab(location.hash.slice(1));" in html


def test_classic_dashboard_still_renders_and_links_back(client):
    html = client.get("/admin/classic").get_data(as_text=True)
    assert "function showPage" in html and 'href="/admin/people"' in html and "history.replaceState" in html


def _scripts_parse(html):
    scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert scripts
    node = shutil.which("node")
    if not node:
        return
    for s in scripts:
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(s)
        r = subprocess.run([node, "--check", f.name], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-400:]


def test_the_new_pages_inline_scripts_parse(db, client):
    """A plain triple-quoted template turns a '\\n' into a real line break inside a JS string
    (the 2026-10-05 dashboard outage). Every inline script on the redesigned pages must parse."""
    u = make_user(db, name="O'Brien")
    db.commit()
    for path in ("/admin", "/admin/people", "/admin/people?status=waitlist", f"/admin/user/{u.id}", "/admin/system"):
        _scripts_parse(client.get(path).get_data(as_text=True))


def test_our_tapback_counts_as_an_answer_and_waiting_people_are_not_also_quiet(db, client):
    tapped = make_user(db, name="Tapped Tia")
    _msg(db, tapped, "in", "ok", 30)
    _msg(db, tapped, "out", "Liked “ok”", 29, message_type="reaction")
    old = make_user(db, name="Unanswered Uma")
    _msg(db, old, "in", "hello??", 60 * 24 * 4)
    db.commit()
    html = client.get("/admin").get_data(as_text=True)
    waiting = _section(html, "Waiting on a reply")
    assert "Tapped Tia" not in waiting and "Unanswered Uma" in waiting
    assert 'class="section-title">Going quiet<' not in html


def _at_local(hour, tz="America/Los_Angeles", days_ago=1):
    from zoneinfo import ZoneInfo
    d = datetime.now(ZoneInfo(tz)) - timedelta(days=days_ago)
    return d.replace(hour=hour, minute=10, second=0, microsecond=0).astimezone(timezone.utc).replace(tzinfo=None)


def test_hours_buckets_texts_by_each_persons_local_hour_and_rates_pings(db, client):
    from admin_console import hours_data
    from models import Message, get_session
    la = make_user(db, name="LA Lou", user_timezone="America/Los_Angeles")
    ny = make_user(db, name="NY Nia", user_timezone="America/New_York")
    # both text at 7 am THEIR time
    db.add(Message(user_id=la.id, direction="in", body="up", message_type="freeform", created_at=_at_local(7)))
    db.add(Message(user_id=ny.id, direction="in", body="up", message_type="freeform", created_at=_at_local(7, "America/New_York")))
    # a 9 am ping answered in 20 min, a 9 am ping never answered, an 8 pm ping answered
    for days_ago, answer in ((2, True), (3, False)):
        t = _at_local(9, days_ago=days_ago)
        db.add(Message(user_id=la.id, direction="out", body="gym today?", message_type="heartbeat", created_at=t))
        if answer:
            db.add(Message(user_id=la.id, direction="in", body="yes", message_type="freeform", created_at=t + timedelta(minutes=20)))
    db.add(Message(user_id=la.id, direction="out", body="dinner?", message_type="heartbeat", created_at=_at_local(20, days_ago=4)))
    db.add(Message(user_id=la.id, direction="in", body="tacos", message_type="freeform", created_at=_at_local(20, days_ago=4) + timedelta(minutes=5)))
    db.commit()
    s = get_session()
    try:
        d = hours_data(s, days=30)
    finally:
        s.close()
    assert d["texts"][7] == 2 and d["people"][7] == 2
    assert d["sent"][9] == 2 and d["answered"][9] == 1
    assert d["sent"][20] == 1 and d["answered"][20] == 1
    assert d["busiest"] == 7


def test_hours_page_renders_every_window_and_is_in_the_nav(db, client):
    u = make_user(db, name="Hourly Hal")
    _msg(db, u, "in", "hi", 30)
    db.commit()
    for q in ("", "?days=7", "?days=90", "?days=nope"):
        r = client.get("/admin/hours" + q)
        assert r.status_code == 200
        html = r.get_data(as_text=True)
        for label in ("Busiest hour for texts", "Best hour to ping", "Today, hour by hour", "When people text us",
                      "Day of the week × hour", "Meals logged", "Our pings, answered within an hour"):
            assert label in html, label
    assert '<a class="nv here" href="/admin/hours" aria-current="page"><span>By hour</span>' in client.get("/admin/hours").get_data(as_text=True)
    assert "Today, hour by hour" in client.get("/admin").get_data(as_text=True)
    _scripts_parse(client.get("/admin/hours").get_data(as_text=True))


def test_today_by_hour_compares_to_a_typical_day(db):
    from admin_console import today_by_hour, _now, _pt_day_start
    from models import get_session
    u = make_user(db, name="Typical Tom")
    start = _pt_day_start(_now())
    for k in range(1, 15):          # one text at the same Pacific hour on each of the last 14 days
        _msg(db, u, "in", "morning", int((_now() - (start - timedelta(days=k) + timedelta(hours=8))).total_seconds() // 60))
    db.commit()
    s = get_session()
    try:
        t = today_by_hour(s, _now())
    finally:
        s.close()
    assert t["typical"][8] == 1.0 and sum(t["typical"]) == 1.0



def test_home_opens_on_the_big_number_boxes_each_saying_what_and_why(db, client):
    u = make_user(db, name="Box Bo")
    _msg(db, u, "in", "hi", 20)
    db.commit()
    html = client.get("/admin").get_data(as_text=True)
    assert html.index('class="kpis"') < html.index("Needs attention")
    boxes = re.findall(r'<div class="kpi t-\w+">(.*?)</div></div>', html, re.S)
    assert len(boxes) == 8
    assert html.count("Why it matters:") >= 8
    assert '<div class="k-l">Live people</div><div class="k-v">1</div>' in html


def test_the_rebuilt_pages_render_with_their_boxes_and_explanations(db, client):
    from models import Meal, TokenUsage
    u = make_user(db, name="Page Pat")
    _msg(db, u, "in", "had oatmeal", 30)
    _msg(db, u, "out", "logged it", 29, message_type="reply")
    _msg(db, u, "out", "water break", 10, message_type="water_reminder", delivery_status="failed")
    db.add(Meal(user_id=u.id, description="oatmeal with berries", calories=350, protein_g=12, source="photo", logged_at=_now(), eaten_at=_now()))
    db.add(TokenUsage(user_id=u.id, model="sonnet", site="coach.get_coach_response", cost_usd=0.04, input_tokens=100,
                      cache_read_input_tokens=300, created_at=_now()))
    db.commit()
    pages = {
        "/admin/retention": ("Engaged, last 7 days", "Depth", "Engaged people per day", "Cohorts", "Engaged vs just texting"),
        "/admin/costs": ("API cost today", "Per active person, per day", "Cache hit", "coach.get_coach_response", "Page Pat"),
        "/admin/messages": ("From people today", "Failed sends, 7 days", "had oatmeal", "water_reminder", "What we send"),
        "/admin/meals": ("Meals logged today", "People logging", "oatmeal with berries", "Meals logged per day"),
    }
    for path, labels in pages.items():
        r = client.get(path)
        assert r.status_code == 200, path
        html = r.get_data(as_text=True)
        for label in labels:
            assert label in html, (path, label)
        assert "Why it matters:" in html and 'class="side"' in html, path
        _scripts_parse(html)


def test_messages_filters_search_and_pages(db, client):
    u = make_user(db, name="Feed Flo")
    for i in range(130):
        _msg(db, u, "in" if i % 2 else "out", f"line {i}", 200 - i, message_type="freeform" if i % 2 else "reply")
    _msg(db, u, "out", "never got there", 1, delivery_status="failed")
    db.commit()
    first = client.get("/admin/messages").get_data(as_text=True)
    assert first.count('class="row ') == 100 and "older →" in first
    older = re.search(r'href="(/admin/messages\?[^"]*before=\d+)"', first).group(1).replace("&amp;", "&")
    second = client.get(older).get_data(as_text=True)
    assert "← newest" in second and 0 < second.count('class="row ') <= 31
    failed = client.get("/admin/messages?who=failed").get_data(as_text=True)
    assert "never got there" in failed and failed.count('class="row ') == 1
    found = client.get("/admin/messages?q=line%2012").get_data(as_text=True)
    assert "line 12" in found and "line 13" not in found
    only_in = client.get("/admin/messages?who=in").get_data(as_text=True)
    assert 'class="row out' not in only_in


def test_heartbeat_overnight_quiet_hours_are_not_stale(db, monkeypatch):
    import config
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo
    from admin_system import _job_health
    from models import HeartbeatTick, get_session
    monkeypatch.setattr(config, "HEARTBEAT_ENABLED", True)
    monkeypatch.setattr(config, "HEARTBEAT_STANDING_QUIET_ENABLED", True)
    la = ZoneInfo("America/Los_Angeles")
    night = _dt.now(la).replace(hour=1, minute=0, second=0, microsecond=0).astimezone(timezone.utc).replace(tzinfo=None)
    last = night - timedelta(hours=3, minutes=50)          # 9:10 pm, just as quiet hours began
    db.add(HeartbeatTick(user_id=make_user(db).id, decided_at=last, spoke=False))
    db.commit()
    s = get_session()
    try:
        hb = next(j for j in _job_health(s, night) if j["name"] == "Heartbeat")
        assert hb["health"] == "QUIET HOURS"
        noon = night + timedelta(hours=11)                 # noon, last tick still 9:10 pm: really stale
        hb = next(j for j in _job_health(s, noon) if j["name"] == "Heartbeat")
        assert hb["health"] == "STALE"
    finally:
        s.close()



def test_coach_brain_is_a_tab_on_the_person_page(db, client):
    from models import TokenUsage, Workout
    u = make_user(db, name="Brainy Bea")
    db.add(TokenUsage(user_id=u.id, model="sonnet", site="coach.get_coach_response", cost_usd=1.25, created_at=_now()))
    db.add(TokenUsage(user_id=u.id, model="sonnet", site="coach.get_coach_response", cost_usd=2.00,
                      created_at=_now() - timedelta(days=45)))
    db.add(Workout(user_id=u.id, date=_now() - timedelta(days=2), workout_type="push"))
    db.add(Workout(user_id=u.id, date=_now() - timedelta(days=20), workout_type="legs"))
    _msg(db, u, "in", "5", 30)                               # used to be counted as a "rating"
    db.commit()
    # the old URL lands on the tab
    r = client.get(f"/admin/user/{u.id}/debug")
    assert r.status_code == 302 and r.headers["Location"].endswith(f"/admin/user/{u.id}#brain")
    # the tab's content: the debug body alone, no second shell
    part = client.get(f"/admin/user/{u.id}/debug?partial=1").get_data(as_text=True)
    assert "Live Coach State" in part and "Heartbeat Ticks" in part and 'class="side"' not in part and "<html" not in part
    _scripts_parse(part)
    page = client.get(f"/admin/user/{u.id}").get_data(as_text=True)
    assert 'data-tab="brain"' in page and 'id="tab-brain"' in page and f"/admin/user/{u.id}/debug?partial=1" in page
    assert "showTab('brain')" in page and f'href="/admin/user/{u.id}/debug"' not in page
    # the two cards that used to mislead
    assert "Avg Rating" not in page and "Est. Spend" not in page
    assert "API cost, last 30 days" in page and "$1.25" in page and "$3.25 all time" in page
    assert ">Workouts<" in page and "1 in the last 7 days" in page
    _scripts_parse(page)
    # opening on #brain must not run before loadBrain's state exists (a TDZ ReferenceError left it on "Loading…")
    assert page.index("let _brainLoaded") < page.index("if (location.hash) showTab(location.hash.slice(1));")
    assert client.get("/admin/user/999999/debug?partial=1").status_code == 404



def test_home_messages_meals_and_hours_refresh_in_place_people_does_not(db, client):
    u = make_user(db, name="Fresh Fiona")
    _msg(db, u, "in", "hi", 5)
    db.commit()
    for path in ("/admin", "/admin/messages", "/admin/meals", "/admin/hours"):
        html = client.get(path).get_data(as_text=True)
        assert '<body data-refresh="60">' in html and "refreshes every minute" in html, path
        assert "DOMParser" in html and "visibilitychange" in html, path
        _scripts_parse(html)
    for path in ("/admin/people", "/admin/messages?q=hi", f"/admin/user/{u.id}"):
        html = client.get(path).get_data(as_text=True)
        assert "data-refresh=" not in html, path
