"""A reply restarted by a second text reuses the cached context (config.RESTART_REUSES_CONTEXT_ENABLED).

When a text lands before the first model call of a reply is back, the reply is thrown away and run again with both
texts (message_buffer.py, turn_gate.py). Measured on production: about three quarters of each throwaway's cost was
storing the ~17k-token per-person context block again, because that block already held the new text, so its bytes
differed from the throwaway's and nothing could be read back. In about a quarter of restarts a "(4m ago)", "up 36
min" or "Right now: 8:49 PM" line had also moved a minute between the two builds.

  - the texts the reply answers are left out of RECENT CONVERSATION (they are in the message it answers, once,
    with their photos); their [m…] refs are said in an uncached block after the context
  - a reply that can be thrown away builds its context against the arrival of its first text
  - the context block ends on a breakpoint; a request never carries more than four
  - so the block's bytes are the same before and after a second text joins the turn
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

T0 = datetime(2026, 12, 29, 20, 0, tzinfo=timezone.utc)
IMG = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "QQ=="}}


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    import agent_loop
    monkeypatch.setattr(config, "RESTART_REUSES_CONTEXT_ENABLED", True)
    monkeypatch.setattr(config, "PROMPT_CACHING_ENABLED", True)
    monkeypatch.setattr(config, "TURN_TAIL_CACHE_ENABLED", True)
    monkeypatch.setattr(config, "PROMPT_CACHE_TTL", "1h")
    monkeypatch.setattr(agent_loop, "_tail_cache_refused", False)


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _msg(db, user, body, *, direction="in", ago=timedelta(0), sid=None):
    from models import Message
    m = Message(user_id=user.id, direction=direction, body=body, message_type="freeform", channel="imessage",
                provider_sid=sid, created_at=_utcnow() - ago)
    db.add(m)
    db.commit()
    return m.id


def _history(db, user):
    _msg(db, user, "morning, legs today?", ago=timedelta(minutes=30), sid="in-a")
    _msg(db, user, "yes, squats first", direction="out", ago=timedelta(minutes=29))
    from models import Meal
    db.add(Meal(user_id=user.id, description="oatmeal with whey", calories=420, protein_g=32,
                eaten_at=_utcnow() - timedelta(minutes=12)))
    db.commit()


def _build(user_id, answering, at):
    import timefmt
    from agent_loop import build_loop_context
    from models import User, get_session
    s = get_session()
    try:
        with timefmt.pinned_clock(at):
            return build_loop_context(s.get(User, user_id), s, answering=answering)
    finally:
        s.close()


def test_the_context_block_is_the_same_before_and_after_a_second_text_joins(db):
    user = make_user(db, onboarding_step=3)
    _history(db, user)
    at = datetime.now(timezone.utc)
    first = _msg(db, user, "just hit 225 on bench", sid="in-1")
    before = _build(user.id, [first], at)
    second = _msg(db, user, "!!", sid="in-2")
    after = _build(user.id, [first, second], at)
    assert before == after, "the throwaway and the restart cache the same bytes"
    assert "just hit 225 on bench" not in after and "\n!!" not in after.split("## RECENT CONVERSATION", 1)[1]
    assert "morning, legs today?" in after and "squats first" in after, "the rest of the thread is all there"
    # As it was before: with every text in the window, the second text changes the block.
    assert _build(user.id, None, at) != _build(user.id, [first, second], at)


def test_the_window_starts_at_the_same_message_however_many_texts_the_turn_has(db, monkeypatch):
    monkeypatch.setattr(config, "CONVERSATION_HISTORY_LIMIT", 3)
    user = make_user(db, onboarding_step=3)
    for i in range(5):
        _msg(db, user, f"older text {i}", ago=timedelta(minutes=40 - i))
    at = datetime.now(timezone.utc)
    a = _msg(db, user, "one", sid="in-1")
    one = _build(user.id, [a], at)
    b = _msg(db, user, "two", sid="in-2")
    two = _build(user.id, [a, b], at)
    assert one == two, "left out before the limit: the second text does not push an older one out"
    assert "older text 2" in two and "older text 1" not in two


def test_a_pinned_clock_holds_every_minute_line(db):
    user = make_user(db, onboarding_step=3)
    _history(db, user)
    now = datetime.now(timezone.utc)
    early, late = _build(user.id, None, now), _build(user.id, None, now + timedelta(minutes=7))
    assert "(12m ago)" in early and "(19m ago)" in late, "the meal's age is read against the pinned moment"
    from timefmt import now_anchor
    assert now_anchor(user, now=now + timedelta(minutes=7)) in late
    assert _build(user.id, None, now) == early


def test_the_turn_block_carries_the_refs_and_not_the_words(db):
    import agent_loop
    from models import User, get_session
    user = make_user(db, onboarding_step=3)
    _history(db, user)
    a = _msg(db, user, "just hit 225 on bench", sid="in-1")
    b = _msg(db, user, "[image attached]", sid="in-2")
    s = get_session()
    try:
        block = agent_loop.turn_texts_block(s, s.get(User, user.id), [a, b])
        assert block.startswith("## THEIR TEXTS ON THIS TURN")
        assert f"[m{a}]" in block and f"[m{b}] (a photo)" in block
        assert block.index(f"[m{a}]") < block.index(f"[m{b}]")
        assert "225" not in block
        assert agent_loop.turn_texts_block(s, s.get(User, user.id), []) is None
    finally:
        s.close()


def _turn(db, anthropic_stub, monkeypatch, *, texts, images=None, gated_at=None):
    import agent_loop
    user = make_user(db, onboarding_step=3)
    _history(db, user)
    ids = [_msg(db, user, t, sid=f"in-{i}") for i, t in enumerate(texts)]
    seen = []
    anthropic_stub.reply_with(lambda kw: None if kw.get("max_tokens") == 0 else (seen.append(kw) or "nice"))
    agent_loop.run_agent_loop(user, "\n".join(t for t in texts if t != "[image attached]"), "freeform",
                              image_data_list=images, answering=ids, clock_at=gated_at)
    return seen[0], ids


def _all_text(kw):
    out = [b["text"] for b in kw["system"]] if isinstance(kw["system"], list) else [kw["system"]]
    for m in kw["messages"]:
        c = m["content"]
        out += [c] if isinstance(c, str) else [b.get("text", "") for b in c if isinstance(b, dict)]
    return "\n".join(out)


def test_the_turns_texts_reach_the_model_once_in_order(db, anthropic_stub, monkeypatch):
    kw, ids = _turn(db, anthropic_stub, monkeypatch, texts=["just hit 225 on bench", "first time ever"])
    text = _all_text(kw)
    assert text.count("just hit 225 on bench") == 1 and text.count("first time ever") == 1
    assert text.index("just hit 225 on bench") < text.index("first time ever")
    assert kw["messages"][0]["content"] == "just hit 225 on bench\nfirst time ever"
    assert f"[m{ids[0]}]" in text and f"[m{ids[1]}]" in text, "the refs still reach the react / reply tools"


def test_a_photo_still_rides_in_their_message(db, anthropic_stub, monkeypatch):
    monkeypatch.setattr(config, "READ_IMAGE_ENABLED", True)
    monkeypatch.setattr(config, "RECEIPTS_ENABLED", False)
    kw, _ = _turn(db, anthropic_stub, monkeypatch, texts=["[image attached]", "lunch"], images=[IMG])
    first = kw["messages"][0]["content"]
    assert first[0] == IMG and first[-1]["text"].startswith("lunch")
    assert _all_text(kw).count("lunch") == 1


def test_the_context_block_ends_on_a_breakpoint_and_the_turn_part_after_it_is_not_cached(db, anthropic_stub, monkeypatch):
    kw, ids = _turn(db, anthropic_stub, monkeypatch, texts=["hey"])
    system = kw["system"]
    ctx = next(i for i, b in enumerate(system) if "## RECENT CONVERSATION" in b["text"])
    assert system[ctx]["cache_control"] == {"type": "ephemeral"}, "5 minutes, after the 1-hour blocks"
    assert all(b.get("cache_control", {}).get("ttl") == "1h" for b in system[:ctx])
    assert not any(b.get("cache_control") for b in system[ctx + 1:])
    assert any("## THEIR TEXTS ON THIS TURN" in b["text"] for b in system[ctx + 1:])
    assert kw.get("cache_control") == {"type": "ephemeral"}, "the turn's own moving breakpoint stays"


def test_never_more_than_four_breakpoints(db, anthropic_stub, monkeypatch):
    """A student at a campus with its own rules: voice, routing and campus blocks plus the turn's tail were four."""
    import agent_loop
    monkeypatch.setattr(config, "MEAL_ROUTING_PROMPT_ENABLED", True)
    monkeypatch.setattr(agent_loop, "place_blocks", lambda user: [
        {"type": "text", "text": "campus rules", "cache_control": agent_loop.stable_cache_control()}])
    kw, _ = _turn(db, anthropic_stub, monkeypatch, texts=["hey"])
    marked = [b for b in kw["system"] if b.get("cache_control")]
    assert len(marked) + (1 if kw.get("cache_control") else 0) <= 4
    assert kw["system"][0].get("cache_control"), "the voice keeps its own (the heartbeat shares it)"
    assert next(b for b in kw["system"] if b["text"] == "campus rules").get("cache_control")
    assert any("## RECENT CONVERSATION" in b["text"] for b in marked), "the context block is the one added"
    assert kw.get("cache_control"), "and the turn's tail is not given up for it"


