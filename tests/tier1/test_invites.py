"""
The invite flow (invites.py, spec 2026-12-11).

Live 2026-12-10, user 128: "Send me a link to cued that I can send to a friend so he can join
too" → a sentence naming the site and a code to pass on by hand; the link was sent manually
twelve minutes later.

- /i/<code> is the link: per-inviter preview-card tags, then on to the site's invite screens.
- /i/<code>/card.png is the picture; /invite/<code> gives the site the inviter's first name only.
- send_invite_link sends the link as its own bubble after the coach's line.
- A friend who came in off an invite hears the inviter's first name once, in the first text.
- The inviter gets one line when the friend finishes setup, never into quiet hours.
- An invite is only a nicer way in: no cap, no count, no reward, anywhere.
"""
from __future__ import annotations

import io
import json
from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "REFERRALS_ENABLED", True)
    monkeypatch.setattr(config, "INVITE_FLOW_ENABLED", True)
    monkeypatch.setattr(config, "INVITE_LINK_BASE_URL", "https://app.test")
    monkeypatch.setattr(config, "INVITE_SITE_URL", "https://site.test/invite")
    monkeypatch.setattr(config, "PHOTON_PROVISIONING_ENABLED", False)


def _kate(db, **over):
    import referrals
    u = make_user(db, name=over.pop("name", "Kate"), **over)
    return u, referrals.ensure_code(u.id)


def _out(db, user_id):
    from models import Message
    db.expire_all()
    return [(m.message_type, m.body) for m in
            db.query(Message).filter_by(user_id=user_id, direction="out").order_by(Message.id).all()]


# ── names and links ──────────────────────────────────────────────────────────

def test_first_name_is_the_only_name_an_invite_shows():
    import invites
    assert invites.first_name("Kate Smith") == "Kate"
    assert invites.first_name("kate") == "Kate" and invites.first_name("KATE") == "Kate"
    assert invites.first_name("McKenna") == "McKenna", "their own capitals are kept"
    assert invites.first_name("  ") is None and invites.first_name(None) is None
    assert invites.first_name("1234") is None
    assert len(invites.first_name("x" * 80)) == 20


def test_link_is_short_and_carries_the_code(db):
    import invites
    kate, code = _kate(db)
    assert invites.link_for_user(kate.id) == f"https://app.test/i/{code}"
    assert invites.link_for_user(999999) is None


def test_link_base_falls_back_to_the_connect_link_base(monkeypatch):
    import invites
    monkeypatch.setattr(config, "INVITE_LINK_BASE_URL", "")
    monkeypatch.setattr(config, "CONNECT_LINK_BASE_URL", "https://app.cued.fit/")
    assert invites.link_for_code("KATE1263") == "https://app.cued.fit/i/KATE1263"


# ── the link route ───────────────────────────────────────────────────────────

def test_link_page_names_the_inviter_in_the_preview_and_forwards_to_the_site(db, client):
    import invite_card
    kate, code = _kate(db, name="Kate Smith")
    r = client.get(f"/i/{code.lower()}", headers={"User-Agent": "facebookexternalhit/1.1 Facebot Twitterbot/1.0"})
    assert r.status_code == 200 and r.mimetype == "text/html"
    page = r.get_data(as_text=True)
    assert "<meta property='og:title' content='Kate invited you to Cued'>" in page
    assert f"<meta property='og:image' content='https://app.test/i/{code}/card.png?v={invite_card.CARD_VERSION}'>" in page
    assert "og:image:width' content='1200'" in page and "og:image:height' content='630'" in page
    assert f"<meta http-equiv=refresh content='0;url=https://site.test/invite?ref={code}'>" in page
    assert f'location.replace("https://site.test/invite?ref={code}")' in page
    assert "Smith" not in page, "first name only"
    assert r.headers["Cache-Control"] == "no-store"


def test_link_for_a_code_nobody_has_still_forwards_with_a_plain_preview(db, client):
    r = client.get("/i/ZZZZ9999")
    page = r.get_data(as_text=True)
    assert r.status_code == 200
    assert "og:title' content='You\u2019re invited to Cued'" in page
    assert "url=https://site.test/invite?ref=ZZZZ9999'" in page, "the site says the invite isn't active"


