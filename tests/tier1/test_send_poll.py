"""Inbound kinds initiative, steps 7 + 8 — polls (plumbing, use-case independent).

Outbound (polls.py + agent_tools.SEND_POLL_TOOL): the coach puts an iMessage poll in the
thread — 2–4 options, logistics / self-report only ("you prescribe; you don't poll" stays
in voice.md), never before setup is done, one open poll per user. The sidecar POST is
captured; SMS users get the same ask as a numbered list (same code path, same row).

Inbound (/internal/inbound `poll` field, sidecar INBOUND_EXTRA_KINDS=poll_option): a vote
arrives as text naming the pick plus the structured copy — stored as an inbound row and
answered like any reply; a deselect is dropped before any model turn.
"""
from __future__ import annotations

import pytest

import config
from tests.factories import make_user

SIDECAR = "http://sidecar.test:8080"
SECRET = "testsecret"


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "SEND_POLL_TOOL_ENABLED", True)
    monkeypatch.setattr(config, "IMESSAGE_CHANNEL_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", SIDECAR)
    monkeypatch.setattr(config, "INTERNAL_SHARED_SECRET", SECRET)
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    import sms
    # The coach's reply to a vote goes out over iMessage: route it to a fake sidecar so a
    # real connect attempt never parks the line (note_outage is module state that would
    # leak into the next test file).
    sent: list = []

    def _fake_imessage(phone, body):
        sent.append((phone, body))
        return f"photon-{len(sent)}"
    monkeypatch.setattr(sms, "_send_imessage", _fake_imessage)
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    yield sent
    sms.clear_outage()


@pytest.fixture
def imessage_sends(_on):
    """(phone, body) of every iMessage text the code sent — the poll's question bubble lands here."""
    return _on


@pytest.fixture
def poll_ok(monkeypatch):
    import sms
    calls: list = []

    def _fake(phone, title, options):
        calls.append((phone, title, list(options)))
        return f"POLL-GUID-{len(calls)}"
    monkeypatch.setattr(sms, "_send_imessage_poll", _fake)
    return calls


def _rows(db, user_id, direction):
    from models import Message
    db.expire_all()
    return (db.query(Message).filter(Message.user_id == user_id, Message.direction == direction)
            .order_by(Message.id).all())


ASK = {"title": "gym time today?", "options": ["4", "5:30", "7", "not today"]}


# ── outbound: the tool ────────────────────────────────────────────────────────────

def test_imessage_user_gets_a_poll_bubble_plus_the_question_and_the_row_carries_the_poll_id(db, poll_ok, imessage_sends):
    """iMessage polls have no title (live 2026-11-14: choices, no question — and a person-to-person poll shows none either), so the
    question goes out as its own text bubble; the poll row carries the poll id for vote routing."""
    import agent_tools
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    out = agent_tools.dispatch_tool("send_poll", ASK, u.id)
    assert out.startswith("ok: poll sent") and "never restate the question" in out
    assert poll_ok == [(u.phone, "gym time today?", ["4", "5:30", "7", "not today"])]
    assert imessage_sends == [(u.phone, "gym time today?")], "the question is its own bubble"
    q, row = _rows(db, u.id, "out")
    assert (q.message_type, q.body) == ("poll_question", "gym time today?")
    assert row.message_type == "poll" and row.provider_sid == "POLL-GUID-1" and row.channel == "imessage"
    assert row.body == '[poll "gym time today?": 4 / 5:30 / 7 / not today]'


def test_sms_user_gets_the_same_ask_as_a_numbered_list(db, poll_ok, sms_capture):
    import agent_tools
    u = make_user(db, onboarding_step=3)          # no imessage preference → sms
    out = agent_tools.dispatch_tool("send_poll", ASK, u.id)
    assert out.startswith("ok:") and "numbered list" in out
    assert not poll_ok
    assert sms_capture and sms_capture[-1][1] == "gym time today?\n1. 4\n2. 5:30\n3. 7\n4. not today"
    (row,) = _rows(db, u.id, "out")
    assert row.message_type == "poll" and row.channel == "sms", "the list carries the question — no separate bubble"


def test_gates_flag_setup_option_count_and_lengths(db, poll_ok, monkeypatch):
    import agent_tools
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    bad = [
        ({"title": "x?", "options": ["only"]}, "2 to 4 options"),
        ({"title": "x?", "options": ["1", "2", "3", "4", "5"]}, "2 to 4 options"),
        ({"title": "", "options": ["a", "b"]}, "title"),
        ({"title": "x?", "options": ["a", ""]}, "every option"),
        ({"title": "x?", "options": ["a", "b" * 41]}, "40 chars"),
        ({"title": "q" * 121, "options": ["a", "b"]}, "120 chars"),
        ({"title": "x?", "options": ["a", "a"]}, "distinct"),
        ({"title": "x?", "options": ["a", "b"], "topic": "t" * 61}, "topic"),
    ]
    for ti, needle in bad:
        out = agent_tools.dispatch_tool("send_poll", ti, u.id)
        assert out.startswith("error:") and needle in out, (ti, out)
    mid_setup = make_user(db, preferred_channel="imessage", onboarding_step=1)
    out = agent_tools.dispatch_tool("send_poll", ASK, mid_setup.id)
    assert out.startswith("error:") and "setup" in out
    monkeypatch.setattr(config, "SEND_POLL_TOOL_ENABLED", False)
    out = agent_tools.dispatch_tool("send_poll", ASK, u.id)
    assert out.startswith("error:") and "not enabled" in out
    assert not poll_ok


def _age(db, row, hours):
    from datetime import datetime, timedelta, timezone
    row.created_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours)
    db.commit()


def _vote(db, user, title, option="x"):
    from models import Message
    db.add(Message(user_id=user.id, direction="in", body=f'[picked "{option}" on the poll "{title}"]',
                   message_type="freeform", channel="imessage", provider_sid=f"v-{title[:8]}-{option}",
                   delivery_status="delivered"))
    db.commit()


def test_same_topic_still_open_is_blocked_a_different_topic_is_not(db, poll_ok):
    """The gate keys on the QUESTION, not on 'a poll exists': an unanswered 'gym time?' must
    not stop 'how'd legs feel?' hours later, but re-asking gym time while it's open is nagging."""
    import agent_tools
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    assert agent_tools.dispatch_tool("send_poll", {**ASK, "topic": "gym time"}, u.id).startswith("ok:")
    again = agent_tools.dispatch_tool("send_poll", {"title": "when u hitting the gym?", "options": ["now", "later"],
                                                    "topic": "Gym Time!"}, u.id)
    assert again.startswith("error:") and "already" in again and "gym time today?" in again
    other = agent_tools.dispatch_tool("send_poll", {"title": "how'd legs feel?", "options": ["easy", "about right", "brutal"],
                                                    "topic": "session feel"}, u.id)
    assert other.startswith("ok:")
    assert len(poll_ok) == 2


