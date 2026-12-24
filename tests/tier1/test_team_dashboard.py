"""The team dashboard (2026-12-22): /greenroom (not /team: the founder wants it out of the way)
is the cued team's own surface. Each teammate has a
login the founder hands out at /admin/team; it opens counts and charts and nothing about any one
person. These tests hold the two promises the founder made the team dashboard on: no texts (or
names, numbers, emails) ever reach a /greenroom page, and nothing there can touch a user."""
from __future__ import annotations

import base64
import re
from datetime import datetime, timedelta, timezone

import pytest

from tests.factories import make_user

PASSWORD = "correct horse battery"


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    import config
    import team_auth
    import team_metrics
    import umami
    monkeypatch.setattr(team_auth, "HASH_METHOD", "pbkdf2:sha256:1000")     # the real cost is 600k rounds a check
    monkeypatch.setattr(config, "TEAM_DASHBOARD_ENABLED", True)
    monkeypatch.setattr(config, "UMAMI_API_KEY", "")
    monkeypatch.setattr(config, "UMAMI_SHARE_URL", "")
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "", raising=False)
    team_auth._FAILS.clear()
    team_metrics.clear_cache()
    umami.clear_cache()
    yield
    team_auth._FAILS.clear()
    team_metrics.clear_cache()
    umami.clear_cache()


def _member(db, email="maya@cued.fit", name="Maya", password=PASSWORD):
    import team_auth
    member, token = team_auth.invite(db, email, name)
    if password:
        member, problem = team_auth.accept_invite(db, token, password)
        assert problem is None
    return member


def _sign_in(client, email="maya@cued.fit", password=PASSWORD, **kw):
    return client.post("/greenroom/login", data={"email": email, "password": password}, **kw)


def _msg(db, u, direction, body, days_ago, **kw):
    from models import Message
    db.add(Message(user_id=u.id, direction=direction, body=body, message_type=kw.pop("message_type", "freeform"),
                   created_at=_now() - timedelta(days=days_ago), **kw))


# ── signing in ────────────────────────────────────────────────────────────────

def test_signed_out_every_page_goes_to_the_sign_in_screen(client):
    for path in ("/greenroom", "/greenroom/product", "/greenroom/website"):
        r = client.get(path)
        assert r.status_code == 302 and r.headers["Location"].startswith("/greenroom/login"), path
    assert client.get("/greenroom/product?days=7").headers["Location"] == "/greenroom/login?next=/greenroom/product?days=7"
    page = client.get("/greenroom/login")
    html = page.get_data(as_text=True)
    assert page.status_code == 200 and 'name="email"' in html and 'name="password"' in html
    assert "cued-lock.jpg" in html and "team only." in html
    assert page.headers["Cache-Control"] == "no-store" and page.headers["X-Frame-Options"] == "DENY"
    assert "noindex" in page.headers["X-Robots-Tag"]


def test_a_teammate_sets_their_own_password_from_the_link_and_it_works_once(db, client):
    import team_auth
    member, token = team_auth.invite(db, "  Maya@Cued.fit ", "Maya")
    assert member.email == "maya@cued.fit" and member.password_hash is None
    assert token not in (member.invite_token_hash or "")            # only its hash is stored

    form = client.get(f"/greenroom/join/{token}")
    assert form.status_code == 200 and "welcome, maya." in form.get_data(as_text=True)
    assert form.headers["Referrer-Policy"] == "no-referrer"         # the link's token never rides a Referer

    mismatch = client.post(f"/greenroom/join/{token}", data={"password": PASSWORD, "confirm": "something else 123"})
    assert mismatch.status_code == 400 and "didn&#39;t match" in mismatch.get_data(as_text=True)
    short = client.post(f"/greenroom/join/{token}", data={"password": "short", "confirm": "short"})
    assert short.status_code == 400 and "at least 10" in short.get_data(as_text=True)

    done = client.post(f"/greenroom/join/{token}", data={"password": PASSWORD, "confirm": PASSWORD})
    assert done.status_code == 302 and done.headers["Location"] == "/greenroom"
    assert client.get("/greenroom").status_code == 200                   # signed in straight away

    again = client.get(f"/greenroom/join/{token}")                       # used: the link is dead
    assert again.status_code == 404 and "stopped working" in again.get_data(as_text=True)
    db.expire_all()
    stored = db.get(type(member), member.id)
    assert stored.invite_token_hash is None and PASSWORD not in stored.password_hash


def test_sign_in_cookie_is_http_only_lax_and_scoped_to_team(db, client):
    _member(db)
    r = _sign_in(client)
    assert r.status_code == 302 and r.headers["Location"] == "/greenroom"
    cookie = r.headers["Set-Cookie"]
    assert cookie.startswith("cued_team=") and "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Path=/greenroom" in cookie
    from models import TeamSession
    row = db.query(TeamSession).one()
    token = cookie.split("=", 1)[1].split(";")[0]
    assert token not in row.token_hash and len(row.token_hash) == 64     # the table keeps a hash, not the token