def test_fit_breakpoints_takes_the_middle_ones_first():
    import agent_loop
    hour = {"type": "ephemeral", "ttl": "1h"}
    system = [{"type": "text", "text": n, "cache_control": hour} for n in ("voice", "routing", "place")]
    system += [{"type": "text", "text": "ctx", "cache_control": {"type": "ephemeral"}}, {"type": "text", "text": "turn"}]
    agent_loop.fit_breakpoints(system, reserve=1)
    assert [b["text"] for b in system if b.get("cache_control")] == ["voice", "place", "ctx"]
    agent_loop.fit_breakpoints(system, reserve=1)
    assert [b["text"] for b in system if b.get("cache_control")] == ["voice", "place", "ctx"], "already fits"
    agent_loop.fit_breakpoints("a string system", reserve=1)


def test_a_gated_turn_builds_against_its_first_texts_arrival(db, anthropic_stub, monkeypatch):
    at = datetime.now(timezone.utc) + timedelta(minutes=7)
    kw, _ = _turn(db, anthropic_stub, monkeypatch, texts=["hey"], gated_at=at)
    assert "(19m ago)" in _all_text(kw), "the meal 12 minutes ago, read 7 minutes on"


def test_switched_off_the_request_is_as_before(db, anthropic_stub, monkeypatch):
    monkeypatch.setattr(config, "RESTART_REUSES_CONTEXT_ENABLED", False)
    kw, ids = _turn(db, anthropic_stub, monkeypatch, texts=["just hit 225 on bench"])
    ctx = next(b for b in kw["system"] if "## RECENT CONVERSATION" in b["text"])
    assert "cache_control" not in ctx
    assert "just hit 225 on bench" in ctx["text"], "the window shows every text, as before"
    assert "## THEIR TEXTS ON THIS TURN" not in _all_text(kw)


