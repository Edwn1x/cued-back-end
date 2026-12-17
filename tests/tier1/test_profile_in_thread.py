"""
The profile opens inside the thread (2026-12-16).

Live 2026-12-16, the founder's own thread: "Open up my profile inside this thread" → "I can't
open it inside the chat, only send the link." But the Spectrum iMessage extension opens any URL
in a sheet over Messages (photon_cards.send_card, the same path the workout card rides), so the
profile can open right in the thread.

The rule (founder): send it as an extension card ONLY when we know the extension is there,
otherwise the plain link, exactly as before.
- Card: iMessage channel + the extension confirmed (users.card_opened_at — stamped the first
  time a card renders in the extension) + they haven't chosen links (prefers_card_link).
- Link: everyone else — no extension yet, SMS / green bubbles (Android has no extension), a
  user who chose links, or the sidecar refusing the card.

- send_profile_link queues it to go out as its own bubble right after the coach's line (the
  invite link's shape); mid-setup it goes now.
- The coach is never handed the raw URL to paste while the tool is on; it calls the tool.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

import config
from tests.factories import make_user

SECRET = "s3cret"


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "PROFILE_CARD_ENABLED", True)
    monkeypatch.setattr(config, "CARD_LINK_FALLBACK_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(config, "INTERNAL_SHARED_SECRET", SECRET)
    monkeypatch.setattr(config, "PROFILE_BASE_URL", "https://site.test/profile.html")
    monkeypatch.setattr(config, "PHOTON_PROVISIONING_ENABLED", False)


@pytest.fixture
def cards(monkeypatch):
    """Capture what reaches the sidecar's /send-card; flip .refuse to make it fail."""
    import photon_cards

    class _Cards(list):
        refuse = False
        texts: list = []          # plain iMessage texts (the sidecar's /send) — the link on iMessage

    sent = _Cards()
    sent.texts = []

    class _Resp:
        def __init__(self, code, body):
            self.status_code, self._body, self.text = code, body, json.dumps(body)

        def json(self):
            return self._body

    def fake_post(url, json=None, headers=None, timeout=None):
        if url.endswith("/send"):
            sent.texts.append(json["text"])
            return _Resp(200, {"ok": True, "message_id": f"TX{len(sent.texts)}"})
        assert url.endswith("/send-card"), url
        if sent.refuse:
            return _Resp(500, {"ok": False, "error": "photon said no"})
        sent.append(json)
        return _Resp(200, {"ok": True, "provider_message_id": f"PH{len(sent)}", "card_session": {"id": "cs1"}})

    monkeypatch.setattr(photon_cards.requests, "post", fake_post)
    import sms
    monkeypatch.setattr(sms.requests, "post", fake_post)
    return sent


def _links(sms_capture, cards):
    """Every plain-text body that went out, by SMS or as an iMessage text."""
    return [b for _p, b in sms_capture] + list(cards.texts)


def _channel(monkeypatch, ch):
    import sms
    monkeypatch.setattr(sms, "_resolve_channel", lambda user_id: ch)


def _user(db, **over):
    over.setdefault("card_opened_at", _now())          # the extension has rendered a card for them
    return make_user(db, onboarding_step=over.pop("onboarding_step", 3), **over)


def _out(db, user_id):
    from models import Message
    db.expire_all()
    return [(m.message_type, m.body, m.channel) for m in
            db.query(Message).filter_by(user_id=user_id, direction="out").order_by(Message.id).all()]


# ── who gets what ────────────────────────────────────────────────────────────

def test_extension_user_on_imessage_gets_the_profile_as_a_card(db, monkeypatch, cards, sms_capture):
    import profile_page
    _channel(monkeypatch, "imessage")
    u = _user(db)
    r = profile_page.send_profile(u.id)
    assert r["mode"] == "card"
    assert len(cards) == 1 and _links(sms_capture, cards) == []
    card = cards[0]
    assert card["url"] == profile_page.profile_url(u) and card["live"] is False
    assert card["layout"]["caption"] == "your profile"
    assert card["layout"]["subcaption"], "a second line under the caption"
    assert _out(db, u.id) == [("profile_link", "[page card: your profile]", "imessage")]