def test_wrong_password_and_unknown_email_get_the_same_answer(db, client):
    _member(db)
    wrong = _sign_in(client, password="not the password")
    unknown = _sign_in(client, email="nobody@cued.fit")
    assert wrong.status_code == unknown.status_code == 401
    for r in (wrong, unknown):
        assert "don&#39;t match" in r.get_data(as_text=True)
    assert client.get("/greenroom").status_code == 302


def test_too_many_wrong_tries_locks_the_form_even_for_the_right_password(db, client, monkeypatch):
    import config
    monkeypatch.setattr(config, "ADMIN_AUTH_MAX_FAILS", 3)
    _member(db)
    for _ in range(3):
        assert _sign_in(client, password="guess guess guess").status_code == 401
    locked = _sign_in(client)
    assert locked.status_code == 429 and "Too many tries" in locked.get_data(as_text=True)
    assert client.get("/greenroom").status_code == 302


def test_sign_out_ends_the_session_on_the_server(db, client):
    from models import TeamSession
    _member(db)
    _sign_in(client)
    assert db.query(TeamSession).count() == 1
    out = client.post("/greenroom/logout")
    assert out.status_code == 302 and out.headers["Location"] == "/greenroom/login"
    assert db.query(TeamSession).count() == 0
    assert client.get("/greenroom").status_code == 302


def test_removing_access_signs_them_out_at_once_and_blocks_sign_in(db, client):
    import team_auth
    member = _member(db)
    _sign_in(client)
    assert client.get("/greenroom").status_code == 200
    team_auth.set_disabled(db, member.id, True)
    assert client.get("/greenroom").status_code == 302
    assert _sign_in(client).status_code == 401
    team_auth.set_disabled(db, member.id, False)
    assert _sign_in(client).status_code == 302


def test_a_form_posted_from_another_site_is_refused(db, client):
    _member(db)
    r = _sign_in(client, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    assert _sign_in(client, headers={"Origin": "http://localhost"}).status_code == 302


def test_switched_off_every_team_page_is_a_404(db, client, monkeypatch):
    import config
    _member(db)
    monkeypatch.setattr(config, "TEAM_DASHBOARD_ENABLED", False)
    for path in ("/greenroom", "/greenroom/login", "/greenroom/product", "/greenroom/website"):
        assert client.get(path).status_code == 404, path


# ── the two promises ───────────────────────────────────────────────────────────

def test_no_page_shows_a_text_a_name_a_number_or_an_email(db, client):
    from models import Meal
    u = make_user(db, name="Zephyrine Quillfeather", full_name="Zephyrine Q. Quillfeather", email="zeph@example.edu",
                  phone="+15105550142", signup_source="hero")
    _msg(db, u, "in", "my knee has been hurting since tuesday xyzzy", 2)
    _msg(db, u, "out", "sorry to hear that plugh, lets swap squats", 2)
    db.add(Meal(user_id=u.id, description="grandmas secret frotz casserole", calories=640, logged_at=_now() - timedelta(days=2)))
    db.commit()
    _member(db)
    _sign_in(client)
    for path in ("/greenroom", "/greenroom/product", "/greenroom/website", "/greenroom?days=7", "/greenroom/product?days=84"):
        r = client.get(path)
        html = r.get_data(as_text=True)
        assert r.status_code == 200, path
        for secret in ("Zephyrine", "Quillfeather", "zeph@example.edu", "5105550142", "0142", "xyzzy", "plugh", "frotz"):
            assert secret not in html, f"{secret!r} leaked on {path}"
        assert "/admin" not in html, f"{path} links into the admin console"


def test_nothing_under_team_can_write_except_signing_in_and_out(_appmod):
    writes = {r.rule for r in _appmod.app.url_map.iter_rules()
              if r.rule.startswith("/greenroom") and r.methods & {"POST", "PUT", "PATCH", "DELETE"}}
    assert writes == {"/greenroom/login", "/greenroom/logout", "/greenroom/join/<token>"}


def test_the_metrics_module_never_selects_the_private_columns():
    """The guard on the source itself: team_metrics names every column it reads, and none of
    them is a message's words or anything that says who a person is."""
    import team_metrics
    src = open(team_metrics.__file__).read()
    for column in ("Message.body", "User.name", "User.full_name", "User.phone", "User.email", "Meal.description",
                   "session.query(User)", "session.query(Message)"):
        assert column not in src, column


def test_a_team_login_opens_nothing_in_the_admin_console(db, client, monkeypatch):
    import config
    _member(db)
    _sign_in(client)
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "founder-only")
    for path in ("/admin", "/admin/people", "/admin/team", "/admin/messages"):
        assert client.get(path).status_code == 401, path
    basic = {"Authorization": "Basic " + base64.b64encode(f"maya@cued.fit:{PASSWORD}".encode()).decode()}
    assert client.get("/admin", headers=basic).status_code == 401       # their team password is not the admin one
    assert client.post("/admin/team/invite", data={"email": "x@cued.fit", "name": "X"}).status_code == 401
    assert client.get("/greenroom").status_code == 200