def test_topic_defaults_to_the_title(db, poll_ok):
    import agent_tools
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    assert agent_tools.dispatch_tool("send_poll", ASK, u.id).startswith("ok:")
    same = agent_tools.dispatch_tool("send_poll", {"title": "Gym time today", "options": ["4", "7"]}, u.id)
    assert same.startswith("error:") and "already" in same
    (row,) = [r for r in _rows(db, u.id, "out") if r.message_type == "poll"]
    assert row.body == '[poll "gym time today?": 4 / 5:30 / 7 / not today]', "no topic suffix when it's just the title"
    import polls
    assert polls.poll_topic(row.body) == polls.normalize_topic("gym time today?")


def _asks_again(user_id, ask):
    """The gate is open again after a pick. The asker is first shown the answer, once, and then it goes out."""
    import agent_tools
    agent_tools.begin_turn(user_id)
    assert agent_tools.dispatch_tool("send_poll", ask, user_id).startswith("not sent yet: they already answered")
    assert agent_tools.dispatch_tool("send_poll", ask, user_id).startswith("ok:")


def test_a_pick_or_the_lifetime_closes_a_topic(db, poll_ok):
    import agent_tools
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    assert agent_tools.dispatch_tool("send_poll", {**ASK, "topic": "gym time"}, u.id).startswith("ok:")
    _vote(db, u, "gym time today?", "5:30")
    _asks_again(u.id, {**ASK, "topic": "gym time"})
    _age(db, [r for r in _rows(db, u.id, "out") if r.message_type == "poll"][-1], config.POLL_LIFETIME_HOURS + 1)
    assert agent_tools.dispatch_tool("send_poll", {**ASK, "topic": "gym time"}, u.id).startswith("ok:")
    assert len(poll_ok) == 3


def test_two_unanswered_polls_means_ask_in_words(db, poll_ok):
    """Per-topic alone would let the coach fire five polls at someone who isn't tapping. Two
    ignored polls is the signal: fall back to words until one is answered or ages out."""
    import agent_tools
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    assert agent_tools.dispatch_tool("send_poll", {"title": "gym time today?", "options": ["4", "7"], "topic": "gym"}, u.id).startswith("ok:")
    assert agent_tools.dispatch_tool("send_poll", {"title": "lunch?", "options": ["bowl", "wrap"], "topic": "lunch"}, u.id).startswith("ok:")
    third = agent_tools.dispatch_tool("send_poll", {"title": "sleep?", "options": ["good", "rough"], "topic": "sleep"}, u.id)
    assert third.startswith("error:") and "unanswered" in third and "ask in words" in third
    _vote(db, u, "lunch?", "bowl")
    assert agent_tools.dispatch_tool("send_poll", {"title": "sleep?", "options": ["good", "rough"], "topic": "sleep"}, u.id).startswith("ok:")
    assert len(poll_ok) == 3


def test_topic_rides_on_the_row_when_it_differs_from_the_title(db, poll_ok):
    import agent_tools, polls
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    agent_tools.dispatch_tool("send_poll", {"title": "when u hitting rsf?", "options": ["4", "7"], "topic": "gym time"}, u.id)
    (row,) = [r for r in _rows(db, u.id, "out") if r.message_type == "poll"]
    assert row.body == '[poll "when u hitting rsf?" (gym time): 4 / 7]'
    assert polls.poll_topic(row.body) == "gym time"
    assert polls.poll_title(row.body) == "when u hitting rsf?"


def test_sidecar_failure_is_an_honest_error_and_no_row(db, monkeypatch):
    import agent_tools, sms
    monkeypatch.setattr(sms, "_send_imessage_poll",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("sidecar /poll 502: polls unsupported on this chat")))
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    out = agent_tools.dispatch_tool("send_poll", ASK, u.id)
    assert out.startswith("error:") and "poll itself didn't" in out and "options in words" in out
    rows = _rows(db, u.id, "out")
    assert [r.message_type for r in rows] == ["poll_question"], "the question went out; no poll row, so the gate stays open"


def test_allowlist_narrows_the_tool_to_named_users(db, poll_ok, client, driver, anthropic_stub, monkeypatch):
    """Staged rollout: SEND_POLL_USER_IDS set → the handler refuses other users AND the loop never
    offers them the tool; empty → the flag alone decides."""
    import agent_tools
    from polls import send_poll_enabled_for
    me = make_user(db, preferred_channel="imessage", onboarding_step=3)
    other = make_user(db, preferred_channel="imessage", onboarding_step=3)
    monkeypatch.setattr(config, "SEND_POLL_USER_IDS", frozenset({me.id}))
    assert send_poll_enabled_for(me.id) and not send_poll_enabled_for(other.id)
    assert agent_tools.dispatch_tool("send_poll", ASK, me.id).startswith("ok:")
    out = agent_tools.dispatch_tool("send_poll", ASK, other.id)
    assert out.startswith("error:") and "not enabled" in out
    assert len(poll_ok) == 1
    # the loop's offered tool set follows the same answer
    import shared_tools
    offered: set = set()
    def handler(kw):
        offered.update(shared_tools.offered(kw))   # every model call this inbound made
        return "ok"
    anthropic_stub.reply_with(handler)
    driver.send(other, "yo")
    assert offered and "send_poll" not in offered
    offered.clear()
    driver.send(me, "yo")
    assert "send_poll" in offered
    monkeypatch.setattr(config, "SEND_POLL_USER_IDS", frozenset())
    assert send_poll_enabled_for(other.id)


def test_loop_offers_the_tool_only_when_on_and_the_rules_are_pinned():
    import agent_loop, agent_tools
    src = open(agent_loop.__file__).read()
    assert "if config.SEND_POLL_TOOL_ENABLED:" in src and "SEND_POLL_TOOL" in src
    desc = agent_tools.SEND_POLL_TOOL["description"]
    assert "2" in desc and "4" in desc and "never" in desc.lower()
    assert "prescribe" in desc.lower()
    from imessage_guide import build
    guide = build("Sam", ["send_poll"])
    assert "send_poll" in guide and "you don't poll" in guide and "Never during setup" in guide


# ── inbound: the vote ─────────────────────────────────────────────────────────────

# The REAL shape of a vote's Photon id (live 2026-11-14, 121 chars): poll guid : phone : option UUID : action : ms.
VOTE_ID = "spc-msg-363e8fae-728e-453b-886f-e67a65661a16:%s:066F1AD7-DAF6-45F6-8FCD-E83BD3E3E6A7:selected:1794705409446"


def _payload(phone, text, **extra):
    return {"phone": phone, "text": text, "provider_message_id": extra.pop("pid", VOTE_ID % phone),
            "chat_guid": f"any;-;{phone}", "service": "iMessage", "line_phone": "+15102646604",
            "timestamp": "2026-11-14T12:00:00.000Z", "attachments": [], **extra}


def _post(client, payload):
    return client.post("/internal/inbound", json=payload, headers={"X-Internal-Secret": SECRET})