def test_the_keepalive_holds_only_the_one_hour_prefix():
    import cache_keepalive
    hour = {"type": "ephemeral", "ttl": "1h"}
    system = [{"type": "text", "text": "voice", "cache_control": hour},
              {"type": "text", "text": "ctx", "cache_control": {"type": "ephemeral"}}, {"type": "text", "text": "turn"}]
    assert cache_keepalive._cached_prefix(system) == system[:1]
    assert cache_keepalive._cached_prefix([{"type": "text", "text": "x", "cache_control": {"type": "ephemeral"}}]) is None


def test_the_texts_stored_ids_reach_the_loop(db, driver, monkeypatch):
    """sms.log_incoming returns the row id; the buffer keeps it on each text and the turn hands its ids to the loop."""
    import app
    from models import Message
    user = make_user(db, onboarding_step=3)
    seen = {}

    def loop(user_, combined_body, message_type, **kw):
        seen.update(kw, body=combined_body)
        return "nice"
    monkeypatch.setattr(app, "run_agent_loop", loop)
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    driver.send(user, "just hit 225 on bench")
    row = db.query(Message).filter(Message.user_id == user.id, Message.direction == "in").order_by(Message.id.desc()).first()
    assert seen.get("body") == "just hit 225 on bench"
    assert seen.get("answering") == [row.id]


def test_the_buffer_hands_on_each_texts_id_in_order():
    import message_buffer
    from tests._sync import PENDING_TIMERS
    got = {}

    def cb(user_id, combined_body, message_type, image_url=None, images=None, row_ids=None):
        got["ids"], got["body"] = row_ids, combined_body
    phone = "+15550001234"
    message_buffer.buffer_message(phone, "one", 1, "freeform", process_callback=cb, delay_override=(30, 30), row_id=11)
    message_buffer.buffer_message(phone, "two", 1, "freeform", process_callback=cb, delay_override=(30, 30), row_id=12)
    PENDING_TIMERS.pop(phone).fire()
    assert got == {"ids": [11, 12], "body": "one\ntwo"}


def test_a_continuation_still_sees_the_reply_that_went_out_after_its_text(db):
    """A text that landed while the last reply was being written: the reply that went out after it stays in the
    window, and the text itself is in the message being answered."""
    user = make_user(db, onboarding_step=3)
    _msg(db, user, "what should i eat before legs", ago=timedelta(minutes=2), sid="in-a")
    late = _msg(db, user, "its 9pm btw", ago=timedelta(minutes=1), sid="in-b")
    _msg(db, user, "a banana and some yogurt", direction="out", ago=timedelta(seconds=30))
    ctx = _build(user.id, [late], datetime.now(timezone.utc))
    window = ctx.split("## RECENT CONVERSATION", 1)[1]
    assert "what should i eat before legs" in window and "a banana and some yogurt" in window
    assert "its 9pm btw" not in window


def test_a_late_text_folded_into_the_turn_reaches_the_model_once(db, anthropic_stub, monkeypatch):
    import agent_loop
    monkeypatch.setattr(config, "LATE_TEXT_FOLD_ENABLED", True)
    user = make_user(db, onboarding_step=3)
    first = _msg(db, user, "did legs", sid="in-1")
    calls = []
    anthropic_stub.reply_with(lambda kw: None if kw.get("max_tokens") == 0 else (calls.append(kw) or "nice work"))
    queue = [[{"body": "also did curls", "message_type": "freeform"}]]

    def late():
        if queue:
            _msg(db, user, "also did curls", sid="in-2")      # stored when it arrives, after the context was built
            return queue.pop()
        return []
    agent_loop.run_agent_loop(user, "did legs", "freeform", answering=[first], late_texts=late)
    assert len(calls) == 2
    text = _all_text(calls[1])
    assert text.count("did legs") == 1 and text.count("also did curls") == 1
    assert text.index("did legs") < text.index("also did curls")