# ── the numbers ────────────────────────────────────────────────────────────────

def test_snapshot_counts_people_texts_meals_and_sign_ups_for_whole_days(db):
    import team_metrics
    from models import Meal, User
    now = _now()
    loyal = make_user(db, name="A", signup_source="hero")
    loyal.created_at = now - timedelta(days=3)
    pinged = make_user(db, name="B", signup_source="nav")              # only ever answers our pings
    pinged.created_at = now - timedelta(days=3)
    stuck = make_user(db, name="C", onboarding_step=1, signup_source="hero")
    stuck.created_at = now - timedelta(days=2)
    old = make_user(db, name="D")
    old.created_at = now - timedelta(days=200)
    gone = make_user(db, name="E")
    gone.created_at = now - timedelta(days=3)
    gone.archived_at = now - timedelta(days=1)
    db.add(User(phone="+15550190001", name="F", waitlist_status="pending", onboarding_step=0, created_at=now - timedelta(days=2)))
    _msg(db, loyal, "in", "logged lunch", 2)                           # unprompted: engaged
    _msg(db, loyal, "out", "got it", 2)
    _msg(db, loyal, "in", "", 2, message_type="reaction")              # a tapback is not a text
    _msg(db, loyal, "out", "this one never arrived", 2, delivery_status="failed")
    db.add(Meal(user_id=loyal.id, description="x", logged_at=now - timedelta(days=2)))
    from models import Message
    ping_at = now - timedelta(days=2, minutes=30)
    db.add(Message(user_id=pinged.id, direction="out", body="water?", message_type="water_reminder", created_at=ping_at))
    db.add(Message(user_id=pinged.id, direction="in", body="ok", message_type="freeform", created_at=ping_at + timedelta(minutes=5)))
    _msg(db, gone, "in", "hello", 2)                                   # archived: counted nowhere
    db.commit()

    s = team_metrics.snapshot(7, now=now)
    assert s["people"] == {"live": 4, "active": 2, "quiet": 1, "setup": 1, "waitlist": 1}
    assert s["engaged"]["n"] == 1 and s["engaged"]["logged"] == 1 and s["engaged"]["of"] == 4      # answering a ping isn't engaged
    assert sum(s["engaged"]["series"]) == 1 and len(s["engaged"]["series"]) == 7
    assert s["texts_in"]["n"] == 2 and s["texts_out"]["n"] == 2                                   # no tapback, no failed send, no archived
    assert s["meals"]["n"] == 1 and sum(s["meals"]["series"]) == 1
    assert s["signups"]["n"] == 4 and s["signups"]["prev"] == 0                                   # A, B, C and the waitlister; not D (old), not E (archived)
    assert {r["label"]: r["count"] for r in s["signups"]["sources"]} == {"hero": 2, "nav": 1, "not recorded": 1}
    assert [f["count"] for f in s["funnel"]] == [4, 2, 2, 1, 0]
    assert s["day_keys"][-1] < s["today_key"] and len(s["day_keys"]) == 7                         # whole days, ending yesterday

    flat = repr(s)
    assert "logged lunch" not in flat and "water?" not in flat


def test_range_is_one_of_the_three_offered():
    import team_metrics
    assert [team_metrics.clamp_range(v) for v in ("7", "30", "84", "365", "abc", None)] == [7, 30, 84, 30, 30, 30]


def test_pages_draw_the_numbers_with_a_table_for_every_chart(db, client):
    u = make_user(db, name="A", signup_source="hero")
    u.created_at = _now() - timedelta(days=2)
    _msg(db, u, "in", "hi", 2)
    db.commit()
    _member(db, name="Maya Lin")
    _sign_in(client)
    home = client.get("/greenroom?days=7").get_data(as_text=True)
    assert "how cued is doing." in home and "Today so far" in home and "Maya Lin" in home
    assert "People engaged, last 7 days" in home and "From sign-up to using it" in home
    assert home.count("data-chart=") == home.count("Show as table") >= 2
    assert 'href="/greenroom/product?days=7"' in home                       # the range follows you between pages
    product = client.get("/greenroom/product").get_data(as_text=True)
    assert "what people do with it." in product and "Who comes back" in product and "Texts each day" in product
    site = client.get("/greenroom/website").get_data(as_text=True)
    assert "site traffic isn&#39;t connected yet." in site and "Which button they signed up from" in site and "hero" in site


