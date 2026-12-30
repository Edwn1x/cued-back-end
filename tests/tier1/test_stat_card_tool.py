"""send_stat_card: the coach drops an rsf / macros / week picture card into the thread.
The tool validates and QUEUES; app.py sends the card right after the reply text, so
the thread reads coach line → card (the founder's mockups)."""

from datetime import datetime, timedelta, timezone

import pytest

from tests.factories import make_user
from tests._fake_anthropic import ToolUse


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def turn():
    from agent_tools import begin_turn, pop_turn_state
    started = []

    def _start(uid):
        begin_turn(uid)
        started.append(uid)
    yield _start
    for uid in started:
        pop_turn_state(uid)


def test_tool_queues_the_card_and_tells_the_coach_what_it_shows(db, turn):
    from agent_tools import dispatch_tool, peek_turn_state
    u = make_user(db, calorie_target=2400, protein_target=160)
    turn(u.id)
    out = dispatch_tool("send_stat_card", {"kind": "macros"}, u.id)
    assert out.startswith("ok: the today card goes out right after your reply") and "Don't repeat" in out
    assert peek_turn_state(u.id)["stat_cards"] == ["macros"]
    assert dispatch_tool("send_stat_card", {"kind": "macros"}, u.id).startswith("ok: the macros card is already going")
    assert peek_turn_state(u.id)["stat_cards"] == ["macros"]


def test_tool_caps_cards_per_turn_and_rejects_bad_kinds(db, turn):
    from agent_tools import dispatch_tool
    u = make_user(db)
    turn(u.id)
    assert dispatch_tool("send_stat_card", {"kind": "steps"}, u.id).startswith("error: kind must be one of")
    assert dispatch_tool("send_stat_card", {"kind": "macros"}, u.id).startswith("ok")
    assert dispatch_tool("send_stat_card", {"kind": "week"}, u.id).startswith("ok")
    assert dispatch_tool("send_stat_card", {"kind": "rsf"}, u.id).startswith("error: already sending 2 cards")


def test_a_card_the_coach_sends_by_itself_is_not_repeated_within_20_minutes(db, turn):
    from models import Message
    from agent_tools import dispatch_tool
    u = make_user(db)
    db.add(Message(user_id=u.id, direction="out", body="[today card]", message_type="stat_card_macros",
                   channel="imessage", created_at=_utcnow() - timedelta(minutes=5)))
    db.commit()
    turn(u.id)
    out = dispatch_tool("send_stat_card", {"kind": "macros"}, u.id)
    assert out.startswith("error: you sent the macros card 5 min ago")
    db.query(Message).filter(Message.user_id == u.id).update({"created_at": _utcnow() - timedelta(minutes=25)})
    db.commit()
    assert dispatch_tool("send_stat_card", {"kind": "macros"}, u.id).startswith("ok")


def test_a_reply_to_their_text_sends_the_card_again_however_recent(db, turn):
    """Founder 2026-12-29: three asks for a fresh week card after adding calendar events, each refused by the
    20-minute window ("send a fresh one wtf"). A turn with their text behind it is the coach's call."""
    from models import Message
    from agent_tools import dispatch_tool
    u = make_user(db)
    db.add(Message(user_id=u.id, direction="out", body="[week card]", message_type="stat_card_week",
                   channel="imessage", created_at=_utcnow() - timedelta(minutes=4)))
    m = Message(user_id=u.id, direction="in", body="send a fresh one", message_type="freeform", channel="imessage")
    db.add(m)
    db.commit()
    turn(u.id)
    assert dispatch_tool("send_stat_card", {"kind": "week"}, u.id, message_id=m.id).startswith("ok")


def test_tool_errors_when_the_meter_has_nothing_true(db, turn, monkeypatch):
    """No reading → error, nothing queued, so the coach can't promise a card."""
    import integrations.rsf
    from agent_tools import dispatch_tool, peek_turn_state
    monkeypatch.setattr(integrations.rsf, "is_open", lambda now=None: True)
    u = make_user(db)
    turn(u.id)
    out = dispatch_tool("send_stat_card", {"kind": "rsf"}, u.id)
    assert out.startswith("error: no rsf card right now") and "no numbers invented" in out
    assert not peek_turn_state(u.id).get("stat_cards")