def test_link_that_is_not_code_shaped_goes_to_the_site_without_a_ref(db, client):
    for bad in ("hello", "KATE12", "<script>", "a" * 60):
        r = client.get(f"/i/{bad}")
        assert r.status_code == 302 and r.headers["Location"] == "https://site.test/invite", bad


def test_link_keeps_working_with_the_coach_side_switched_off(db, client, monkeypatch):
    kate, code = _kate(db)
    monkeypatch.setattr(config, "INVITE_FLOW_ENABLED", False)
    assert "Kate invited you to Cued" in client.get(f"/i/{code}").get_data(as_text=True)
    assert client.get(f"/invite/{code}").get_json()["inviter"] == "Kate"


def test_link_open_is_logged_with_the_code_and_who_fetched(db, client, caplog):
    import logging
    kate, code = _kate(db)
    with caplog.at_level(logging.INFO, logger="cued.invites"):
        client.get(f"/i/{code}", headers={"User-Agent": "facebookexternalhit/1.1 Facebot Twitterbot/1.0"})
        client.get(f"/i/{code}", headers={"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X) Safari/604.1"})
    lines = [r.getMessage() for r in caplog.records if "INVITE_LINK_OPENED" in r.getMessage()]
    assert lines == [f"INVITE_LINK_OPENED code={code} known=True inviter={kate.id} fetcher=preview",
                     f"INVITE_LINK_OPENED code={code} known=True inviter={kate.id} fetcher=browser"]


# ── the card picture ─────────────────────────────────────────────────────────

def test_card_is_a_1200_by_630_png_for_a_known_and_an_unknown_code(db, client):
    from PIL import Image
    kate, code = _kate(db)
    for path in (f"/i/{code}/card.png", "/i/ZZZZ9999/card.png", "/i/nonsense/card.png"):
        r = client.get(path)
        assert r.status_code == 200 and r.mimetype == "image/png", path
        assert Image.open(io.BytesIO(r.data)).size == (1200, 630), path
        assert "max-age=86400" in r.headers["Cache-Control"]


def test_card_is_drawn_once_per_first_name_and_differs_by_name():
    import invite_card
    invite_card.render_png.cache_clear()
    a = invite_card.render_png("Kate")
    assert invite_card.render_png("Kate") is a, "kept, not redrawn"
    assert invite_card.render_png("Jake") != a and invite_card.render_png(None) != a
    assert invite_card.render_png.cache_info().misses == 3


def test_card_headline_fits_a_long_name():
    from PIL import Image, ImageDraw
    import invite_card
    d = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    for name in ("Al", "Kate", "Christopher", "Maximiliano", "W" * 20):
        font, lines = invite_card._fit_headline(d, invite_card.headline(name))
        assert 1 <= len(lines) <= 3, name
        if name != "W" * 20:        # a 20-W name cannot fit at any size; it is cut, not overflowed past the art
            assert all(d.textlength(ln, font=font) <= invite_card._TEXT_MAX_W for ln in lines), name


# ── the lookup the site calls ────────────────────────────────────────────────

def test_lookup_returns_the_first_name_and_nothing_else(db, client):
    kate, code = _kate(db, name="kate", email="kate@example.com")
    r = client.get(f"/invite/{code[:4].lower()}-{code[4:]}")
    assert r.status_code == 200
    assert r.get_json() == {"status": "ok", "active": True, "inviter": "Kate", "code": code}
    assert r.headers["Cache-Control"] == "no-store"


def test_lookup_of_an_unknown_or_archived_code_is_inactive_not_an_error(db, client):
    assert client.get("/invite/ZZZZ9999").get_json() == {"status": "ok", "active": False, "inviter": None, "code": None}
    assert client.get("/invite/hello").get_json()["active"] is False
    gone, code = _kate(db, name="Gone", archived_at=_now())
    assert client.get(f"/invite/{code}").get_json()["active"] is False


# ── the coach tool ───────────────────────────────────────────────────────────

