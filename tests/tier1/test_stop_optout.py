"""STOP opt-out flow (optout.handle_optout_flow) — deliberately high-friction to
prevent ACCIDENTAL opt-outs. Trigger is "STOP"/"UNSUBSCRIBE" as the whole message (any case,
period optional), which sends a confirmation; only a second STOP opts out; "pause" pauses; any inbound
resumes. Flag-gated."""
from __future__ import annotations

import pytest

import config


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "STOP_OPTOUT_ENABLED", True)
    monkeypatch.setattr(config, "STOP_PAUSE_DAYS", 4)
    yield


def _run(db, user, body):
    from models import get_session, User
    from optout import handle_optout_flow
    s = get_session()
    try:
        u = s.get(User, user.id)
        terminal = handle_optout_flow(s, u, body, channel="imessage")
        s.commit()
        return terminal
    finally:
        s.close()


def _reget(db, uid):
    from models import get_session, User
    s = get_session()
    try:
        return s.get(User, uid)
    finally:
        s.close()


# ─── trigger precision (no accidental opt-outs) ───────────────────────────────

@pytest.mark.parametrize("body,triggers", [
    ("STOP.", True), ("UNSUBSCRIBE.", True), (" STOP. ", True),   # the old exact form still works
    ("STOP", True), ("stop", True), ("Stop.", True), ("STOP!", True), ("unsubscribe", True),  # no period / any case (2026-09-23)
    ("stop asking me questions", False), ("STOP MESSAGING ME", False), ("please STOP.", False),  # not the whole message
    ("stopping by the gym", False), ("", False),
])
def test_trigger_is_the_whole_message_any_case(db, sms_capture, body, triggers):
    from tests.factories import make_user
    user = make_user(db)
    terminal = _run(db, user, body)
    u = _reget(db, user.id)
    if triggers:
        assert terminal is True and u.pending_optout_confirm is True
        assert any("reply STOP again" in m for _p, m in sms_capture)   # confirmation sent
        assert u.opted_out is False                                # NOT opted out yet
    else:
        assert terminal is False and u.pending_optout_confirm is False and u.opted_out is False


# ─── confirmation resolution ──────────────────────────────────────────────────

def test_second_stop_confirms_optout(db, sms_capture):
    from tests.factories import make_user
    user = make_user(db)
    _run(db, user, "stop")                        # triggers confirmation (no period, lowercase)
    assert _reget(db, user.id).pending_optout_confirm is True
    terminal = _run(db, user, "STOP")             # confirm (no period)
    u = _reget(db, user.id)
    assert terminal is True and u.opted_out is True and u.pending_optout_confirm is False
    assert any("off the texts" in m for _p, m in sms_capture)     # goodbye


def test_pause_takes_days_off_not_optout(db, sms_capture):
    from tests.factories import make_user
    user = make_user(db)
    _run(db, user, "STOP.")
    terminal = _run(db, user, "pause")
    u = _reget(db, user.id)
    assert terminal is True and u.opted_out is False and u.quiet_until is not None
    assert any("going quiet" in m for _p, m in sms_capture)


def test_anything_else_cancels_confirmation_and_stays(db, sms_capture):
    from tests.factories import make_user
    user = make_user(db)
    _run(db, user, "STOP.")
    terminal = _run(db, user, "nvm i meant stop asking me stuff")
    u = _reget(db, user.id)
    assert terminal is False                       # not terminal — coach handles it
    assert u.opted_out is False and u.pending_optout_confirm is False


# ─── resume: any inbound brings them back ─────────────────────────────────────

def test_any_inbound_resumes_opted_out_user(db):
    from tests.factories import make_user
    from models import get_session, User
    user = make_user(db)
    s = get_session()
    try:
        s.get(User, user.id).opted_out = True
        s.commit()
    finally:
        s.close()
    terminal = _run(db, user, "yo what's good")    # any inbound
    u = _reget(db, user.id)
    assert terminal is False                        # not terminal — coach responds
    assert u.opted_out is False


# ─── suppression + flag off ───────────────────────────────────────────────────

def test_opted_out_suppresses_sends(db, monkeypatch, sms_capture):
    from tests.factories import make_user
    from models import get_session, User
    from sms import send_sms
    user = make_user(db, phone="+15105557777")
    s = get_session()
    try:
        s.get(User, user.id).opted_out = True
        s.commit()
    finally:
        s.close()
    send_sms(user.phone, "proactive nudge", user_id=user.id, message_type="heartbeat")
    assert not any("proactive nudge" in m for _p, m in sms_capture), "sent to an opted-out user"


def test_heartbeat_guardrail_blocks_opted_out(db):
    from tests.factories import make_user
    from models import get_session, User
    from heartbeat import guardrail_reason
    user = make_user(db)
    s = get_session()
    try:
        u = s.get(User, user.id)
        u.opted_out = True
        s.commit()
        assert guardrail_reason(u, s) == "opted_out"
    finally:
        s.close()