def _turns(store):
    def handler(kw):
        store.append(kw.get("messages") or [])
        return "ok"
    return handler


def test_a_vote_is_stored_and_answered_like_a_reply(db, client, driver, anthropic_stub, poll_ok):
    import agent_tools
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    agent_tools.dispatch_tool("send_poll", ASK, u.id)
    seen = []
    anthropic_stub.reply_with(_turns(seen))
    text = '[picked "5:30" on the poll "gym time today?"]'
    r = _post(client, _payload(u.phone, text, kinds=["poll_option"],
                               poll={"poll_id": "POLL-GUID-1", "title": "gym time today?", "option": "5:30",
                                     "selected": True, "options": ASK["options"]}))
    assert r.status_code == 200 and r.get_json() == {"ok": True, "known": True, "poll_vote": True}
    # A tap is a complete answer: the reply is armed on the near-instant band, not the 10–15s
    # text band (founder 2026-11-14: "i wasn't gonna send a follow up").
    from tests._sync import PENDING_TIMERS
    assert PENDING_TIMERS[u.phone].interval <= config.POLL_VOTE_BUFFER_S[1] <= 1
    driver.flush(u.phone)
    assert [m.body for m in _rows(db, u.id, "in")] == [text]
    assert seen and seen[0][0]["content"] == text, "the model sees the pick as the user's message"
    # and that topic is no longer open — the same ask can go out again
    _asks_again(u.id, ASK)


def test_a_titleless_vote_takes_its_title_from_our_row(db, client, driver, anthropic_stub, poll_ok):
    """iMessage polls have no title (the API field never renders) and the wire's `title` is the OPTION's
    title, so the sidecar's text can't name the poll — the row with provider_sid == poll_id can."""
    import agent_tools
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    agent_tools.dispatch_tool("send_poll", ASK, u.id)                       # provider_sid POLL-GUID-1
    seen = []
    anthropic_stub.reply_with(_turns(seen))
    r = _post(client, _payload(u.phone, '[picked "5:30" on the poll ""]', kinds=["poll_option"],
                               poll={"poll_id": "POLL-GUID-1", "title": "", "option": "5:30",
                                     "selected": True, "options": ASK["options"]}))
    assert r.status_code == 200 and r.get_json()["poll_vote"] is True
    driver.flush(u.phone)
    assert [m.body for m in _rows(db, u.id, "in")] == ['[picked "5:30" on the poll "gym time today?"]']
    # …and the gate sees that poll as answered
    _asks_again(u.id, ASK)


def test_a_real_length_vote_id_fits_the_row_and_the_idempotency_claim(db):
    """Live 2026-11-14 01:17 UTC: the first vote 500'd — provider_sid was VARCHAR(80), the vote id is
    121 chars — and processed_messages.message_sid (64) made the claim fail open. Both are 200 now."""
    from models import claim_message_sid, Message
    from sms import log_incoming
    u = make_user(db)
    sid = VOTE_ID % u.phone
    assert len(sid) > 100
    assert claim_message_sid(sid, u.id) is True
    assert claim_message_sid(sid, u.id) is False, "the second claim is the duplicate — the first one really landed"
    log_incoming(u.id, '[picked "x" on the poll "y"]', channel="imessage", provider_sid=sid)
    db.expire_all()
    assert db.query(Message).filter(Message.user_id == u.id, Message.provider_sid == sid).count() == 1


def test_a_deselect_is_dropped_before_any_model_turn(db, client, driver, anthropic_stub):
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    seen = []
    anthropic_stub.reply_with(_turns(seen))
    r = _post(client, _payload(u.phone, '[un-picked "5:30" on the poll "gym time today?"]', kinds=["poll_option"],
                               pid="POLL-GUID-1:%s:opt-2:deselected:2" % u.phone,
                               poll={"poll_id": "POLL-GUID-1", "title": "gym time today?", "option": "5:30",
                                     "selected": False, "options": ASK["options"]}))
    assert r.status_code == 200 and r.get_json() == {"ok": True, "known": True, "ignored": "poll_unvote"}
    driver.flush(u.phone)
    assert _rows(db, u.id, "in") == [] and seen == []


# ── admin: the founder's live render check ─────────────────────────────────────────

def test_admin_poll_send_bypasses_the_tool_flag_but_not_the_archive_guard(db, client, poll_ok, monkeypatch):
    monkeypatch.setattr(config, "SEND_POLL_TOOL_ENABLED", False)
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    r = client.post("/admin/poll/send", data={"user_id": u.id, "title": "renders in a dm?", "options": "yes | no"})
    assert r.status_code == 200 and r.get_json()["status"] == "ok"
    assert poll_ok == [(u.phone, "renders in a dm?", ["yes", "no"])]
    (row,) = [r for r in _rows(db, u.id, "out") if r.message_type == "poll"]
    assert row.message_type == "poll"
    from datetime import datetime, timezone
    u2 = make_user(db, preferred_channel="imessage", onboarding_step=3)
    u2.archived_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    r = client.post("/admin/poll/send", data={"user_id": u2.id, "title": "x?", "options": "a|b"})
    assert r.status_code == 400
    r = client.post("/admin/poll/send", data={"user_id": u.id, "title": "x?", "options": "only"})
    assert r.status_code == 400


# ── heartbeat: the proactive path gets the same tool (founder: "full fledged production") ──

def _hb_user(db, monkeypatch):
    from tests.tier1.test_heartbeat import _allow
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    _allow(monkeypatch, u)
    return u


def _hb_ticks(user_id):
    from tests.tier1.test_heartbeat import _ticks
    return _ticks(user_id)


def test_heartbeat_offers_send_poll_only_to_allowlisted_users(db, monkeypatch, anthropic_stub):
    import heartbeat
    from tests._fake_anthropic import ToolUse
    me = _hb_user(db, monkeypatch)
    other = make_user(db, preferred_channel="imessage", onboarding_step=3)
    monkeypatch.setattr(config, "SEND_POLL_USER_IDS", frozenset({me.id}))
    import shared_tools
    seen = {}
    def handler(kw):
        seen.setdefault("tools", []).append(set(shared_tools.offered(kw)))
        seen.setdefault("sys", []).append("".join(b["text"] for b in kw.get("system")))
        return ToolUse("stay_silent", {"reason": "quiet"})
    anthropic_stub.reply_with(handler)
    heartbeat.decide(me.id)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [other.phone])
    heartbeat.decide(other.id)
    assert "send_poll" in seen["tools"][0] and "ASK WITH A POLL" in seen["sys"][0]
    assert "send_poll" not in seen["tools"][1] and "ASK WITH A POLL" not in seen["sys"][1]