def test_tool_queues_the_link_and_it_goes_out_as_its_own_bubble_after_the_reply(db, sms_capture):
    from agent_tools import begin_turn, flush_after_reply, handle_send_invite_link, pop_turn_state
    kate, code = _kate(db)
    begin_turn(kate.id)
    out = handle_send_invite_link(kate.id, {})
    assert out.startswith("ok:") and "right after your reply" in out
    assert handle_send_invite_link(kate.id, {}).startswith("ok: the invite link is already going out")
    assert sms_capture == [], "nothing before the coach's line"
    turn = pop_turn_state(kate.id)
    assert flush_after_reply(kate.id, turn) == 1
    assert [b for _p, b in sms_capture] == [f"https://app.test/i/{code}"]
    assert _out(db, kate.id) == [("invite_link", f"https://app.test/i/{code}")]
    assert flush_after_reply(kate.id, turn) == 0, "flushed once"


def test_tool_sends_now_for_someone_still_in_setup(db, sms_capture):
    from agent_tools import handle_send_invite_link, peek_turn_state
    kate, code = _kate(db, onboarding_step=2)
    out = handle_send_invite_link(kate.id, {})
    assert out.startswith("ok: sent their invite link")
    assert [b for _p, b in sms_capture] == [f"https://app.test/i/{code}"]
    assert not (peek_turn_state(kate.id) or {}).get("after_reply")


def test_tool_result_never_mentions_a_count_a_cap_or_a_reward(db):
    from agent_tools import SEND_INVITE_LINK_TOOL, begin_turn, handle_send_invite_link
    kate, _code = _kate(db)
    begin_turn(kate.id)
    out = handle_send_invite_link(kate.id, {}).lower()
    for word in ("invites left", "reward", "free month", "you have"):
        assert word not in out
    assert "never offer the link" in SEND_INVITE_LINK_TOOL["description"]


def test_tool_is_refused_when_the_flow_is_off(db, monkeypatch, sms_capture):
    from agent_tools import handle_send_invite_link
    kate, _code = _kate(db)
    monkeypatch.setattr(config, "INVITE_FLOW_ENABLED", False)
    assert handle_send_invite_link(kate.id, {}).startswith("error: invite links are off")
    assert sms_capture == []


def _tools_offered(user, anthropic_stub) -> list:
    seen = {}
    anthropic_stub.reply_with(lambda kw: seen.update(tools=kw.get("tools")) or "hey")
    from agent_loop import run_agent_loop
    run_agent_loop(user, "yo", "freeform")
    return [t for t in (seen.get("tools") or []) if isinstance(t, dict)]


def test_tool_offered_only_when_the_flow_is_on(db, monkeypatch, anthropic_stub):
    user = make_user(db, onboarding_step=3)
    tools = _tools_offered(user, anthropic_stub)
    names = [t.get("name") for t in tools]
    assert "send_invite_link" in names and names.count("get_referral_code") == 1
    code_tool = next(t for t in tools if t.get("name") == "get_referral_code")
    assert "send_invite_link" in code_tool["description"], "sharing asks are pointed at the link tool"
    monkeypatch.setattr(config, "INVITE_FLOW_ENABLED", False)
    tools = _tools_offered(user, anthropic_stub)
    names = [t.get("name") for t in tools]
    assert "send_invite_link" not in names and names.count("get_referral_code") == 1
    code_tool = next(t for t in tools if t.get("name") == "get_referral_code")
    assert "send_invite_link" not in code_tool["description"]


def test_code_tool_points_at_the_link_when_the_flow_is_on(db, monkeypatch):
    from agent_tools import GET_REFERRAL_CODE_WITH_LINK_TOOL, handle_get_referral_code
    kate, code = _kate(db)
    assert "send_invite_link" in handle_get_referral_code(kate.id, {})
    assert "send_invite_link" in GET_REFERRAL_CODE_WITH_LINK_TOOL["description"]
    monkeypatch.setattr(config, "INVITE_FLOW_ENABLED", False)
    assert "send_invite_link" not in handle_get_referral_code(kate.id, {})