def test_the_card_goes_out_after_the_reply_text(driver, db, anthropic_stub, monkeypatch):
    """Full inbound turn: the model calls the tool, then replies; the reply lands first,
    the card second (an SMS user here, so the card is the link text)."""
    import config
    monkeypatch.setattr(config, "STAT_CARD_BASE_URL", "https://web.test")
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    u = make_user(db, calorie_target=2400, protein_target=160)
    loop_calls = []

    def handler(kw):
        if not kw.get("tools"):
            return "freeform"
        assert any(t.get("name") == "send_stat_card" for t in kw["tools"])
        loop_calls.append(1)
        return ToolUse("send_stat_card", {"kind": "macros"}) if len(loop_calls) == 1 else "logged it."
    anthropic_stub.reply_with(handler)
    out = driver.send(u, "how am i doing today")
    assert out[0] == "logged it."
    assert out[1].startswith("Today: https://web.test/card/stat/macros?t=")
    from models import Message
    db.expire_all()
    assert db.query(Message).filter(Message.user_id == u.id, Message.message_type == "stat_card_macros").count() == 1


def test_tool_is_offered_only_behind_its_flag(monkeypatch):
    import config
    import agent_loop
    src = open(agent_loop.__file__).read()
    assert "if config.STAT_CARD_TOOL_ENABLED:" in src and "SEND_STAT_CARD_TOOL" in src
    assert config.STAT_CARD_TOOL_ENABLED is True


# ── the card before the text (2026-12-12) ─────────────────────────────────────
# Live 2026-12-12 (user 132): "What did I eat today" was answered with three text sections and no card. The layout
# rule, the last thing the coach reads, told it to write the day's totals as a `today` group; the tool told it to
# send the card instead. Founder: "a stat card followed by the text would have been great in this scenerio".

def test_first_puts_the_card_on_the_before_list_and_says_so(db, turn):
    from agent_tools import dispatch_tool, peek_turn_state
    u = make_user(db, calorie_target=2300, protein_target=164)
    turn(u.id)
    out = dispatch_tool("send_stat_card", {"kind": "macros", "first": True}, u.id)
    assert out.startswith("ok: the today card goes out BEFORE your text") and "does not show" in out
    st = peek_turn_state(u.id)
    assert st["stat_cards"] == ["macros"] and st["stat_cards_first"] == ["macros"]
    assert dispatch_tool("send_stat_card", {"kind": "week"}, u.id).startswith("ok: the")
    assert peek_turn_state(u.id)["stat_cards_first"] == ["macros"]          # the second one follows the text


def test_a_card_asked_for_first_lands_before_the_reply_and_only_once(driver, db, anthropic_stub, monkeypatch):
    import config
    monkeypatch.setattr(config, "STAT_CARD_BASE_URL", "https://web.test")
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    monkeypatch.setattr(config, "STAT_CARD_ASK_IN_CODE_ENABLED", False)
    u = make_user(db, calorie_target=2300, protein_target=164)
    loop_calls = []

    def handler(kw):
        if not kw.get("tools"):
            return "freeform"
        loop_calls.append(1)
        return (ToolUse("send_stat_card", {"kind": "macros", "first": True}) if len(loop_calls) == 1
                else "lunch: 2 chicken thighs · potatoes\ndinner: 2 chicken thighs · potatoes")
    anthropic_stub.reply_with(handler)
    out = driver.send(u, "What did I eat today")
    assert out[0].startswith("Today: https://web.test/card/stat/macros?t=")
    assert "chicken thighs" in out[1] and len(out) == 2
    from models import Message
    db.expire_all()
    rows = [m.message_type for m in db.query(Message).filter(Message.user_id == u.id, Message.direction == "out").order_by(Message.id)]
    assert rows[0] == "stat_card_macros" and rows.count("stat_card_macros") == 1


def test_the_coach_is_told_only_on_a_reply_turn_and_only_when_switched_on(db, monkeypatch):
    import config
    import data_layout
    from agent_loop import build_loop_context
    from models import get_session, User
    u = make_user(db, onboarding_step=3, calorie_target=2300, protein_target=164)
    monkeypatch.setattr(config, "DATA_TEXT_LAYOUT_ENABLED", True)
    monkeypatch.setattr(config, "STAT_CARD_TOOL_ENABLED", True)
    monkeypatch.setattr(config, "DAY_CARD_FIRST_ENABLED", False)
    assert data_layout.day_card_line() is None
    monkeypatch.setattr(config, "DAY_CARD_FIRST_ENABLED", True)
    assert "first=true" in data_layout.day_card_line()
    s = get_session()
    try:
        shared = build_loop_context(s.get(User, u.id), s)      # what check-ins, follow-ups and tasks are built on
    finally:
        s.close()
    assert "first=true" not in shared and "THE SHAPE OF WHAT YOU SEND" in shared
    monkeypatch.setattr(config, "STAT_CARD_TOOL_ENABLED", False)
    assert data_layout.day_card_line() is None