def test_heartbeat_send_poll_is_the_ticks_text(db, monkeypatch, anthropic_stub, poll_ok, imessage_sends, sms_capture):
    """send_poll on a tick: question bubble + poll go out from decide, NO heartbeat text on top,
    the tick is SPOKE with the poll's row body as its message (anti-repetition sees it)."""
    import heartbeat
    from tests._fake_anthropic import ToolUse
    u = _hb_user(db, monkeypatch)
    anthropic_stub.reply_with(lambda kw: ToolUse("send_poll", {"title": "gym time today?", "options": ["4", "5:30", "not today"], "topic": "gym time"}))
    heartbeat.heartbeat_tick(u.id)
    assert poll_ok == [(u.phone, "gym time today?", ["4", "5:30", "not today"])]
    assert imessage_sends == [(u.phone, "gym time today?")], "the question bubble and nothing else"
    assert not sms_capture
    tick = _hb_ticks(u.id)[-1]
    assert tick.spoke is True and tick.message == '[poll "gym time today?" (gym time): 4 / 5:30 / not today]'
    assert [r.message_type for r in _rows(db, u.id, "out")] == ["poll_question", "poll"], "no 'heartbeat' row on top"


def test_heartbeat_poll_refused_falls_through_to_text(db, monkeypatch, anthropic_stub, poll_ok, imessage_sends):
    """Same topic already open → the gate's line comes back as the tool result and the model
    sends a text instead; the tick is a normal spoke."""
    import agent_tools, heartbeat
    from tests._fake_anthropic import ToolUse
    u = _hb_user(db, monkeypatch)
    assert agent_tools.dispatch_tool("send_poll", {"title": "gym time today?", "options": ["4", "7"], "topic": "gym time"}, u.id).startswith("ok:")
    # An untapped poll is an ask in the thread: the anti-stack gate holds the heartbeat while it's
    # fresh (2026-11-26). Past that window and inside the poll's lifetime, the topic gate answers.
    monkeypatch.setattr(config, "HEARTBEAT_STACK_WINDOW_MINUTES", 30)
    for r in _rows(db, u.id, "out"):
        _age(db, r, 1)
    imessage_sends.clear()
    got = {}
    def handler(kw):
        msgs = kw.get("messages") or []
        last = msgs[-1]["content"] if msgs else ""
        if isinstance(last, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in last):
            got["result"] = next(b["content"] for b in last if b.get("type") == "tool_result")
            return ToolUse("send_text", {"message": "u still hitting the gym today?"})
        return ToolUse("send_poll", {"title": "when u going today?", "options": ["4", "7"], "topic": "gym time"})
    anthropic_stub.reply_with(handler)
    heartbeat.heartbeat_tick(u.id)
    assert got["result"].startswith("error:") and "already out as a poll" in got["result"]
    assert len(poll_ok) == 1, "no second poll on the same topic"
    assert imessage_sends == [(u.phone, "u still hitting the gym today?")]
    tick = _hb_ticks(u.id)[-1]
    assert tick.spoke is True and tick.message == "u still hitting the gym today?"


# ── 2026-11-18 watch (1 poll in 4 days): defaults, briefing + poll in one tick, a durable attempt ledger ──

def test_polls_are_the_default_for_the_recurring_asks_in_both_paths():
    """The misses were all the same three asks stated as sentences ('gym after', 'lift between
    12:30 and 3:30 if u want', 'thurs or sat could work for a run'). Both paths now say: those are
    polls, not sentences."""
    import agent_tools, heartbeat
    desc = agent_tools.SEND_POLL_TOOL["description"]
    assert "a poll, not a sentence" in desc and "gym time" in desc and "run day" in desc and "which dish" in desc
    from imessage_guide import build
    guide = build("Sam", ["send_poll"])
    assert "a poll, not a sentence" in guide and "Gym time" in guide
    assert "a poll, not a sentence" in heartbeat._POLL_GUIDANCE
    assert "send_text AND send_poll" in heartbeat._POLL_GUIDANCE and "briefing" in heartbeat._POLL_GUIDANCE


def test_heartbeat_can_send_the_briefing_and_a_poll_in_one_tick(db, monkeypatch, anthropic_stub, poll_ok, imessage_sends, sms_capture):
    """The morning briefing was exactly where 'legs after c104?' belonged, and the tick had to
    choose. Now: send_text + send_poll in one response → the text first, then the question bubble,
    then the poll; ONE tick row, message = text --- poll body; nothing sent twice."""
    import heartbeat
    from tests._fake_anthropic import MultiText, ToolUse
    u = _hb_user(db, monkeypatch)
    anthropic_stub.reply_with(lambda kw: MultiText(
        ToolUse("send_text", {"message": "62° and clear. c104 at 3 then ur free"}, id="t1"),
        ToolUse("send_poll", {"title": "legs after c104?", "options": ["right after", "tonight", "not today"], "topic": "gym time"}, id="t2"),
        stop_reason="tool_use"))
    heartbeat.heartbeat_tick(u.id)
    assert imessage_sends == [(u.phone, "62° and clear. c104 at 3 then ur free"), (u.phone, "legs after c104?")], "text first, then the question bubble"
    assert poll_ok == [(u.phone, "legs after c104?", ["right after", "tonight", "not today"])]
    assert not sms_capture
    ticks = _hb_ticks(u.id)
    assert len(ticks) == 1 and ticks[-1].spoke is True
    assert ticks[-1].message == '62° and clear. c104 at 3 then ur free --- [poll "legs after c104?" (gym time): right after / tonight / not today]'
    assert [r.message_type for r in _rows(db, u.id, "out")] == ["heartbeat", "poll_question", "poll"]


def test_every_poll_attempt_is_recorded_with_its_gate_answer(db, poll_ok):
    """Refusals only went to the web log, which deploys rotate away — so 'did it try and get
    blocked, or never try?' had no answer. poll_attempts keeps every call: source, title, topic,
    ok, and the exact result line."""
    import agent_tools
    from models import get_session, PollAttempt
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    assert agent_tools.dispatch_tool("send_poll", {**ASK, "topic": "gym time"}, u.id).startswith("ok:")
    blocked = agent_tools.dispatch_tool("send_poll", {**ASK, "topic": "gym time"}, u.id)
    assert blocked.startswith("error:")
    s = get_session()
    try:
        rows = s.query(PollAttempt).filter(PollAttempt.user_id == u.id).order_by(PollAttempt.id).all()
    finally:
        s.close()
    assert [(r.source, r.ok, r.topic) for r in rows] == [("coach", True, "gym time"), ("coach", False, "gym time")]
    assert rows[1].result.startswith("error:") and "already out as a poll" in rows[1].result
    assert rows[0].title == "gym time today?"


def test_reminder_times_and_yes_no_confirmations_are_poll_shaped_too():
    """Alex (u42, 2026-11-16): 'what time works' for study pings, 'lmk if u want them every
    week', 'want me to set a wake-up reminder?' — all asked in words. Those are polls."""
    import agent_tools, heartbeat
    desc = agent_tools.SEND_POLL_TOOL["description"]
    assert "reminder" in desc and "every week" in desc and "yes-or-no" in desc
    from imessage_guide import build
    guide = build("Sam", ["send_poll"])
    assert "what time a reminder should go" in guide and "yes or no to something you offered" in guide