def test_reply_then_link_through_a_real_turn(db, driver, anthropic_stub, sms_capture, monkeypatch):
    """The thread reads: the coach's one line, then the link alone in its own bubble."""
    from tests._fake_anthropic import ToolUse
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    kate, code = _kate(db)
    calls = {"n": 0}

    def _script(kw):
        if not any(isinstance(t, dict) and t.get("name") == "send_invite_link" for t in (kw.get("tools") or [])):
            return "ok"                          # a side call (memory, classifiers): not the reply loop
        calls["n"] += 1
        if calls["n"] == 1:
            return ToolUse("send_invite_link", {})
        return "here u go, just forward it to him"

    anthropic_stub.reply_with(_script)
    bodies = driver.send(kate, "Send me a link to cued that I can send to a friend so he can join too")
    assert bodies == ["here u go, just forward it to him", f"https://app.test/i/{code}"], bodies
    sent = _out(db, kate.id)
    assert sent[-1] == ("invite_link", f"https://app.test/i/{code}")
    assert sent[-2][1] == "here u go, just forward it to him"


# ── the friend's side: the sign-up, the first text, the setup context ────────

def _signup(client, phone, **over):
    body = {"name": "Jake", "phone": phone, "source": "invite", "timezone": "America/Los_Angeles",
            "sms_consent": True, "occupation": "student at uc berkeley"}
    body.update(over)
    r = client.post("/waitlist", data=json.dumps(body), content_type="application/json")
    return r.status_code, r.get_json()


def test_signup_from_an_invite_is_credited_with_nothing_typed(db, client, monkeypatch):
    import app as appmod
    from models import User
    monkeypatch.setattr(appmod, "start_onboarding", lambda user, reason="x": None)
    kate, code = _kate(db)
    status, data = _signup(client, "+15105550141", referral_code=code)
    assert status == 200 and data["referral"] == {"credited": True, "referrer": "Kate"}
    db.expire_all()
    jake = db.query(User).filter(User.phone == "+15105550141").one()
    assert jake.referred_by_user_id == kate.id and jake.signup_source == "invite"


def test_messages_opens_with_the_inviters_name_only_off_an_invite(db, monkeypatch):
    import invites
    import photon
    credited = {"credited": True, "referrer": "Kate Smith"}
    assert invites.opening_text(credited, "invite") == "hey kate sent me"
    assert invites.opening_text(credited, "hero") is None, "a typed code keeps the usual opener"
    assert invites.opening_text({"credited": False, "referrer": None}, "invite") is None
    assert invites.opening_text(None, "invite") is None
    assert invites.is_opening_text("Hey, kate sent me") and invites.is_opening_text("hey kate sent me!")
    assert not invites.is_opening_text("hey, kate sent me the link and i wanna lose 10 lbs")
    monkeypatch.setattr(config, "SPECTRUM_API_URL", "https://spectrum.test")
    jake = make_user(db, name="Jake", photon_user_id="pu_1")
    assert photon.imessage_link_for_user(jake.id) == "https://spectrum.test/users/pu_1/redirect?msg=hey%20cued"
    assert (photon.imessage_link_for_user(jake.id, msg="hey kate sent me")
            == "https://spectrum.test/users/pu_1/redirect?msg=hey%20kate%20sent%20me")
    # Photon's redirect answers 422 to a comma in ?msg= (production 2026-12-12, user 131): none reaches the link.
    assert (photon.imessage_link_for_user(jake.id, msg="hey, kate sent me")
            == "https://spectrum.test/users/pu_1/redirect?msg=hey%20kate%20sent%20me")
    monkeypatch.setattr(config, "INVITE_FLOW_ENABLED", False)
    assert invites.opening_text(credited, "invite") is None


def test_the_prefilled_opener_is_not_counted_as_their_own_words(db):
    from models import Message
    import onboarding_reengage
    jake = make_user(db, name="Jake", onboarding_step=1)
    for body in ("hey, kate sent me", "i wanna lose 10 lbs"):
        db.add(Message(user_id=jake.id, direction="in", body=body, message_type="freeform"))
    db.commit()
    assert onboarding_reengage.own_words(db, jake.id) == ["i wanna lose 10 lbs"]


