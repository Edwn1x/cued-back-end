"""
A word in a text is not a note (safety_mentions.py, config.SAFETY_MENTIONS_TO_COACH_ENABLED).

What this is for. Code scanned every inbound text for a word list and saved whatever matched as a permanent safety
note, a restriction or a diet. A joke about a dessert "giving me diabetes" became a medical note; "that hurt my
macros" an injury; a meal with pulled pork in it another one. Here: a match saves nothing, the coach is shown the text
on its next reply turn (also when code answered the text itself), the coach's own save is the note, and with the
switch off the old writes are exactly as they were.
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

import config
import safety_mentions
from tests._fake_anthropic import ToolUse
from tests.factories import make_user

HEAD = "## A TEXT OF THEIRS MAY HOLD SOMETHING TO KEEP FOR THEIR SAFETY"
JOKE = "I'm surprised it didn't give me diabetes ngl"


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(config, "SAFETY_MENTIONS_TO_COACH_ENABLED", True)
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)


def _row(uid):
    from models import User, get_session
    s = get_session()
    try:
        u = s.get(User, uid)
        return {"waiting": list(u.safety_mentions or []), "constraints": list((u.user_profile_memory or {}).get("constraints") or []),
                "restrictions": u.restrictions, "diet": u.diet}
    finally:
        s.close()


def _text(block) -> str:
    return block.get("text", "") if isinstance(block, dict) else str(block)


def _shown(stub) -> list:
    """The reply-loop calls whose system carried the block."""
    out = []
    for kw in stub.calls:
        system = kw.get("system")
        blocks = system if isinstance(system, list) else [system or ""]
        if any(HEAD in _text(b) for b in blocks):
            out.append(blocks)
    return out


def test_the_switch_is_on_by_default():
    assert config.SAFETY_MENTIONS_TO_COACH_ENABLED is True


@pytest.mark.parametrize("body", [
    JOKE,
    "that hurt my macros lol",
    "lunch was a pulled pork sandwich and slaw",
    "my roommate is vegan so we had tofu",
    "i can't eat another bite",
])
def test_a_matched_word_saves_nothing(db, on, body):
    """The pre-pass alone: the text waits for the coach, and memory, restrictions and diet are untouched."""
    from memory import apply_safety_signals_task
    u = make_user(db)
    apply_safety_signals_task(u.id, body)
    row = _row(u.id)
    assert row["constraints"] == [] and row["restrictions"] is None and row["diet"] is None
    assert [w["text"] for w in row["waiting"]] == [body] and row["waiting"][0]["matched"]


def test_a_text_with_none_of_the_words_leaves_nothing_waiting(db, on):
    from memory import apply_safety_signals_task
    u = make_user(db)
    apply_safety_signals_task(u.id, "had oatmeal and a coffee")
    assert _row(u.id)["waiting"] == []


def test_the_coach_is_shown_the_text_on_its_turn_and_then_it_is_done(db, on, driver, anthropic_stub):
    u = make_user(db)
    anthropic_stub.reply_with(lambda kw: "lol fair")
    driver.send(u, JOKE)
    shown = _shown(anthropic_stub)
    assert shown, "the reply turn never saw the block"
    block = next(_text(b) for b in shown[0] if HEAD in _text(b))
    assert JOKE in block and '"diabetes"' in block and "nothing has been saved" in block
    assert "safety_critical true" in block and "save nothing" in block
    row = _row(u.id)
    assert row["waiting"] == [], "shown on a turn that ran, so it is done"
    assert row["constraints"] == [] and row["restrictions"] is None and row["diet"] is None


def test_the_block_is_not_in_the_stored_part_of_the_prompt(db, on, driver, anthropic_stub):
    u = make_user(db)
    anthropic_stub.reply_with(lambda kw: "ok")
    driver.send(u, "my shoulder's killing me today")
    for blocks in _shown(anthropic_stub):
        for b in blocks:
            if isinstance(b, dict) and b.get("cache_control"):
                assert HEAD not in b.get("text", "")


def test_the_coachs_own_save_is_the_note(db, on, driver, anthropic_stub):
    """What the person said about themselves is saved by the coach, in a sentence, as a safety note."""
    u = make_user(db)
    note = "Left shoulder has hurt since Tue Dec 22, 2026; PT said no overhead pressing for two weeks."
    script = [ToolUse("remember", {"action": "add", "category": "constraints", "text": note, "safety_critical": True}),
              "ok, nothing overhead for two weeks."]

    def reply(kw):
        system = kw.get("system")
        blocks = system if isinstance(system, list) else [system or ""]
        if any(HEAD in _text(b) for b in blocks) or (script and not isinstance(script[0], ToolUse)):
            return script.pop(0) if script else None
        return None
    anthropic_stub.reply_with(reply)
    driver.send(u, "my shoulder's been killing me since tuesday, PT said no overhead for two weeks")
    row = _row(u.id)
    saved = [e for e in row["constraints"] if e.get("safety")]
    assert [e["text"] for e in saved] == [note], row["constraints"]
    assert row["waiting"] == []


def test_a_text_code_answered_waits_for_the_next_coach_turn(db, on, driver, anthropic_stub):
    """A goodnight is answered by code and no coach turn runs: the mention is still there in the morning."""
    u = make_user(db)
    anthropic_stub.reply_with(lambda kw: "morning")
    driver.send(u, "goodnight, my knee is killing me")   # "goodnight" counts at any hour; a bare "night" only from 8pm to 5am
    assert not _shown(anthropic_stub), "the goodnight ran a coach turn"
    row = _row(u.id)
    assert len(row["waiting"]) == 1 and row["constraints"] == []
    driver.send(u, "morning")
    shown = _shown(anthropic_stub)
    assert shown and any("my knee is killing me" in _text(b) for b in shown[0])
    assert _row(u.id)["waiting"] == []


def test_a_held_thread_keeps_the_mention(db, on, client, monkeypatch):
    """The founder is answering by hand (REPLY_HOLD_USER_IDS): nothing answers, and the mention waits."""
    u = make_user(db)
    monkeypatch.setattr(config, "REPLY_HOLD_USER_IDS", frozenset({u.id}))
    resp = client.post("/webhook", data={"From": u.phone, "Body": "i'm allergic to shellfish btw", "NumMedia": "0",
                                         "MessageSid": "SMhold0001"})
    assert resp.status_code == 200
    row = _row(u.id)
    assert len(row["waiting"]) == 1 and row["restrictions"] is None


def test_shown_ones_leave_and_a_newer_one_stays(db, on):
    u = make_user(db)
    a = safety_mentions.note_inbound(u.id, "my back is sore")
    _block, ids = safety_mentions.for_reply_turn(u)
    assert ids == [a["id"]]
    b = safety_mentions.note_inbound(u.id, "also i'm lactose intolerant")       # lands while the turn is running
    safety_mentions.mark_shown(u.id, ids)
    assert [w["id"] for w in _row(u.id)["waiting"]] == [b["id"]]


def test_the_same_text_twice_waits_once_and_the_list_stays_short(db, on):
    u = make_user(db)
    assert safety_mentions.note_inbound(u.id, "my back is sore")
    assert safety_mentions.note_inbound(u.id, "my back is sore") is None         # a webhook retry
    for i in range(safety_mentions.MAX_KEPT + 3):
        safety_mentions.note_inbound(u.id, f"my knee is sore, day {i}")
    waiting = _row(u.id)["waiting"]
    assert len(waiting) == safety_mentions.MAX_KEPT and waiting[-1]["text"].endswith(f"day {safety_mentions.MAX_KEPT + 2}")


def test_a_mention_nobody_was_shown_in_a_week_is_dropped(db, on):
    u = make_user(db)
    then = datetime(2026, 12, 1, 18, 0)
    safety_mentions.note_inbound(u.id, "tweaked my wrist", now=then)
    block, ids = safety_mentions.for_reply_turn(u, now=then + timedelta(days=2))
    assert ids and "Tue Dec 1" in block
    assert safety_mentions.for_reply_turn(u, now=then + timedelta(days=safety_mentions.MAX_AGE_DAYS, hours=1)) == (None, [])


def test_the_block_says_when_each_text_came(db, on):
    u = make_user(db)                                                            # America/Los_Angeles
    now = datetime(2026, 12, 28, 7, 30)                                          # 11:30pm on the 27th there
    safety_mentions.note_inbound(u.id, "tweaked my wrist", now=now - timedelta(days=1))
    safety_mentions.note_inbound(u.id, "it still hurts", now=now - timedelta(minutes=3))
    block, _ids = safety_mentions.for_reply_turn(u, now=now)
    assert '- yesterday 11:30pm: "tweaked my wrist"' in block and '- today 11:27pm: "it still hurts"' in block


def test_nothing_is_shown_with_the_switch_off(db, monkeypatch):
    u = make_user(db)
    monkeypatch.setattr(config, "SAFETY_MENTIONS_TO_COACH_ENABLED", True)
    safety_mentions.note_inbound(u.id, "my back is sore")
    monkeypatch.setattr(config, "SAFETY_MENTIONS_TO_COACH_ENABLED", False)
    assert safety_mentions.for_reply_turn(u) == (None, [])


def test_switch_off_the_old_writes_are_as_they_were(db, monkeypatch):
    from memory import apply_safety_signals_task
    monkeypatch.setattr(config, "SAFETY_MENTIONS_TO_COACH_ENABLED", False)
    u = make_user(db)
    apply_safety_signals_task(u.id, "hey just fyi i'm allergic to peanuts")
    apply_safety_signals_task(u.id, "my shoulder's killing me today")
    apply_safety_signals_task(u.id, "i'm vegan")
    apply_safety_signals_task(u.id, JOKE)
    row = _row(u.id)
    assert "peanut" in (row["restrictions"] or "").lower() and row["diet"] == "vegan"
    texts = [e["text"] for e in row["constraints"] if e.get("safety")]
    assert any("shoulder" in t for t in texts) and "diabetes" in texts, texts
    assert row["waiting"] == []


# ── the cleanup of what the old code already saved (scripts/safety_fragments.py) ─────────────────────────────────

def _seed_old_notes(db, monkeypatch):
    """One account as the old code left it: two matcher fragments and one real note, all safety notes."""
    from memory import apply_facts, apply_safety_signals_task
    from models import User
    from sqlalchemy.orm.attributes import flag_modified
    monkeypatch.setattr(config, "SAFETY_MENTIONS_TO_COACH_ENABLED", False)
    u = make_user(db)
    apply_safety_signals_task(u.id, "that hurt my macros")
    apply_safety_signals_task(u.id, JOKE)
    db.expire_all()
    row = db.get(User, u.id)
    prof, _ = apply_facts(dict(row.user_profile_memory), [{
        "action": "add", "category": "constraints", "replaces_text": None, "safety_critical": True,
        "text": "Thumb x-ray on Mon Nov 9, 2026 showed no break, a confirmed sprain; wearing a splint."}], user_id=u.id)
    row.user_profile_memory = prof
    flag_modified(row, "user_profile_memory")   # apply_facts changed the list in place; say so
    db.commit()
    return u, {e["text"]: e["id"] for e in prof["constraints"]}


def test_the_cleanup_lists_fragments_apart_from_sentences_and_writes_nothing(db, monkeypatch, capsys):
    from scripts import safety_fragments
    u, ids = _seed_old_notes(db, monkeypatch)
    assert set(ids) >= {"hurt my macros", "diabetes"}
    counts = safety_fragments.listing(db)
    out = capsys.readouterr().out
    assert counts["matcher"] == 2 and counts["sentence"] == 1
    assert f"{u.id}:{ids['diabetes']}  matcher" in out and "Thumb x-ray" in out
    assert len(_row(u.id)["constraints"]) == 3


def test_the_cleanup_closes_only_what_is_named_and_only_with_apply(db, monkeypatch, capsys):
    from scripts import safety_fragments
    from models import User, get_session
    u, ids = _seed_old_notes(db, monkeypatch)
    named = [f"{u.id}:{ids['diabetes']}", f"{u.id}:{ids['hurt my macros']}"]
    s = get_session()
    try:
        safety_fragments.close(s, named, apply=False)
    finally:
        s.close()
    assert "UNDO " in capsys.readouterr().out and len(_row(u.id)["constraints"]) == 3, "a dry run wrote"
    s = get_session()
    try:
        with pytest.raises(SystemExit):
            safety_fragments.close(s, named + [f"{u.id}:nosuchid"], apply=True)
        s.rollback()
    finally:
        s.close()
    assert len(_row(u.id)["constraints"]) == 3, "a bad id must stop the run before anything is written"
    s = get_session()
    try:
        safety_fragments.close(s, named, apply=True)
        left = [e["text"] for e in _row(u.id)["constraints"]]
        assert len(left) == 1 and left[0].startswith("Thumb x-ray")
        hist = [e for e in (s.get(User, u.id).user_profile_memory or {}).get("__history__", [])
                if e.get("invalidated_by") == "admin"]
        assert {e["text"] for e in hist} == {"diabetes", "hurt my macros"}
        assert all("matcher fragment" in e["invalidated_trigger"] for e in hist)
    finally:
        s.close()