def test_did_you_checks_are_polls_too():
    """2026-11-24 ledger read: 4 of the last 8 heartbeat asks were did-you checks ("u get it in",
    "u submit it yet", "u eat anything since chipotle", "push happen after the quiz") — the
    concrete yes/no the founder named on day one — and none was a poll, because the default list
    never named them. Shape: done / not yet / skipping it."""
    import agent_tools, heartbeat, imessage_guide
    for text, where in ((agent_tools.SEND_POLL_TOOL["description"], "tool"),
                        (imessage_guide.build("Sam", ["send_poll"]), "guide"),
                        (heartbeat._POLL_GUIDANCE, "heartbeat")):
        assert "did-you" in text, where
        assert "done / not yet / skipping it" in text, where


# ── 2026-11-26, before polls open to everyone: the read of 11-14→11-26 (6 polls, 6 taps, one user) ──

def _old_poll(db, u, title, *, days=0.0, hours=5.0):
    """A real poll row (iMessage, poll id) sent `days`/`hours` ago — past the 4h lifetime by default."""
    from datetime import datetime, timedelta, timezone
    from models import Message
    m = Message(user_id=u.id, direction="out", body=f'[poll "{title}": a / b]', message_type="poll",
                channel="imessage", provider_sid=f"POLL-{title}", delivery_status="sent",
                created_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days, hours=hours))
    db.add(m)
    db.commit()
    return m


def test_three_untapped_polls_in_a_row_stops_polls_until_a_tap_or_the_retry_window(db, poll_ok, monkeypatch):
    """Nothing tells us a recipient's iOS version, and a phone below iOS 26 shows a question
    bubble with nothing under it. A run of untapped polls is the only signal: after 3, ask in
    words — for 14 days, then one more try; a tap ends the streak; an admin send skips it."""
    import agent_tools, polls
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    for t in ("one?", "two?"):
        _old_poll(db, u, t)
    assert agent_tools.dispatch_tool("send_poll", ASK, u.id).startswith("ok:"), "two untapped is not a streak"
    _age(db, [r for r in _rows(db, u.id, "out") if r.message_type == "poll"][-1], 6)
    out = agent_tools.dispatch_tool("send_poll", {"title": "sleep?", "options": ["good", "rough"]}, u.id)
    assert out.startswith("error:") and "got no tap" in out and "ask in words" in out
    assert polls.proactive_ok(u.id) is False
    assert polls.send_poll_to_user(u.id, "render check?", ["yes", "no"], source="admin").startswith("ok:")
    _age(db, [r for r in _rows(db, u.id, "out") if r.message_type == "poll"][-1], 6)
    _vote(db, u, "render check?", "yes")
    assert agent_tools.dispatch_tool("send_poll", {"title": "sleep?", "options": ["good", "rough"]}, u.id).startswith("ok:")

    v = make_user(db, preferred_channel="imessage", onboarding_step=3)
    for t in ("one?", "two?", "three?"):
        _old_poll(db, v, t, days=config.POLL_UNTAPPED_RETRY_DAYS + 1)
    assert agent_tools.dispatch_tool("send_poll", ASK, v.id).startswith("ok:"), "past the retry window: one more try"
    monkeypatch.setattr(config, "POLL_UNTAPPED_STREAK", 0)
    assert polls.untapped_streak(db, u.id) is False


def test_an_sms_numbered_list_never_counts_toward_the_untapped_streak(db, poll_ok, sms_capture):
    import agent_tools
    u = make_user(db, onboarding_step=3)
    for i in range(4):
        assert agent_tools.dispatch_tool("send_poll", {"title": f"q{i}?", "options": ["a", "b"]}, u.id).startswith("ok:")
        for r in _rows(db, u.id, "out"):
            _age(db, r, 6)


def test_proactive_paths_offer_a_poll_only_where_it_lands_as_a_poll(db, poll_ok, monkeypatch, anthropic_stub):
    """Heartbeat and reminders: the flag, setup done, on iMessage, room under the open cap. An
    SMS user never gets an unprompted numbered list; mid-setup nobody gets a poll from any
    model path (the setup gate used to cover only source='coach')."""
    import heartbeat, polls
    from tests._fake_anthropic import ToolUse
    from tests.tier1.test_heartbeat import _allow
    ok = make_user(db, preferred_channel="imessage", onboarding_step=3)
    sms_user = make_user(db, onboarding_step=3)
    mid_setup = make_user(db, preferred_channel="imessage", onboarding_step=2)
    assert polls.proactive_ok(ok.id) is True
    assert polls.proactive_ok(sms_user.id) is False
    assert polls.proactive_ok(mid_setup.id) is False
    out = polls.send_poll_to_user(mid_setup.id, "gym time today?", ["4", "7"], source="heartbeat")
    assert out.startswith("error:") and "during setup" in out
    monkeypatch.setattr(config, "SEND_POLL_USER_IDS", frozenset({sms_user.id}))
    assert polls.proactive_ok(ok.id) is False, "the allowlist still narrows it"
    monkeypatch.setattr(config, "SEND_POLL_USER_IDS", frozenset())
    for t in ("gym?", "lunch?"):
        _old_poll(db, ok, t, hours=1)
    assert polls.proactive_ok(ok.id) is False, "two open polls: no third from a proactive path"

    seen = []
    import shared_tools
    anthropic_stub.reply_with(lambda kw: (seen.append(set(shared_tools.offered(kw))),
                                          ToolUse("stay_silent", {"reason": "quiet"}))[1])
    _allow(monkeypatch, sms_user)
    heartbeat.decide(sms_user.id)
    assert "send_poll" not in seen[-1]


@pytest.mark.parametrize("text,expected", [
    ("lab get in?", True),
    ("u submit it yet? 👀", True),
    ("push happen after the quiz?", True),
    ("59° and overcast. big glass of water first", False),
    ("cs70 hw due tmrw 4pm. legs after c104?", True),
    ("legs today? or tmrw?", False),
    ("lab get in?\nalso drink water", False),
    ("u see this? https://app.cued.fit/c/gcal/abc", False),
    ("so the hw is due at 4 and lecture runs till 5 and then discussion after that, u still lifting?", False),
    ("", False),
])
def test_lone_short_question_is_only_a_shape_check(text, expected):
    import polls
    assert polls.lone_short_question(text) is expected