def test_first_text_names_the_inviter_once_first_name_only(db, sms_capture, monkeypatch):
    import onboarding_agent as oa
    monkeypatch.setattr(config, "GOAL_FIRST_ENABLED", False)
    kate, _code = _kate(db, name="Kate Smith")
    jake = make_user(db, name="Jake", onboarding_step=0, referred_by_user_id=kate.id)
    assert oa.send_onboarding_hook(jake.id) is True
    bodies = [b for _p, b in sms_capture]
    assert len(bodies) == 1 and bodies[0].startswith("Hey Jake, it's cued. Kate said you'd be down.")
    assert bodies[0].lower().count("kate") == 1 and "smith" not in bodies[0].lower()


def test_goal_first_hello_names_the_inviter():
    import goal_first

    class U:
        name, goal = "Jake", None
    hello, ask = goal_first.hook_texts(U(), None, inviter="Kate")
    assert hello == "Hey Jake, it's your cued coach! \U0001F44B Kate said you'd be down."
    assert "Kate" not in ask
    assert goal_first.hook_texts(U(), None)[0] == "Hey Jake, it's your cued coach! \U0001F44B"


def test_first_text_is_unchanged_without_an_inviter_or_with_the_flow_off(db, sms_capture, monkeypatch):
    import onboarding_agent as oa
    monkeypatch.setattr(config, "GOAL_FIRST_ENABLED", False)
    plain = oa.HOOK_TEMPLATES[0]["text"]
    solo = make_user(db, name="Sam", onboarding_step=0)
    oa.send_onboarding_hook(solo.id)
    assert sms_capture[-1][1] == plain.format(name="Sam")
    kate, _code = _kate(db)
    monkeypatch.setattr(config, "INVITE_FLOW_ENABLED", False)
    jake = make_user(db, name="Jake", onboarding_step=0, referred_by_user_id=kate.id)
    oa.send_onboarding_hook(jake.id)
    assert sms_capture[-1][1] == plain.format(name="Jake")


def test_setup_context_says_who_invited_them_and_nothing_more(db, monkeypatch):
    import onboarding_agent as oa
    from tests.tier1.test_berkeley_friend_onboarding import _new_signup
    kate, _code = _kate(db, name="Kate Smith", email="kate@example.com")
    jake = _new_signup(db, onboarding_step=2, referred_by_user_id=kate.id)
    db.expire_all()
    prompt = oa._build_system_prompt(db.get(type(jake), jake.id))
    assert "Invited by: Kate (" in prompt and "Smith" not in prompt and "kate@example.com" not in prompt
    monkeypatch.setattr(config, "INVITE_FLOW_ENABLED", False)
    assert "Invited by:" not in oa._build_system_prompt(db.get(type(jake), jake.id))


# ── telling the inviter ──────────────────────────────────────────────────────

def _friend(db, inviter, name="Jake", *, done_ago=timedelta(minutes=5), source="invite", **over):
    return make_user(db, name=name, referred_by_user_id=inviter.id, signup_source=source,
                     onboarding_step=over.pop("onboarding_step", 3),
                     onboarding_completed_at=_now() - done_ago, **over)


def test_inviter_is_told_once_when_the_friend_finishes_setup(db, sms_capture):
    import invites
    kate, _code = _kate(db)
    jake = _friend(db, kate)
    assert invites.notify_joined_sweep() == 1
    assert sms_capture == [(kate.phone, "Jake just joined off your link \U0001F525")]
    assert _out(db, kate.id) == [("invite_joined", "Jake just joined off your link \U0001F525")]
    db.expire_all()
    assert db.get(type(jake), jake.id).invite_join_notified_at is not None
    assert invites.notify_joined_sweep() == 0 and len(sms_capture) == 1, "never twice"


def test_nothing_is_said_while_the_friend_is_still_in_setup(db, sms_capture):
    import invites
    kate, _code = _kate(db)
    make_user(db, name="Jake", referred_by_user_id=kate.id, onboarding_step=2)
    assert invites.notify_joined_sweep() == 0 and sms_capture == []