@pytest.mark.parametrize("why, over, channel", [
    ("no extension yet (no card has ever rendered in it)", {"card_opened_at": None}, "imessage"),
    ("green bubbles / Android: no extension exists there", {}, "sms"),
    ("they chose plain links for cards", {"prefers_card_link": True}, "imessage"),
])
def test_everyone_else_gets_the_plain_link(db, monkeypatch, cards, sms_capture, why, over, channel):
    import profile_page
    _channel(monkeypatch, channel)
    u = _user(db, **over)
    r = profile_page.send_profile(u.id)
    assert r["mode"] == "link", why
    assert cards == [], why
    assert _links(sms_capture, cards) == [profile_page.profile_url(u)], why
    assert [(t, b) for t, b, _c in _out(db, u.id)] == [("profile_link", profile_page.profile_url(u))]


def test_a_refused_card_falls_back_to_the_link(db, monkeypatch, cards, sms_capture):
    import profile_page
    _channel(monkeypatch, "imessage")
    cards.refuse = True
    u = _user(db)
    r = profile_page.send_profile(u.id)
    assert r["mode"] == "link"
    assert _links(sms_capture, cards) == [profile_page.profile_url(u)], "they still get their profile"


def test_the_kill_switch_sends_links_only(db, monkeypatch, cards, sms_capture):
    import profile_page
    _channel(monkeypatch, "imessage")
    monkeypatch.setattr(config, "PROFILE_CARD_ENABLED", False)
    u = _user(db)
    assert profile_page.send_profile(u.id)["mode"] == "link"
    assert cards == []


# ── the coach tool ───────────────────────────────────────────────────────────

def test_tool_queues_the_profile_after_the_reply_and_says_it_opens_in_the_thread(db, monkeypatch, cards, sms_capture):
    from agent_tools import begin_turn, flush_after_reply, handle_send_profile_link, pop_turn_state
    _channel(monkeypatch, "imessage")
    u = _user(db)
    begin_turn(u.id)
    out = handle_send_profile_link(u.id, {})
    assert out.startswith("ok:") and "right after your reply" in out
    assert "inside the thread" in out, "the coach can tell them it opens right here"
    assert handle_send_profile_link(u.id, {}).startswith("ok: their profile is already going out")
    assert cards == [] and _links(sms_capture, cards) == [], "nothing before the coach's line"
    turn = pop_turn_state(u.id)
    assert flush_after_reply(u.id, turn) == 1
    assert len(cards) == 1 and _links(sms_capture, cards) == []


def test_tool_result_for_a_link_never_promises_the_thread(db, monkeypatch, cards, sms_capture):
    from agent_tools import begin_turn, handle_send_profile_link, pop_turn_state
    _channel(monkeypatch, "sms")
    u = _user(db)
    begin_turn(u.id)
    out = handle_send_profile_link(u.id, {})
    pop_turn_state(u.id)
    assert out.startswith("ok:") and "inside the thread" not in out and "browser" in out


def test_tool_sends_now_for_someone_still_in_setup(db, monkeypatch, cards, sms_capture):
    from agent_tools import handle_send_profile_link, peek_turn_state
    _channel(monkeypatch, "imessage")
    u = _user(db, onboarding_step=2, card_opened_at=None)
    out = handle_send_profile_link(u.id, {})
    assert out.startswith("ok: sent")
    assert _links(sms_capture, cards) == [__import__("profile_page").profile_url(u)]
    assert not (peek_turn_state(u.id) or {}).get("after_reply")


def _turn_kwargs(user, anthropic_stub) -> dict:
    seen = {}
    anthropic_stub.reply_with(lambda kw: seen.update(kw) or "hey")
    from agent_loop import run_agent_loop
    run_agent_loop(user, "yo", "freeform")
    return seen