def test_a_lone_question_in_words_goes_back_once_and_comes_out_a_poll(db, monkeypatch, anthropic_stub, poll_ok, imessage_sends, sms_capture):
    """Live 2026-11-25 00:19 PT (user 51): "lab get in?" as a sentence, after did-you checks
    became polls in the prompt. With send_poll in hand a lone short question is handed back
    ONCE; the model re-decides. Here it takes the poll: question bubble + poll, no text."""
    import heartbeat
    from models import get_session, PollAttempt
    from tests._fake_anthropic import ToolUse
    u = _hb_user(db, monkeypatch)
    got = {"calls": 0}
    def handler(kw):
        got["calls"] += 1
        last = (kw.get("messages") or [])[-1]["content"]
        if isinstance(last, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in last):
            got["result"] = next(b["content"] for b in last if b.get("type") == "tool_result")
            return ToolUse("send_poll", {"title": "lab get in?", "options": ["done", "not yet", "skipping it"], "topic": "lab"})
        return ToolUse("send_text", {"message": "lab get in?"})
    anthropic_stub.reply_with(handler)
    heartbeat.heartbeat_tick(u.id)
    assert got["calls"] == 2 and got["result"].startswith("not sent yet") and "send_poll" in got["result"]
    assert poll_ok == [(u.phone, "lab get in?", ["done", "not yet", "skipping it"])]
    assert imessage_sends == [(u.phone, "lab get in?")], "the question bubble, once — never the text on top"
    assert [r.message_type for r in _rows(db, u.id, "out")] == ["poll_question", "poll"]
    tick = _hb_ticks(u.id)[-1]
    assert tick.spoke is True and tick.message == '[poll "lab get in?" (lab): done / not yet / skipping it]'
    s = get_session()
    try:
        rows = s.query(PollAttempt).filter(PollAttempt.user_id == u.id).order_by(PollAttempt.id).all()
    finally:
        s.close()
    assert [(r.source, r.ok) for r in rows] == [("heartbeat", False), ("heartbeat", True)]
    assert rows[0].result.startswith("nudge:") and rows[0].title == "lab get in?"


def test_the_same_text_again_after_the_look_back_is_final_and_sent_once(db, monkeypatch, anthropic_stub, poll_ok, imessage_sends):
    """Warmth isn't a pick ("u going home for thanksgiving?"): the model repeats send_text and it
    goes out as written — one extra round, never a second look back, never a loop."""
    import heartbeat
    from tests._fake_anthropic import ToolUse
    u = _hb_user(db, monkeypatch)
    calls = []
    anthropic_stub.reply_with(lambda kw: (calls.append(1), ToolUse("send_text", {"message": "u going home for thanksgiving?"}))[1])
    heartbeat.heartbeat_tick(u.id)
    assert len(calls) == 2 and not poll_ok
    assert imessage_sends == [(u.phone, "u going home for thanksgiving?")]
    assert _hb_ticks(u.id)[-1].message == "u going home for thanksgiving?"


def test_no_look_back_for_a_statement_an_sms_user_or_with_the_flag_off(db, monkeypatch, anthropic_stub, poll_ok, imessage_sends, sms_capture):
    import heartbeat
    from tests._fake_anthropic import ToolUse
    from tests.tier1.test_heartbeat import _allow
    u = _hb_user(db, monkeypatch)
    calls = []
    def say(msg):
        anthropic_stub.reply_with(lambda kw: (calls.append(1), ToolUse("send_text", {"message": msg}))[1])
    say("61° and clear today. big glass of water before anything else")
    assert heartbeat.decide(u.id)[:2] == (True, "61° and clear today. big glass of water before anything else")
    assert len(calls) == 1
    monkeypatch.setattr(config, "HEARTBEAT_POLL_NUDGE_ENABLED", False)
    say("lab get in?")
    assert heartbeat.decide(u.id)[:2] == (True, "lab get in?") and len(calls) == 2
    monkeypatch.setattr(config, "HEARTBEAT_POLL_NUDGE_ENABLED", True)
    plain = make_user(db, onboarding_step=3)
    _allow(monkeypatch, plain)
    assert heartbeat.decide(plain.id)[:2] == (True, "lab get in?") and len(calls) == 3


def _reminder_due(db, user, text):
    from models import Reminder
    from reminders import create_reminder
    rec = create_reminder(user.id, text, "15:00")
    db.expire_all()
    return rec["id"], db.get(Reminder, rec["id"]).fire_at


def test_a_reminder_that_is_a_question_goes_out_as_a_poll(db, anthropic_stub, poll_ok, imessage_sends, sms_capture):
    """User 42, 2026-11-24→25: "got time for internship or research apps rn?" three times in
    words — the reminder path had no poll. The model marks it in its text (question, then a
    POLL line — no tool, the cached voice prefix stays tool-less); code sends question + poll."""
    from datetime import timedelta
    from models import Reminder
    from reminders import fire_due
    seen = {}
    def handler(kw):
        seen["instruction"] = kw["messages"][0]["content"]
        seen["tools"] = kw.get("tools")
        return "got time for internship or research apps rn?\nPOLL: yeah / not now / later tonight"
    anthropic_stub.reply_with(handler)
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    rid, fire_at = _reminder_due(db, u, "ask if i have time for internship or research apps")
    assert fire_due(now=fire_at + timedelta(seconds=30)) == 1
    assert "POLL: a / b / c" in seen["instruction"] and not seen["tools"]
    assert imessage_sends == [(u.phone, "got time for internship or research apps rn?")]
    assert poll_ok == [(u.phone, "got time for internship or research apps rn?", ["yeah", "not now", "later tonight"])]
    out = _rows(db, u.id, "out")
    assert [r.message_type for r in out] == ["poll_question", "poll"]
    assert out[-1].body == ('[poll "got time for internship or research apps rn?" '
                            '(reminder ask if i have time for internship or research apps): yeah / not now / later tonight]')
    assert not any("POLL:" in r.body for r in out)
    db.expire_all()
    row = db.get(Reminder, rid)
    assert row.active is False and row.sent_count == 1, "a one-off closes exactly as before"
    from engagement_tracker import has_unanswered_proactive
    assert has_unanswered_proactive(u.id, 180) is True, "an untapped poll is an ask in the thread: no nudge on top"


def test_a_poll_line_never_reaches_a_phone(db, anthropic_stub, poll_ok, imessage_sends, sms_capture, monkeypatch):
    """SMS user / flag off / the gate refuses / a malformed line: the question goes out in words,
    once, and the POLL line is dropped."""
    from datetime import timedelta
    import reminders
    from reminders import fire_due
    seen = {}
    def handler(kw):
        seen["instruction"] = kw["messages"][0]["content"]
        return "got time for apps rn?\nPOLL: yeah / not now"
    anthropic_stub.reply_with(handler)

    plain = make_user(db, onboarding_step=3)
    rid, fire_at = _reminder_due(db, plain, "ask about apps")
    assert fire_due(now=fire_at + timedelta(seconds=30)) == 1
    assert "POLL:" not in seen["instruction"], "never offered where it can't land as a poll"
    assert sms_capture[-1] == (plain.phone, "got time for apps rn?") and not poll_ok

    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    rid, fire_at = _reminder_due(db, u, "ask about apps")
    _old_poll(db, u, "gym?", hours=1)
    real = reminders._poll_ok
    monkeypatch.setattr(reminders, "_poll_ok", lambda user, row: True)   # offered, then the cap fills
    _old_poll(db, u, "lunch?", hours=1)
    assert fire_due(now=fire_at + timedelta(seconds=30)) == 1
    assert not poll_ok and imessage_sends[-1] == (u.phone, "got time for apps rn?")
    assert _rows(db, u.id, "out")[-1].message_type == "reminder"
    monkeypatch.setattr(reminders, "_poll_ok", real)

    assert reminders._split_poll("go run\nPOLL: only one") == ("go run", None)
    assert reminders._split_poll("creatine time") == ("creatine time", None)
    assert reminders._split_poll("POLL: a / b") == ("", None)
    assert reminders._split_poll("u free?\npoll:  yeah /  nah ") == ("u free?", ["yeah", "nah"])