def test_flag_off_is_noop(db, monkeypatch, sms_capture):
    from tests.factories import make_user
    monkeypatch.setattr(config, "STOP_OPTOUT_ENABLED", False)
    user = make_user(db)
    terminal = _run(db, user, "STOP.")
    assert terminal is False                        # no opt-out machinery when disabled
    assert _reget(db, user.id).pending_optout_confirm is False


# ── production 2026-12-06 12:11 pm, user 106: "I want to opt out of this service" ─────────────────────────────

@pytest.mark.parametrize("body", [
    "I want to opt out of this service",                    # the production text
    "opt me out", "i'd like to opt-out please", "please unsubscribe me", "Unsubscribe me from this",
    "cancel my account", "can you delete my account.", "I want to cancel this service", "remove me from this service",
    "take me off your list", "I don't want this service anymore",
])
def test_asking_to_leave_in_a_sentence_gets_the_same_confirmation_as_stop(db, sms_capture, body):
    """She was told "I can't close your account from here" and "you might still get a rare text from me, at most 2
    a day". Someone who asks to leave gets the one confirmation, and a second STOP ends it."""
    from tests.factories import make_user
    user = make_user(db)
    assert _run(db, user, body) is True
    u = _reget(db, user.id)
    assert u.pending_optout_confirm is True and u.opted_out is False
    assert any("reply STOP again" in m for _p, m in sms_capture)
    assert _run(db, user, "STOP") is True and _reget(db, user.id).opted_out is True


@pytest.mark.parametrize("body", [
    "stop asking me questions", "STOP MESSAGING ME",        # founder 2026-09-23: a stop inside a sentence does nothing here
    "how do i opt out?", "can I cancel my account if I don't like it?",          # a question: the coach answers it
    "i opted out of the dining plan this semester", "opting out of leg day lol",
    "cancel my 3pm reminder", "delete that meal", "remove the squats from my card",
    "i unsubscribed from like 5 newsletters today and still got spam, anyway i had eggs and toast for breakfast and then "
    "a big bowl of pasta for lunch, can you log those and tell me where i'm at for protein",
])
def test_other_sentences_are_left_to_the_coach(db, sms_capture, body):
    from tests.factories import make_user
    user = make_user(db)
    assert _run(db, user, body) is False
    u = _reget(db, user.id)
    assert u.pending_optout_confirm is False and u.opted_out is False and not sms_capture


def test_switched_off_only_the_whole_message_counts(db, sms_capture, monkeypatch):
    from tests.factories import make_user
    monkeypatch.setattr(config, "STOP_PLAIN_WORDS_ENABLED", False)
    user = make_user(db)
    assert _run(db, user, "I want to opt out of this service") is False
    assert _run(db, user, "STOP") is True


# ── production 2026-12-06 3:12 pm, user 104: "I can't stop my texts completely" ───────────────────────────────

def test_the_coach_can_start_the_opt_out_itself(db, sms_capture):
    """"delete all" … "everything" … "clear my account essentially" … "Just two and three" (stop the water reminders
    and my texts) → "I can't stop my texts completely, but I've turned them down as far as they go: at most 2 a
    day". The coach had no way to stop its own texts, so it said so. Now it has one."""
    from agent_tools import dispatch_tool, STOP_ALL_TEXTS_TOOL
    from tests.factories import make_user
    user = make_user(db, onboarding_step=3)
    out = dispatch_tool("stop_all_texts", {"reason": "stop the water reminders and your texts"}, user.id)
    assert out.startswith("ok:") and "write nothing else" in out
    u = _reget(db, user.id)
    assert u.pending_optout_confirm is True and u.opted_out is False
    assert sum("reply STOP again" in m for _p, m in sms_capture) == 1
    again = dispatch_tool("stop_all_texts", {}, user.id)                 # asked once, not on every call
    assert again.startswith("ok:") and sum("reply STOP again" in m for _p, m in sms_capture) == 1
    assert _run(db, user, "STOP") is True and _reget(db, user.id).opted_out is True
    d = STOP_ALL_TEXTS_TOOL["description"]
    assert "NEVER tell anyone you can't stop your texts" in d and "set_checkin_level" in d


def test_clear_my_account_reads_as_asking_to_leave(db, sms_capture):
    from tests.factories import make_user
    user = make_user(db)
    assert _run(db, user, "clear my account essentially") is True
    assert _reget(db, user.id).pending_optout_confirm is True


def test_the_tool_is_offered_only_when_the_opt_out_flow_is_on(db, monkeypatch):
    from capabilities import CAPABILITIES
    from types import SimpleNamespace as NS
    cap = {c.id: c for c in CAPABILITIES}["stop_texts"]
    assert cap.tools == ("stop_all_texts",) and cap.enabled(NS()) is True
    monkeypatch.setattr(config, "STOP_OPTOUT_ENABLED", False)
    assert cap.enabled(NS()) is False
    from agent_tools import dispatch_tool
    from tests.factories import make_user
    user = make_user(db, onboarding_step=3)
    out = dispatch_tool("stop_all_texts", {}, user.id)
    assert out.startswith("error:") and "reply STOP" in out and _reget(db, user.id).pending_optout_confirm is not True