def test_the_coach_gets_the_tool_and_not_the_raw_url(db, anthropic_stub):
    import profile_page
    u = _user(db)
    kw = _turn_kwargs(u, anthropic_stub)
    names = [t.get("name") for t in (kw.get("tools") or []) if isinstance(t, dict)]
    assert "send_profile_link" in names
    system = json.dumps(kw.get("system"))
    assert "send_profile_link" in system
    assert profile_page.profile_url(u) not in system, "nothing to paste: the tool sends it"


def test_with_the_card_off_the_coach_still_has_the_url(db, monkeypatch, anthropic_stub):
    import profile_page
    monkeypatch.setattr(config, "PROFILE_CARD_ENABLED", False)
    u = _user(db)
    kw = _turn_kwargs(u, anthropic_stub)
    names = [t.get("name") for t in (kw.get("tools") or []) if isinstance(t, dict)]
    assert "send_profile_link" not in names
    assert profile_page.profile_url(u) in json.dumps(kw.get("system")), "the old behaviour, unchanged"


# ── generalized: the pages the coach writes (handoffs.make_page) ─────────────

PLAN = "# monday\n- legs after class\n- meal prep 6pm\n# tuesday\n- push day\n- library 8-10pm"


@pytest.fixture
def pages(monkeypatch):
    monkeypatch.setattr(config, "HANDOFFS_ENABLED", True)
    monkeypatch.setattr(config, "HANDOFFS_BASE_URL", "https://app.test")
    monkeypatch.setattr(config, "PAGE_CARDS_ENABLED", True)


def test_a_page_the_coach_wrote_opens_in_the_thread_for_an_extension_user(db, monkeypatch, cards, sms_capture, pages):
    from agent_tools import begin_turn, flush_after_reply, pop_turn_state
    import handoffs
    _channel(monkeypatch, "imessage")
    u = _user(db)
    begin_turn(u.id)
    out = handoffs.handle_make_page(u.id, {"title": "Finals week plan", "content": PLAN})
    assert out.startswith("ok:") and "inside the thread" in out
    assert "https://app.test/h/" not in out, "no link to paste: the card carries it"
    assert cards == [] and _links(sms_capture, cards) == [], "nothing before the coach's line"
    assert flush_after_reply(u.id, pop_turn_state(u.id)) == 1
    assert len(cards) == 1 and _links(sms_capture, cards) == []
    assert cards[0]["url"].startswith("https://app.test/h/") and cards[0]["layout"]["caption"] == "Finals week plan"
    assert [(t, b) for t, b, _c in _out(db, u.id)] == [("handoff_page", "[page card: Finals week plan]")]


@pytest.mark.parametrize("why, over, channel, flag", [
    ("no extension yet", {"card_opened_at": None}, "imessage", True),
    ("green bubbles / Android", {}, "sms", True),
    ("the page-card switch is off", {}, "imessage", False),
])
def test_everyone_else_keeps_the_link_the_coach_pastes(db, monkeypatch, cards, sms_capture, pages, why, over, channel, flag):
    from agent_tools import begin_turn, peek_turn_state, pop_turn_state
    import handoffs
    _channel(monkeypatch, channel)
    monkeypatch.setattr(config, "PAGE_CARDS_ENABLED", flag)
    u = _user(db, **over)
    begin_turn(u.id)
    out = handoffs.handle_make_page(u.id, {"title": "Grocery list", "content": PLAN})
    queued = (peek_turn_state(u.id) or {}).get("after_reply")
    pop_turn_state(u.id)
    assert "https://app.test/h/" in out, why
    assert not queued and cards == [], why


def test_send_page_falls_back_to_the_link_when_the_card_is_refused(db, monkeypatch, cards, sms_capture):
    import in_thread
    _channel(monkeypatch, "imessage")
    cards.refuse = True
    u = _user(db)
    r = in_thread.send_page(u.id, "https://app.test/h/abc", caption="plan", message_type="handoff_page")
    assert r["mode"] == "link" and _links(sms_capture, cards) == ["https://app.test/h/abc"]