def test_a_chart_label_cannot_inject_markup(db, client):
    u = make_user(db, name="A", signup_source='<img src=x onerror=alert(1)>')
    u.created_at = _now() - timedelta(days=2)
    db.commit()
    _member(db)
    _sign_in(client)
    html = client.get("/greenroom/website").get_data(as_text=True)
    assert "<img src=x" not in html and "&lt;img src=x" in html


# ── the website numbers (Umami) ────────────────────────────────────────────────

class _Resp:
    def __init__(self, data, status=200):
        self._data, self.status_code = data, status

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(response=self)


def _umami_stub(monkeypatch, *, fail=False, old_shape=False, share=None):
    import config
    import umami
    calls = []

    def get(url, params=None, headers=None, timeout=None):
        calls.append((url, dict(params or {}), dict(headers or {})))
        if fail:
            return _Resp({}, 503)
        kind = (params or {}).get("type")
        if url.endswith("/stats"):
            if old_shape:
                return _Resp({k: {"value": v, "prev": v // 2} for k, v in
                              {"pageviews": 300, "visitors": 120, "visits": 150, "bounces": 60, "totaltime": 9000}.items()})
            return _Resp({"pageviews": 300, "visitors": 120, "visits": 150, "bounces": 60, "totaltime": 9000,
                          "comparison": {"pageviews": 200, "visitors": 100, "visits": 100, "bounces": 50, "totaltime": 4000}})
        if url.endswith("/pageviews"):
            day = umami.window(7)[0].strftime("%Y-%m-%d")
            return _Resp({"pageviews": [{"x": f"{day} 00:00:00", "y": 40}], "sessions": [{"x": f"{day}T00:00:00Z", "y": 22}]})
        if url.endswith("/event-data/values"):
            if params["eventName"] == "signup-step":
                return _Resp([{"value": "phone", "total": 30}, {"value": "name", "total": 41}, {"value": "consent", "total": 12}])
            if params["eventName"] == "qr-scan":        # five printed posters and two shared links
                return _Resp([{"value": "poster-gym", "total": 38}, {"value": "poster-partner", "total": 99}, {"value": "ig", "total": 8},
                              {"value": "poster-food", "total": 33}, {"value": "poster-plan", "total": 54}, {"value": "linkedin", "total": 2},
                              {"value": "poster-school", "total": 1}])
            if params["eventName"] == "signup-submit":
                return _Resp([{"value": "poster-partner", "total": 9}, {"value": "poster-plan", "total": 5}, {"value": "poster-food", "total": 4}])
            return _Resp([{"value": "hero", "total": 33}, {"value": "nav", "total": 8}])
        if kind == "path" and old_shape:
            return _Resp({"error": "bad type"}, 400)
        if kind in ("path", "url"):
            return _Resp([{"x": "/", "y": 210}, {"x": "/privacy.html", "y": 9}])
        if kind == "referrer":
            return _Resp([{"x": "instagram.com", "y": 44}, {"x": None, "y": 3}])
        if kind == "country":
            return _Resp([{"x": "US", "y": 100}, {"x": "ZZ", "y": 2}])
        if kind == "device":
            return _Resp([{"x": "mobile", "y": 90}, {"x": "desktop", "y": 30}])
        if kind == "event":
            return _Resp([{"x": "signup-open", "y": 41}, {"x": "signup-submit", "y": 12}, {"x": "signup-step", "y": 300}])
        return _Resp([])

    if share is not None:
        # The share link's own plumbing: the code is traded for a token where Umami serves it
        # (here the second place tried), and every read carries that token.
        answer = get

        def get(url, params=None, headers=None, timeout=None):  # noqa: F811
            if "/share/" in url:
                calls.append((url, dict(params or {}), dict(headers or {})))
                if share.get("dead") or not url.startswith("https://cloud.umami.is/analytics/eu/api/share/"):
                    return _Resp({"error": {"message": "Not found"}}, 404)
                share["trades"] = share.get("trades", 0) + 1
                return _Resp({"shareId": "s1", "websiteId": "site-9", "token": f"tok-{share['trades']}"})
            if (headers or {}).get("x-umami-share-token") in share.get("refuse", ()):
                calls.append((url, dict(params or {}), dict(headers or {})))
                return _Resp({"error": "unauthorized"}, 401)
            return answer(url, params=params, headers=headers, timeout=timeout)

        monkeypatch.setattr(config, "UMAMI_SHARE_URL", "https://cloud.umami.is/share/AbCdEf123456/cued.fit")
    else:
        monkeypatch.setattr(config, "UMAMI_API_KEY", "key-123")
    monkeypatch.setattr(umami.requests, "get", get)
    return calls


def test_umami_is_not_asked_without_a_key():
    import umami
    assert umami.site_report(7) == {"connected": False, "ok": False}


def test_umami_report_reads_totals_series_lists_and_the_sign_up_events(monkeypatch):
    import umami
    calls = _umami_stub(monkeypatch)
    r = umami.site_report(7)
    assert r["ok"] and r["connected"] and not r["errors"]
    assert (r["visitors"], r["visits"], r["views"]) == (120, 150, 300)
    assert r["bounce_rate"] == 40 and r["visit_seconds"] == 60
    assert r["prev"]["visitors"] == 100 and r["prev"]["bounce_rate"] == 50 and r["prev"]["visit_seconds"] == 40
    assert r["views_by_day"][0] == 40 and r["visits_by_day"][0] == 22 and len(r["visits_by_day"]) == 7
    assert r["pages"][0] == {"label": "/", "count": 210}
    assert [x["label"] for x in r["referrers"]] == ["instagram.com", "Direct or unknown"]
    assert [x["label"] for x in r["countries"]] == ["United States", "ZZ"]
    assert r["events"]["signup-open"] == 41 and r["events"]["signup-submit"] == 12
    assert [x["label"] for x in r["steps"]] == ["name", "phone", "consent"]            # most answered first: the order of the form
    url, params, headers = calls[0]
    assert "/websites/ddb5f65b-1a10-4c50-a155-46ba8095639f/" in url and headers["Authorization"] == "Bearer key-123"
    assert params["endAt"] - params["startAt"] == 7 * 86400 * 1000 - 1                 # seven whole days

    n = len(calls)
    assert umami.site_report(7) is r and len(calls) == n                               # cached, not asked again


def test_share_link_is_read_only_when_it_is_a_real_https_share_link(monkeypatch):
    import config
    import umami
    for link, want in (
        ("https://cloud.umami.is/share/AbCdEf123456/cued.fit", ("https://cloud.umami.is", "AbCdEf123456")),
        ("  https://cloud.umami.is/share/AbCdEf123456  ", ("https://cloud.umami.is", "AbCdEf123456")),
        ("https://stats.example.org:8443/share/AbCdEf123456/site?x=1", ("https://stats.example.org:8443", "AbCdEf123456")),
        ("http://cloud.umami.is/share/AbCdEf123456/cued.fit", None),          # not over plain http
        ("https://cloud.umami.is/websites/AbCdEf123456", None),
        ("https://cloud.umami.is/share/short/cued.fit", None),
        ("AbCdEf123456", None), ("", None),
    ):
        monkeypatch.setattr(config, "UMAMI_SHARE_URL", link)
        assert umami.share_link() == want, link
        assert umami.configured() is bool(want)
    monkeypatch.setattr(config, "UMAMI_SHARE_URL", "https://cloud.umami.is/share/AbCdEf123456/cued.fit")
    assert umami.mode() == "share"
    monkeypatch.setattr(config, "UMAMI_API_KEY", "key-123")
    assert umami.mode() == "key"                                               # a key is the published way in: it wins


def test_umami_report_through_the_share_link(db, client, monkeypatch):
    import umami
    share = {}
    calls = _umami_stub(monkeypatch, share=share)
    r = umami.site_report(7)
    assert r["ok"] and r["connected"] and not r["errors"]
    assert (r["visitors"], r["visits"], r["views"]) == (120, 150, 300) and r["prev"]["visitors"] == 100
    assert [x["label"] for x in r["steps"]] == ["name", "phone", "consent"]
    trades = [c for c in calls if "/share/" in c[0]]
    assert [c[0] for c in trades] == ["https://cloud.umami.is/analytics/us/api/share/AbCdEf123456",
                                      "https://cloud.umami.is/analytics/eu/api/share/AbCdEf123456"]
    assert share["trades"] == 1                                                # one token for all eleven reads
    reads = [c for c in calls if "/share/" not in c[0]]
    assert len(reads) == 11
    for url, _params, headers in reads:
        assert url.startswith("https://cloud.umami.is/analytics/eu/api/websites/site-9/"), url
        assert headers["x-umami-share-token"] == "tok-1" and headers["x-umami-share-context"] == "1"
        assert "Authorization" not in headers and "x-umami-api-key" not in headers
    _member(db)
    _sign_in(client)
    html = client.get("/greenroom/website?days=7").get_data(as_text=True)
    assert "Visitors, last 7 days" in html and "instagram.com" in html and "AbCdEf123456" not in html

    umami._cache.clear()                                                       # next report: the token is reused,
    assert umami.site_report(7)["ok"] and share["trades"] == 1                 # and asked for where it was found
    assert len([c for c in calls if "/share/" in c[0]]) == 2


def test_a_refused_share_token_is_traded_in_again(monkeypatch):
    import umami
    share = {"refuse": {"tok-1"}}
    _umami_stub(monkeypatch, share=share)
    assert umami.site_report(7)["ok"] is False and share["trades"] == 1        # just traded: not traded again at once
    umami._cache.clear()
    umami._share["at"] -= umami.SHARE_RETRY_S + 1
    r = umami.site_report(7)
    assert r["ok"] and share["trades"] == 2 and r["visitors"] == 120           # a new token, and the reads go through


def test_a_dead_share_link_leaves_the_page_standing(db, client, monkeypatch):
    import umami
    _umami_stub(monkeypatch, share={"dead": True})
    r = umami.site_report(7)
    assert r["connected"] and r["ok"] is False
    _member(db)
    _sign_in(client)
    page = client.get("/greenroom/website?days=7")
    assert page.status_code == 200 and "couldn't reach the site's analytics" in page.get_data(as_text=True).replace("&#39;", "'")
    assert client.get("/greenroom?days=7").status_code == 200


def test_umami_older_shapes_are_read_too(monkeypatch):
    import umami
    _umami_stub(monkeypatch, old_shape=True)
    r = umami.site_report(7)
    assert r["visitors"] == 120 and r["prev"]["visitors"] == 60                        # totals as {value, prev}
    assert r["pages"][0]["label"] == "/"                                               # `path` refused, `url` asked instead


def test_umami_down_leaves_the_page_standing(db, client, monkeypatch):
    import umami
    _umami_stub(monkeypatch, fail=True)
    assert umami.site_report(7)["ok"] is False
    _member(db)
    _sign_in(client)
    r = client.get("/greenroom/website?days=7")
    assert r.status_code == 200 and "couldn&#39;t reach the site&#39;s analytics." in r.get_data(as_text=True)
    assert client.get("/greenroom?days=7").status_code == 200


def test_website_page_with_umami_connected(db, client, monkeypatch):
    _umami_stub(monkeypatch)
    u = make_user(db, name="A", signup_source="hero")
    u.created_at = _now() - timedelta(days=2)
    db.commit()
    _member(db)
    _sign_in(client)
    html = client.get("/greenroom/website?days=7").get_data(as_text=True)
    for text in ("Visitors, last 7 days", "instagram.com", "Where the sign-up loses people", "From a visit to an account",
                 "United States", "20% vs the 7 days before"):
        assert text in html, text
    home = client.get("/greenroom?days=7").get_data(as_text=True)
    assert "From the website" in home and "Opened the sign-up" in home


def test_the_top_four_posters_are_on_the_home_page(db, client, monkeypatch):
    """Founder, 2026-12-24: "put the top 4 on the team access page". The printed posters land on cued.fit as
    ?src=poster-<name>; the home page ranks them by scans and says how many of those sent the sign-up."""
    import umami
    _umami_stub(monkeypatch)
    _member(db)
    _sign_in(client)
    rows = umami.posters(umami.site_report(7))
    assert [(r["label"], r["count"], r["signups"]) for r in rows] == [
        ("partner", 99, 9), ("plan", 54, 5), ("gym", 38, 0), ("food", 33, 4)]        # the fifth poster and the links are left out
    home = client.get("/greenroom?days=7").get_data(as_text=True)
    assert "Posters" in home and "9 signed up" in home and "no sign-ups" in home
    assert "school" not in home and "linkedin" not in home and "poster-partner" not in home
    assert home.index("partner") < home.index("plan") < home.index("food")          # most scanned first
    # Umami down: the home page stands, without the card.
    umami.clear_cache()
    _umami_stub(monkeypatch, fail=True)
    home = client.get("/greenroom?days=7").get_data(as_text=True)
    assert "Posters" not in home and umami.posters({"ok": False}) == []


def test_change_line_says_the_old_number_when_a_percentage_would_be_silly():
    import team_ui
    assert "25% vs the 30 days before" in team_ui.delta(125, 100, 30)
    huge = team_ui.delta(1206, 32, 84)
    assert "from 32 in the 12 weeks before" in huge and "%" not in huge
    assert "from none in the 7 days before" in team_ui.delta(4, 0, 7)
    assert "same as the 7 days before" in team_ui.delta(4, 4, 7)
    assert "6 pts vs the 30 days before" in team_ui.delta(44, 50, 30, good="down", unit="pts")
    assert team_ui.pct(1, 373) == "<1%" and team_ui.pct(0, 373) == "0%" and team_ui.pct(357, 373) == "96%"


def test_day_labels_thin_out_for_a_phone():
    import team_ui
    html = team_ui._x_labels([f"Dec {i}" for i in range(1, 31)], lambda i: i / 29)
    assert html.count("<span") == 6 and html.count("thin") == 3
    assert 'class="last"' in html          # the newest day always keeps its label


def test_the_address_is_not_one_anyone_would_guess(client, db):
    import config
    assert config.TEAM_DASHBOARD_PATH == "/greenroom"
    for path in ("/team", "/team/login", "/team/product", "/team/website", "/team/font/outfit.ttf", "/dashboard"):
        assert client.get(path).status_code == 404, path
    _member(db)
    _sign_in(client)
    for path in ("/greenroom", "/greenroom/product", "/greenroom/website"):
        r = client.get(path)
        assert r.status_code == 200 and "noindex" in r.headers.get("X-Robots-Tag", ""), path
        assert 'href="/team' not in r.get_data(as_text=True) and 'action="/team' not in r.get_data(as_text=True)
    assert client.get("/greenroom/font/outfit.ttf").status_code == 200


# ── the founder's side ─────────────────────────────────────────────────────────

def test_founder_adds_a_teammate_and_gets_a_link_shown_once(db, client):
    from models import TeamMember
    page = client.get("/admin/team")
    assert page.status_code == 200 and "No one has a team login yet." in page.get_data(as_text=True)
    assert 'href="/admin/team"' in client.get("/admin").get_data(as_text=True)          # it is in the sidebar

    bad = client.post("/admin/team/invite", data={"email": "not-an-email", "name": "Sam"})
    assert bad.status_code == 400 and db.query(TeamMember).count() == 0

    made = client.post("/admin/team/invite", data={"email": "Sam@cued.fit", "name": "Sam"})
    html = made.get_data(as_text=True)
    link = re.search(r'value="(http://localhost/greenroom/join/[\w-]+)"', html).group(1)
    assert "Link for Sam" in html and "link made, not used yet" in html and made.headers["Cache-Control"] == "no-store"
    assert link.rsplit("/", 1)[1] not in client.get("/admin/team").get_data(as_text=True)   # gone on the next load

    path = link.replace("http://localhost", "")
    assert client.post(path, data={"password": PASSWORD, "confirm": PASSWORD}).status_code == 302
    assert "signed in" in client.get("/admin/team").get_data(as_text=True)


def test_founder_removes_access_and_makes_a_new_link(db, client):
    from models import TeamMember, TeamSession
    member = _member(db, "sam@cued.fit", "Sam")
    _sign_in(client, "sam@cued.fit")
    assert client.get("/greenroom").status_code == 200

    fresh = client.post(f"/admin/team/{member.id}/link")                                 # forgot their password
    new_path = re.search(r'value="http://localhost(/greenroom/join/[\w-]+)"', fresh.get_data(as_text=True)).group(1)
    assert client.get("/greenroom").status_code == 200                                        # old password and session hold until it's used
    assert client.post(new_path, data={"password": "a brand new one 42", "confirm": "a brand new one 42"}).status_code == 302
    assert _sign_in(client, "sam@cued.fit").status_code == 401 and _sign_in(client, "sam@cued.fit", "a brand new one 42").status_code == 302

    gone = client.post(f"/admin/team/{member.id}/remove")
    assert gone.status_code == 302 and db.query(TeamSession).count() == 0
    assert client.get("/greenroom").status_code == 302 and "access removed" in client.get("/admin/team").get_data(as_text=True)
    assert client.post(f"/admin/team/{member.id}/link").status_code == 404              # no link for someone removed
    client.post(f"/admin/team/{member.id}/restore")
    db.expire_all()
    assert db.get(TeamMember, member.id).disabled_at is None
    assert client.post("/admin/team/invite", data={"email": "x@cued.fit", "name": "X"},
                       headers={"Origin": "https://evil.example"}).status_code == 403


def test_a_replaced_link_never_locks_the_teammate_out(db, client, monkeypatch):
    """What happened to the first teammate to join (2026-12-23): she opened a link a newer one
    had replaced, the "stopped working" page was counted as a wrong try each time, four sign-in
    tries with no password yet made ten, and then her good link said "slow down" as well."""
    import config
    import team_auth
    monkeypatch.setattr(config, "ADMIN_AUTH_MAX_FAILS", 10)
    made = client.post("/admin/team/invite", data={"email": "sarah@cued.fit", "name": "Sarah"})
    old = re.search(r'value="http://localhost(/greenroom/join/[\w-]+)"', made.get_data(as_text=True)).group(1)
    member_id = db.query(__import__("models").TeamMember).one().id
    assert client.get(old).status_code == 200                                            # she has the form open
    newer = client.post(f"/admin/team/{member_id}/link")                                 # ...and the founder makes another
    new = re.search(r'value="http://localhost(/greenroom/join/[\w-]+)"', newer.get_data(as_text=True)).group(1)
    assert "only link that works for Sarah now" in newer.get_data(as_text=True)

    for _ in range(4):                                                                   # her form, and reloads of it
        dead = client.post(old, data={"password": PASSWORD, "confirm": PASSWORD})
        assert dead.status_code == 404 and "Only the newest link works" in dead.get_data(as_text=True)
        assert client.get(old).status_code == 404
    assert not team_auth._FAILS                                                          # none of that was a wrong try
    for _ in range(10):                                                                  # then she tries the sign-in form
        _sign_in(client, "sarah@cued.fit", "a password she never set")
    assert _sign_in(client, "sarah@cued.fit", "one more").status_code == 429             # that form does lock, as before

    page = client.get(new)                                                               # the good link still opens
    assert page.status_code == 200 and "welcome, sarah." in page.get_data(as_text=True)
    assert client.post(new, data={"password": PASSWORD, "confirm": PASSWORD}).status_code == 302
    assert client.get("/greenroom").status_code == 200


def test_team_access_page_asks_before_a_link_is_replaced_or_a_password_reset(db, client):
    from models import TeamMember
    client.post("/admin/team/invite", data={"email": "sarah@cued.fit", "name": "Sarah"})
    html = client.get("/admin/team").get_data(as_text=True)
    assert "Replace their link" in html and "Sarah already has a link that still works" in html
    assert "onsubmit=\"return confirm(" in html

    sarah = db.query(TeamMember).one()
    client.post(f"/admin/team/{sarah.id}/remove")                                        # removing kills the link;
    client.post(f"/admin/team/{sarah.id}/restore")                                       # giving access back leaves none
    html = client.get("/admin/team").get_data(as_text=True)
    assert "needs a link" in html and ">New link<" in html and "Replace their link" not in html

    _member(db, "ed@cued.fit", "Ed")                                                     # someone who already has a password
    html = client.get("/admin/team").get_data(as_text=True)
    assert "Reset password link" in html and "sets a new password for Ed (ed@cued.fit)" in html

    db.query(TeamMember).filter(TeamMember.email == "ed@cued.fit").one().name = 'Ed"><script>alert(1)</script>'
    db.commit()
    html = client.get("/admin/team").get_data(as_text=True)
    assert "<script>alert(1)" not in html                                                # a name can't break out of the question


def test_team_access_rows_never_move_and_a_link_can_be_cancelled(db, client):
    """2026-12-23: removed people used to sort last, so giving access back swapped two rows
    under the cursor and the next click made a reset link for the wrong login."""
    from models import TeamMember
    ed = _member(db, "ed@cued.fit", "Ed")                                               # added first, has a password
    client.post("/admin/team/invite", data={"email": "sarah@cued.fit", "name": "Sarah"})
    sarah = db.query(TeamMember).filter(TeamMember.email == "sarah@cued.fit").one()

    def order():
        html = client.get("/admin/team").get_data(as_text=True)
        return html.index("ed@cued.fit") < html.index("sarah@cued.fit")

    assert order()
    client.post(f"/admin/team/{sarah.id}/remove")
    assert order()                                                                      # removed: same place
    client.post(f"/admin/team/{sarah.id}/restore")
    assert order()
    client.post(f"/admin/team/{ed.id}/remove")
    assert order()
    client.post(f"/admin/team/{ed.id}/restore")

    made = client.post(f"/admin/team/{ed.id}/link")                                     # a reset link for Ed, by mistake
    path = re.search(r'value="http://localhost(/greenroom/join/[\w-]+)"', made.get_data(as_text=True)).group(1)
    html = client.get("/admin/team").get_data(as_text=True)
    assert "reset link not used yet" in html and f'action="/admin/team/{ed.id}/unlink"' in html
    assert client.get(path).status_code == 200
    assert client.post(f"/admin/team/{ed.id}/unlink").status_code == 302                # cancel it
    assert client.get(path).status_code == 404
    html = client.get("/admin/team").get_data(as_text=True)
    assert "reset link not used yet" not in html and f'action="/admin/team/{ed.id}/unlink"' not in html
    assert _sign_in(client, "ed@cued.fit").status_code == 302                           # his password was never touched
    assert client.post("/admin/team/9999/unlink").status_code == 404


def test_team_tables_come_up_from_the_migrations(db):
    from sqlalchemy import inspect
    import models
    from migrate import run_migrations
    run_migrations()
    insp = inspect(models.engine)
    assert {c["name"] for c in insp.get_columns("team_members")} == {c.name for c in models.TeamMember.__table__.columns}
    assert {c["name"] for c in insp.get_columns("team_sessions")} == {c.name for c in models.TeamSession.__table__.columns}
