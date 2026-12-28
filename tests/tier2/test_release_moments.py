"""Tier-2, live model: replay frozen real moments (scripts/freeze_moment.py) and check what the coach says now.

Each file in ~/.cache/cued/release_moments/ (or $CUED_RELEASE_MOMENTS) is one minute of a real thread: the person,
their thread, food, training, calendar, and the text that arrived. This seeds a test database with it, sets the clock
to that minute, runs the coach with production's switches, and checks the reply:
  - in code: tools that must / must not be called, patterns the reply must not match
  - by a grader model: each line of `must` and `must_not`, with the reason it gives on a failure

Each moment runs three times; scripts/release_check.py passes it on 2 of 3. With no moments on this machine (CI) the
file collects nothing.

Run: python3 -m pytest tests/tier2/test_release_moments.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
import time_machine

from tests.tier2.test_week_review_facts_live import live  # noqa: F401

pytestmark = pytest.mark.tier2

DIR = Path(os.getenv("CUED_RELEASE_MOMENTS", "~/.cache/cued/release_moments")).expanduser()
MOMENTS = sorted(DIR.glob("*.json")) if DIR.exists() else []


def _coerce(model, row: dict) -> dict:
    """A JSON row → constructor arguments for `model`: known columns only, ISO strings back to datetimes."""
    from sqlalchemy import DateTime
    out = {}
    for col in model.__table__.columns:
        if col.name not in row or col.name == "id":
            continue
        v = row[col.name]
        if v is not None and isinstance(col.type, DateTime) and isinstance(v, str):
            v = datetime.fromisoformat(v).replace(tzinfo=None)
        out[col.name] = v
    return out


def seed(db, m: dict):
    from models import (Commitment, Event, Integration, Meal, Message, Reminder, SetLog, User, WearableDay, WeightLog,
                        Workout, WorkoutSession)
    from tests.factories import make_user
    cols = _coerce(User, m["user"])
    cols.pop("phone", None)
    user = make_user(db, **cols)
    for model, key in ((Message, "messages"), (Meal, "meals"), (Workout, "workouts"), (WeightLog, "weight_logs"),
                       (Event, "events"), (Reminder, "reminders"), (Commitment, "commitments"), (WearableDay, "wearable_days"),
                       (Integration, "integrations")):
        for row in m.get(key) or []:
            db.add(model(user_id=user.id, **{k: v for k, v in _coerce(model, row).items() if k != "user_id"}))
    old_to_new = {}
    for row in m.get("workout_sessions") or []:
        ws = WorkoutSession(user_id=user.id, **{k: v for k, v in _coerce(WorkoutSession, row).items()
                                                if k not in ("user_id", "card_session")})
        db.add(ws)
        db.flush()
        old_to_new[row.get("id")] = ws.id
    for row in m.get("set_logs") or []:
        if row.get("session_id") in old_to_new:
            db.add(SetLog(**{**_coerce(SetLog, row), "session_id": old_to_new[row["session_id"]]}))
    db.commit()
    return user


MARK = "<<FROZEN CONTEXT>>"


def use_saved_context(monkeypatch, saved: str) -> None:
    """Hand the model the context production saved for that turn, word for word, in place of one rebuilt from the
    seeded rows. Tools still run against the seeded rows. The swap is made on the way to whoever answers: Claude's
    client, and openai_bridge for a run OpenAI answers (until 2026-12-28 only Claude's, so on OpenAI the model was
    handed the mark itself where the person's page belongs)."""
    import agent_loop
    import anthropic
    import openai_bridge
    monkeypatch.setattr(agent_loop, "build_loop_context", lambda user, session, *a, **k: MARK)
    orig, orig_openai = anthropic.resources.messages.Messages.create, openai_bridge.create

    def swapped(kw):
        system = kw.get("system")
        if isinstance(system, list):
            kw["system"] = [({**b, "text": saved} if isinstance(b, dict) and MARK in str(b.get("text", "")) else b)
                            for b in system]
        elif isinstance(system, str) and MARK in system:
            kw["system"] = system[:system.index(MARK)] + saved
        return kw

    def create(self, *a, **kw):
        return orig(self, *a, **swapped(kw))
    monkeypatch.setattr(anthropic.resources.messages.Messages, "create", create)
    monkeypatch.setattr(openai_bridge, "create", lambda **kw: orig_openai(**swapped(kw)))


def grade(reply: str, m: dict) -> list[str]:
    """What the reply got wrong against must / must_not, in the grader's words. [] when it is right."""
    must, must_not = m.get("must") or [], m.get("must_not") or []
    if not (must or must_not):
        return []
    import config
    from agent_loop import _join_text
    from llm_client import make_client
    prompt = (
        "You are checking one text-message reply from a fitness coach against a short list. Be literal and strict, "
        "and judge only what the reply says.\n\n"
        f"What the person had just texted:\n<<<\n{m['incoming']}\n>>>\n\nThe coach's reply (--- separates bubbles):\n<<<\n{reply}\n>>>\n\n"
        "MUST (each has to be true of the reply):\n" + ("\n".join(f"{i + 1}. {x}" for i, x in enumerate(must)) or "(none)")
        + "\n\nMUST NOT (none of these may be true of the reply):\n"
        + ("\n".join(f"{i + 1}. {x}" for i, x in enumerate(must_not)) or "(none)")
        + "\n\nReturn ONLY JSON: {\"must\": [{\"n\": 1, \"ok\": true|false, \"why\": \"...\"}], "
          "\"must_not\": [{\"n\": 1, \"ok\": true|false, \"why\": \"...\"}]} where ok=true means the reply is fine on that "
          "line (for MUST NOT: the reply does NOT do it). Quote the words that decide it in `why`.")
    resp = make_client().messages.create(model=config.AGENT_LOOP_MODEL, max_tokens=2000, thinking={"type": "adaptive"},
                                         output_config={"effort": "low"}, messages=[{"role": "user", "content": prompt}])
    raw = (_join_text(resp.content) or "").replace("```json", "").replace("```", "").strip()
    data = json.loads(raw[raw.index("{"):raw.rindex("}") + 1])
    wrong = []
    for key, items in (("must", must), ("must_not", must_not)):
        for v in data.get(key) or []:
            if not v.get("ok"):
                n = int(v.get("n") or 1) - 1
                wrong.append(f"{key.upper().replace('_', ' ')}: {items[n] if 0 <= n < len(items) else '?'} — {v.get('why')}")
    return wrong


@pytest.mark.parametrize("run", [1, 2, 3])
@pytest.mark.parametrize("path", MOMENTS, ids=[p.stem for p in MOMENTS])
def test_moment(db, live, monkeypatch, path, run):
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import Message, User, get_session
    m = json.loads(path.read_text())
    if m.get("skip"):
        pytest.skip(f"{path.stem}: {m['skip']}")
    at = datetime.fromisoformat(m["at"]).replace(tzinfo=timezone.utc)
    with time_machine.travel(at, tick=True):
        user = seed(db, m)
        if m.get("context"):
            use_saved_context(monkeypatch, m["context"])
        s = get_session()
        try:
            s.add(Message(user_id=user.id, direction="in", body=m["incoming"], message_type="freeform"))
            s.commit()
            reply = run_agent_loop(s.get(User, user.id), m["incoming"], "freeform") or ""
        finally:
            s.close()
        state = pop_turn_state(user.id) or {}
        # the web search runs on the model's side, so it is on the turn as a mark, not in the list of tools called
        called = sorted(set(state.get("called") or []) | ({"web_search"} if state.get("web_search_used") else set()))
        wrong = []
        checks = m.get("checks") or {}
        for tool in checks.get("called_any") or []:
            if tool not in called:
                wrong.append(f"did not call {tool} (called: {called})")
        for tool in checks.get("called_none") or []:
            if tool in called:
                wrong.append(f"called {tool}")
        for pat in checks.get("reply_none") or []:
            hit = re.search(pat, reply, re.I)
            if hit:
                wrong.append(f"reply matches /{pat}/: {hit.group(0)!r}")
        wrong += grade(reply, m)
    print(f"\n--- {path.stem} run {run} called={called}\n{reply}\n" + ("\n".join("  ✗ " + w for w in wrong) if wrong else "  ✓"))
    assert not wrong, f"{m.get('guards')}\n" + "\n".join(wrong)