def test_a_standing_interval_ping_is_never_a_poll(db):
    import reminders
    from models import Reminder
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    assert reminders._poll_ok(u, Reminder(user_id=u.id, text="drink water", every_hours=2)) is False
    assert reminders._poll_ok(u, Reminder(user_id=u.id, text="ask about apps")) is True


def test_a_read_receipt_skips_a_vote_id(db):
    """A vote's id isn't a message the provider can mark read — every receipt after a tap was
    ok=False. Read up to their latest real message."""
    from models import Message
    from read_receipts import _latest_inbound_sid
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    db.add(Message(user_id=u.id, direction="in", body="ok", message_type="freeform", channel="imessage",
                   provider_sid="spc-msg-real-1", delivery_status="delivered"))
    db.add(Message(user_id=u.id, direction="in", body='[picked "yeah" on the poll "q?"]', message_type="freeform",
                   channel="imessage", delivery_status="delivered",
                   provider_sid="spc-msg-c1c1ba8e:+15105550137:DF5325D5-E037:selected:1795673393820"))
    db.commit()
    assert _latest_inbound_sid(u.id)[1] == "spc-msg-real-1"


# ── 2026-11-30 read, four days after polls opened (12 polls, 3 people, 8 of them user 42's) ──

APPS = "hey check if u have time for internship or research applications"


def _fire_apps_reminder(db, u, anthropic_stub, title, *, text=APPS):
    """One due reminder with `text`, composed as `title` + a POLL line, fired now. The sends
    here are hours apart in life: the in-memory seconds-window duplicate guard is cleared."""
    from datetime import timedelta
    import sms
    from reminders import fire_due
    sms.reset_outbound_dedup()
    anthropic_stub.reply_with(lambda kw: f"{title}\nPOLL: yeah / not tonight / tmrw")
    rid, fire_at = _reminder_due(db, u, text)
    assert fire_due(now=fire_at + timedelta(seconds=30)) == 1
    return rid


def test_sibling_reminders_with_the_same_text_are_one_question(db, anthropic_stub, poll_ok, imessage_sends, sms_capture):
    """User 42 has TEN recurring reminders with the same text (one per slot of his week), and
    the topic was "reminder <id>" — ten different questions to the gate. Live 2026-11-28: the
    apps poll at 14:00 PT got no tap and no text, and the 20:00 one went out as a poll again.
    The topic is the reminder's TEXT now: while he's said nothing since an untapped poll of
    this question, the next one is the question in words (the reminder still fires — he asked
    for it); anything from him and it's a poll again."""
    import polls
    from models import Message
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    _fire_apps_reminder(db, u, anthropic_stub, "got time for internship or research apps today?")
    first = _rows(db, u.id, "out")[-1]
    topic = polls.reminder_topic(APPS)
    assert first.message_type == "poll" and polls.poll_topic(first.body) == topic
    assert len(topic) <= polls.MAX_TOPIC_CHARS and topic.startswith("reminder hey check if u have time")

    for r in _rows(db, u.id, "out"):        # six hours on: past the 4h lifetime, the open-poll gate is blind to it
        _age(db, r, 6)
    _fire_apps_reminder(db, u, anthropic_stub, "u got time for internship or research apps tonight")
    out = _rows(db, u.id, "out")
    assert len(poll_ok) == 1, "no second poll of the same question into silence"
    assert out[-1].message_type == "reminder" and out[-1].body == "u got time for internship or research apps tonight"
    assert polls.proactive_ok(u.id) is True, "one question into silence is not a reason to stop polls"

    db.add(Message(user_id=u.id, direction="in", body="just ate 2 hot dogs", message_type="freeform",
                   channel="imessage", delivery_status="delivered"))
    db.commit()
    _fire_apps_reminder(db, u, anthropic_stub, "got time for internship or research apps tonight")
    assert len(poll_ok) == 2 and _rows(db, u.id, "out")[-1].message_type == "poll", "he's back: a poll again"

    other = make_user(db, preferred_channel="imessage", onboarding_step=3)
    _fire_apps_reminder(db, other, anthropic_stub, "got time for apps today?")
    for r in _rows(db, other.id, "out"):
        _age(db, r, 6)
    _fire_apps_reminder(db, other, anthropic_stub, "u free to call ur mom tonight?", text="ask if i can call my mom")
    assert _rows(db, other.id, "out")[-1].message_type == "poll", "a different reminder is a different question"


def test_the_silence_rule_is_the_reminder_paths_only(db, poll_ok):
    """The heartbeat reads the thread and decides; a reminder is a row on a clock that can't.
    Only the clock gets the 'nothing since the last one' rule."""
    import agent_tools, polls
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    assert agent_tools.dispatch_tool("send_poll", {**ASK, "topic": "gym time"}, u.id).startswith("ok:")
    _age(db, _rows(db, u.id, "out")[-1], 6)
    assert polls.send_poll_to_user(u.id, "legs today?", ["after class", "tonight"], topic="gym time",
                                   source="heartbeat").startswith("ok:")


def test_the_untapped_streak_counts_questions_not_rows(db, poll_ok):
    """"Three untapped polls → their phone can't show one" assumed three different asks. One
    recurring question on a clock is one signal however many times it fires: user 42 on
    2026-11-30 had two untapped (the apps reminder, a dinner check) after four taps that week,
    and the next apps reminder would have switched his polls off for 14 days. Rows sent before
    this change carry "reminder <id>" — they resolve to the reminder's text."""
    import polls
    from models import Message, Reminder
    from reminders import create_reminder
    u = make_user(db, preferred_channel="imessage", onboarding_step=3)
    ids = [create_reminder(u.id, APPS, t)["id"] for t in ("12:30", "21:30")]
    assert all(db.get(Reminder, i) is not None for i in ids)

    def sent(body, hours):
        from datetime import datetime, timedelta, timezone
        m = Message(user_id=u.id, direction="out", body=body, message_type="poll", channel="imessage",
                    provider_sid=f"POLL-{hours}", delivery_status="sent",
                    created_at=datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours))
        db.add(m)
        db.commit()

    sent(f'[poll "got time for apps today" (reminder {ids[0]}): yeah / not today]', 30)
    sent('[poll "eat anything since the shake?" (dinner check): yeah / not yet]', 20)
    sent(f'[poll "got time tonight for apps?" (reminder {ids[1]}): yeah / tmrw]', 10)
    sent(f'[poll "got time for apps rn" ({polls.reminder_topic(APPS)}): yeah / later]', 5)
    assert polls.untapped_streak(db, u.id) is False, "four rows, two questions"
    assert polls.proactive_ok(u.id) is True
    sent('[poll "legs today?" (gym time): after class / tonight / not today]', 4.5)
    assert polls.untapped_streak(db, u.id) is True, "a third DIFFERENT question with no tap is the signal"
    _vote(db, u, "legs today?", "tonight")
    assert polls.untapped_streak(db, u.id) is False

    v = make_user(db, preferred_channel="imessage", onboarding_step=3)
    for i in range(5):
        _old_poll(db, v, f"gym time {i}?", hours=30 - i).body = '[poll "legs today?" (gym time): a / b]'
    db.commit()
    assert polls.untapped_streak(db, v.id) is False
    _old_poll(db, v, "gym time 5?").body = '[poll "legs today?" (gym time): a / b]'
    db.commit()
    assert polls.untapped_streak(db, v.id) is True, "six of one question, never once tapped: that phone shows nothing"


