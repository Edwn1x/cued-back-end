"""The trial list (config.PERSON_FIRST_TRIAL_USER_IDS): the three switches that change the coach for a person are on
for the people on it and off for everyone else. Founder, 2026-12-22: "only turn them on for me"."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def pair(db, monkeypatch):
    """(on the list, not on it), with every switch off."""
    import agent_loop
    for f in ("PERSON_PAGE_SHOWN_ENABLED", "CHECKIN_READS_PERSON_ENABLED", "TOOL_RULES_ON_TOOLS_ENABLED"):
        monkeypatch.setattr(config, f, False)
    monkeypatch.setattr(config, "PERSON_PAGE_ENABLED", True)
    monkeypatch.setattr(agent_loop, "_voice_cache", None)
    monkeypatch.setattr(agent_loop, "_voice_cache_cut", None)
    me, other = make_user(db, name="ed"), make_user(db, name="sam")
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({me.id}))
    yield me, other
    agent_loop._voice_cache = None
    agent_loop._voice_cache_cut = None


def _config_in_a_fresh_process(env_value):
    """config.py read by a new interpreter, so this test never reloads the module the rest of the suite shares."""
    import json
    import os
    import subprocess
    import sys
    env = {k: v for k, v in os.environ.items() if k not in (
        "PERSON_FIRST_TRIAL_USER_IDS", "PERSON_PAGE_SHOWN_ENABLED", "CHECKIN_READS_PERSON_ENABLED", "TOOL_RULES_ON_TOOLS_ENABLED")}
    if env_value is not None:
        env["PERSON_FIRST_TRIAL_USER_IDS"] = env_value
    code = ("import json, config; print(json.dumps([sorted(config.PERSON_FIRST_TRIAL_USER_IDS), config.PERSON_PAGE_SHOWN_ENABLED, "
            "config.CHECKIN_READS_PERSON_ENABLED, config.TOOL_RULES_ON_TOOLS_ENABLED]))")
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60,
                         cwd=os.path.dirname(os.path.abspath(config.__file__)))
    assert out.returncode == 0, out.stderr[-400:]
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_the_default_list_is_the_founders_account_and_can_be_emptied():
    ids, shown, checkin, rules = _config_in_a_fresh_process(None)
    assert ids == [51]
    assert (shown, checkin, rules) == (False, True, True), "the page on replies is the one still with the list only (2026-12-24)"
    assert _config_in_a_fresh_process("")[0] == []
    assert _config_in_a_fresh_process("51, 108,x")[0] == [51, 108]


def test_each_switch_answers_yes_for_the_list_and_no_for_everyone_else(pair):
    import checkin_person
    import person_page
    import prompt_tool_rules
    me, other = pair
    assert checkin_person.enabled(me) and not checkin_person.enabled(other) and not checkin_person.enabled()
    assert person_page.shown(me) and not person_page.shown(other) and not person_page.shown()
    assert prompt_tool_rules.enabled(me.id) and not prompt_tool_rules.enabled(other.id) and not prompt_tool_rules.enabled()


def test_only_the_list_reads_the_voice_without_the_retired_bullets(pair):
    from agent_loop import _voice_prompt
    me, other = pair
    mine, theirs, shared = _voice_prompt(me.id), _voice_prompt(other.id), _voice_prompt()
    assert "A working weight they state" not in mine and "Food NOT eaten yet" not in mine
    assert theirs == shared and "A working weight they state" in shared, "everyone else keeps the one shared prefix"
    assert _voice_prompt(me.id) is not None and _voice_prompt() == shared, "reading the trial copy does not disturb the shared one"


def test_only_the_list_gets_the_page_in_the_reply_context(db, pair):
    from agent_loop import build_loop_context
    from models import PersonPage, User
    me, other = pair
    for u in (me, other):
        db.add(PersonPage(user_id=u.id, body="HOW TO COACH THEM\nShort texts.", words=5, last_message_id=1))
    db.commit()
    assert "## YOUR PAGE ON THEM" in build_loop_context(db.get(User, me.id), db)
    assert "## YOUR PAGE ON THEM" not in build_loop_context(db.get(User, other.id), db)


def test_only_the_list_gets_the_silence_ceiling_and_the_sooner_last_message(db, pair, monkeypatch):
    import checkin_person
    import gone_quiet
    from models import Message
    monkeypatch.setattr(config, "LAST_MESSAGE_THEN_SILENCE_ENABLED", True)
    me, other = pair
    for u in (me, other):
        db.add(Message(user_id=u.id, direction="in", body="ok", message_type="freeform", created_at=_now() - timedelta(days=5)))
        db.add(Message(user_id=u.id, direction="out", body="checking in", message_type="heartbeat", created_at=_now() - timedelta(days=1)))
    db.commit()
    assert checkin_person.held(db, me) == checkin_person.HELD_REASON and checkin_person.held(db, other) is None
    for u in (me, other):
        db.query(Message).filter(Message.user_id == u.id).update({Message.created_at: Message.created_at - timedelta(days=20)})
    db.commit()
    db.expire_all()
    assert gone_quiet.due(db, me) is not None, "one unanswered text is enough for someone on the list"
    assert gone_quiet.due(db, other) is None, "everyone else still waits for six"


def test_the_check_in_decision_is_person_first_only_for_the_list(db, pair, monkeypatch, anthropic_stub):
    import heartbeat
    from tests._fake_anthropic import ToolUse
    me, other = pair
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    seen = {}
    anthropic_stub.reply_with(lambda kw: None if kw.get("max_tokens") == 0
                              else (seen.update(system=kw["system"]) or ToolUse("stay_silent", {"reason": "x"})))
    texts = {}
    for u in (me, other):
        heartbeat.decide(u.id, allow_skip=False)
        texts[u.id] = "\n".join(b["text"] for b in seen["system"])
    assert "WHO YOU ARE TEXTING COMES FIRST" in texts[me.id] and "DON'T RATION YOURSELF" not in texts[me.id]
    assert "DON'T RATION YOURSELF" in texts[other.id] and "WHO YOU ARE TEXTING COMES FIRST" not in texts[other.id]
    assert "A working weight they state" not in texts[me.id] and "A working weight they state" in texts[other.id]