def test_a_typed_code_reads_as_the_code_and_two_friends_share_one_line(db, sms_capture):
    import invites
    kate, _code = _kate(db)
    _friend(db, kate, "Jake", source="hero")
    assert invites.notify_joined_sweep() == 1
    assert sms_capture[-1][1] == "Jake just joined with your code \U0001F525"
    _friend(db, kate, "Mia")
    _friend(db, kate, "Theo Park")
    assert invites.notify_joined_sweep() == 1
    assert sms_capture[-1][1] == "Mia and Theo just joined off your link \U0001F525"


def test_the_line_waits_out_quiet_hours_then_goes_without_just(db, sms_capture, monkeypatch):
    import heartbeat
    import invites
    kate, _code = _kate(db)
    jake = _friend(db, kate, done_ago=timedelta(hours=3))
    monkeypatch.setattr(heartbeat, "_in_standing_quiet_hours", lambda user, **kw: True)
    assert invites.notify_joined_sweep() == 0 and sms_capture == []
    db.expire_all()
    assert db.get(type(jake), jake.id).invite_join_notified_at is None, "held, not dropped"
    monkeypatch.setattr(heartbeat, "_in_standing_quiet_hours", lambda user, **kw: False)
    assert invites.notify_joined_sweep() == 1
    assert sms_capture[-1][1] == "Jake joined off your link \U0001F525"


def test_the_line_waits_for_a_goodnight_and_a_hold(db, sms_capture, monkeypatch):
    import invites
    kate, _code = _kate(db, quiet_until=_now() + timedelta(hours=2))
    _friend(db, kate)
    assert invites.notify_joined_sweep() == 0 and sms_capture == []
    from models import User
    db.query(User).filter(User.id == kate.id).update({"quiet_until": None})
    db.commit()
    import ping_control
    monkeypatch.setattr(ping_control, "active_hold", lambda user, now=None: {"until": "x"})
    assert invites.notify_joined_sweep() == 0 and sms_capture == []
    monkeypatch.setattr(ping_control, "active_hold", lambda user, now=None: None)
    assert invites.notify_joined_sweep() == 1


def test_old_news_and_a_gone_inviter_are_dropped_not_sent(db, sms_capture, monkeypatch):
    import invites
    kate, _code = _kate(db)
    old = _friend(db, kate, "Old", done_ago=timedelta(hours=config.INVITE_JOIN_NOTICE_MAX_AGE_HOURS + 1))
    monkeypatch.setattr(config, "STOP_OPTOUT_ENABLED", True)
    stopped, _c = _kate(db, name="Stopped", opted_out=True)
    f2 = _friend(db, stopped, "Mia")
    archived, _c = _kate(db, name="Gone", archived_at=_now())
    f3 = _friend(db, archived, "Theo")
    assert invites.notify_joined_sweep() == 0 and sms_capture == []
    db.expire_all()
    for f in (old, f2, f3):
        assert db.get(type(f), f.id).invite_join_notified_at is not None, f.name
    assert invites.notify_joined_sweep() == 0 and sms_capture == []


def test_sweep_does_nothing_with_the_flow_off(db, sms_capture, monkeypatch):
    import invites
    kate, _code = _kate(db)
    jake = _friend(db, kate)
    monkeypatch.setattr(config, "INVITE_FLOW_ENABLED", False)
    assert invites.notify_joined_sweep() == 0 and sms_capture == []
    db.expire_all()
    assert db.get(type(jake), jake.id).invite_join_notified_at is None


def test_join_line_never_carries_a_count_or_a_reward():
    import invites
    now = _now()
    pool = ["Abe", "Bea", "Cy", "Dee"]
    for n in (1, 2, 4):
        friends = [{"name": pool[i], "via_link": True, "completed_at": now} for i in range(n)]
        text = invites.joined_text(friends, now)
        assert not any(ch.isdigit() for ch in text), text
        assert "invite" not in text and "left" not in text
    assert invites.joined_text(friends, now) == "Abe, Bea, Cy and Dee just joined off your link \U0001F525"