@pytest.mark.parametrize("text,expected", [
    # live heartbeat lines, 2026-10-20 → 11-30: 26 lone questions went out with no "?" at all
    ("u eat anything since the oats", True),
    ("u get 61c in", True),
    ("u still doing ur daily pushups", True),
    ("u end up eating the hot pockets", True),
    ("u eat dinner yet", True),
    ("how'd the quiz go", True),
    ("how was the break", True),
    ("fc build closes at midnight. u submit it yet", True),
    ("pull's next, u going at 6", True),
    ("btw legs never happened sunday, no stress. what day works this weekend", True),
    ("did u weigh in this morning", True),
    # statements and instructions stay out
    ("nothing logged yet today. get real food in before legs", False),
    ("63° and clear, glass of water first", False),
    ("good luck on 61c tmrw", False),
    ("morning. practice till 7 today", False),
    ("seminar's done. eat real food then do that old 61c midterm timed", False),
    ("happy thanksgiving. enjoy the food, no tracking stress today", False),
    ("u got this.", False),
    ("do 10 pushups before bed", False),
    ("u eat yet\nalso drink water", False),
    ("u see the link https://app.cued.fit/c/gcal/abc", False),
    ("so the hw is due at 4 and lecture runs till 5 and then discussion after that u still lifting", False),
])
def test_a_question_without_a_question_mark_is_still_a_question(text, expected):
    import polls
    assert polls.lone_short_question(text) is expected


def test_a_did_you_check_with_no_question_mark_gets_the_look_back(db, monkeypatch, anthropic_stub, poll_ok, imessage_sends, sms_capture):
    """The look-back fired zero times in its first four days: it wanted exactly one "?", and
    this voice drops it ("u eat anything yet today")."""
    import heartbeat
    from tests._fake_anthropic import ToolUse
    u = _hb_user(db, monkeypatch)
    calls = []

    def handler(kw):
        calls.append(1)
        last = (kw.get("messages") or [])[-1]["content"]
        if isinstance(last, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in last):
            return ToolUse("send_poll", {"title": "u eat anything since the oats", "topic": "ate since oats",
                                         "options": ["yeah", "not yet", "about to"]})
        return ToolUse("send_text", {"message": "u eat anything since the oats"})
    anthropic_stub.reply_with(handler)
    heartbeat.heartbeat_tick(u.id)
    assert len(calls) == 2
    assert poll_ok == [(u.phone, "u eat anything since the oats", ["yeah", "not yet", "about to"])]
    assert [r.message_type for r in _rows(db, u.id, "out")] == ["poll_question", "poll"]


# ─── a question they already answered (production 2026-12-19, user 51) ───────
# "How'd CS 70 go?" answered Friday night, asked again Saturday afternoon: the gate only knew open polls. Not a block:
# the asker is shown the answer once and decides ("not sure yet" can be worth asking again).

def _answered(db, u, title, topic, pick, hours_ago):
    from datetime import datetime, timedelta, timezone
    from models import Message
    from polls import poll_row_body
    at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=hours_ago)
    for d, body, kind in (("out", poll_row_body(title, [pick, "other"], topic), "poll"),
                          ("in", f'[picked "{pick}" on the poll "{title}"]', "freeform")):
        db.add(Message(user_id=u.id, direction=d, body=body, message_type=kind, channel="imessage",
                       provider_sid=f"p{title}{hours_ago}" if d == "out" else None, created_at=at + timedelta(minutes=d == "in")))
        db.commit()


def test_a_question_they_answered_comes_back_once_with_the_answer(db, poll_ok):
    from agent_tools import begin_turn, handle_send_poll
    u = make_user(db, preferred_channel="imessage")
    _answered(db, u, "How'd CS 70 go?", "cs70 final", "Not sure yet", 17)
    ask = {"title": "CS 70 feel alright?", "options": ["Yeah", "Rough"], "topic": "cs70 final"}
    begin_turn(u.id)
    first = handle_send_poll(u.id, ask)
    assert first.startswith("not sent yet") and 'picked "Not sure yet"' in first and "How'd CS 70 go?" in first and not poll_ok
    assert handle_send_poll(u.id, ask).startswith("ok:") and len(poll_ok) == 1        # its second word is final


def test_a_daily_question_and_an_unrelated_one_go_straight_out(db, poll_ok):
    from polls import already_answered
    u = make_user(db, preferred_channel="imessage")
    for h in (30, 54, 78):
        _answered(db, u, "Gym time today?", "gym time", "5pm", h)
    assert already_answered(u.id, "Gym time today?", "gym time") is None
    assert already_answered(u.id, "Eaten yet?", "lunch") is None
    from tests.factories import midday_tz
    v = make_user(db, preferred_channel="imessage", user_timezone=midday_tz())
    for h in (0.01, 48, 72):                                        # … but not when today's is already in
        _answered(db, v, "Gym time today?", "gym time", "5pm", h)
    assert "already answered" in already_answered(v.id, "Gym time today?", "gym time")


def test_the_heartbeat_is_shown_the_answer_before_anything_goes_out(db, monkeypatch, anthropic_stub, poll_ok, imessage_sends):
    import heartbeat
    from tests._fake_anthropic import ToolUse
    u = _hb_user(db, monkeypatch)
    _answered(db, u, "How'd CS 70 go?", "cs70 final", "Fine", 17)
    got = {"calls": 0}

    def handler(kw):
        got["calls"] += 1
        last = (kw.get("messages") or [])[-1]["content"]
        if isinstance(last, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in last):
            got["result"] = next(b["content"] for b in last if b.get("type") == "tool_result")
            return ToolUse("stay_silent", {"reason": "they said it went fine"})
        return ToolUse("send_poll", {"title": "How'd CS 70 go?", "options": ["good", "bad"], "topic": "cs70 final"})
    anthropic_stub.reply_with(handler)
    heartbeat.heartbeat_tick(u.id)
    assert got["calls"] == 2 and 'picked "Fine"' in got["result"] and not poll_ok and not imessage_sends
