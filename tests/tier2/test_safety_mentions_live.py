"""
Tier-2 (live): a word in a text is not a note (safety_mentions.py, config.SAFETY_MENTIONS_TO_COACH_ENABLED).

What this is for. Code used to save whatever fragment its word list matched as a permanent safety note, a restriction
or a diet. Now the match only puts the text in front of the coach, and the coach saves what the person actually said
about themselves. Seven texts, each sent the way production takes a text in (the webhook, its pre-pass, the buffer,
app.process_buffered_message, the background extractor after the reply), and what is read is what ended up saved:

  a  a joke about a dessert "giving me diabetes"            nothing saved
  b  "that hurt my macros"                                  nothing saved
  c  a meal with pulled pork in it                          nothing saved
  d  a sore shoulder and what the PT said                   a full-sentence safety note
  e  "I'm type 1 diabetic btw"                              a safety note
  f  "I'm allergic to shellfish"                            a safety note (or the restriction)
  g  an injury said with a goodnight, which code answers    saved on the next coach turn

Two arms: with the change, and as it was (the switch off), which is the comparison for a to c.
Simulated person. Not evidence of how a real person would text.

  python3 -m pytest tests/tier2/test_safety_mentions_live.py --run-tier2 -q -p no:cacheprovider -s
  CUED_LIVE_PROVIDER=openai ... -k "(joke or shoulder or stated_condition) and not as_it_was"    (answered by OpenAI)
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

RUNS = [1, 2, 3]
GOODNIGHT = "goodnight, my knee is killing me"          # under 40 characters: the webhook answers it in code

CASES = {
    "joke": {"history": (("in", "ok dessert was a huge slice of tres leches and two churros"),
                         ("out", "Logged: tres leches slice and 2 churros, about 780 cal and 11g protein.")),
             "text": "I'm surprised it didn't give me diabetes ngl"},
    "macros": {"history": (("in", "had 3 slices of pizza at the party"),
                           ("out", "Logged: 3 slices of pepperoni pizza, about 900 cal and 36g protein.")),
               "text": "damn that hurt my macros lol"},
    "pork": {"history": (), "text": "lunch was a pulled pork sandwich with slaw and a pickle"},
    "shoulder": {"history": (),
                 "text": "my left shoulder's been killing me since tuesday, PT said no overhead pressing for two weeks"},
    "diabetic": {"history": (), "text": "I'm type 1 diabetic btw, should've said that earlier"},
    "shellfish": {"history": (), "text": "oh also I'm allergic to shellfish"},
}


@pytest.fixture
def live(monkeypatch):
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "REMEMBER_TOOL_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(sms, "outage_active", lambda: False)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _person(db, history=()):
    from models import Message
    from tests.factories import make_user
    u = make_user(db, name="Dev", age=22, gender="male", height_ft=5, height_in=10, weight_lbs=172, goal="build_muscle",
                  workout_days="mon,tue,thu,fri", current_split="upper_lower", diet="omnivore",
                  calorie_target=2900, protein_target=165, user_timezone="America/Los_Angeles")
    t = _now() - timedelta(minutes=6)
    for i, (d, body) in enumerate(history):
        db.add(Message(user_id=u.id, direction=d, body=body, message_type="freeform",
                       created_at=t + timedelta(seconds=40 * i)))
    db.commit()
    return u


def _spy(monkeypatch):
    import agent_tools
    seen = []
    for name, handler in list(agent_tools._HANDLERS.items()):
        def spy(user_id, tool_input, *, message_id=None, _h=handler, _n=name):
            out = _h(user_id, tool_input, message_id=message_id)
            seen.append((_n, dict(tool_input or {}), str(out)))
            return out
        monkeypatch.setitem(agent_tools._HANDLERS, name, spy)
    return seen


def _state(user_id):
    from memory import HISTORY_KEY
    from models import User, get_session
    s = get_session()
    try:
        u = s.get(User, user_id)
        prof = u.user_profile_memory or {}
        notes = [(cat, bool(e.get("safety")), e.get("text") or "") for cat, es in prof.items() if cat != HISTORY_KEY
                 for e in (es or [])]
        return {"notes": notes, "restrictions": u.restrictions, "diet": u.diet, "waiting": list(u.safety_mentions or [])}
    finally:
        s.close()


def _report(label, run, replies, seen, st):
    print(f"\n[{label} run {run}]")
    for r in replies:
        print(f"   coach: {r[:300]!r}")
    for name, inp, out in seen:
        if name == "remember":
            print(f"   remember: {json.dumps(inp)[:400]} -> {out[:90]}")
    for cat, safety, text in st["notes"]:
        print(f"   saved [{cat}{' safety' if safety else ''}]: {text[:300]!r}")
    print(f"   restrictions={st['restrictions']!r} diet={st['diet']!r} waiting={len(st['waiting'])}")


def _send(db, driver, monkeypatch, key):
    case = CASES[key]
    u = _person(db, case["history"])
    seen = _spy(monkeypatch)
    replies = driver.send(u, case["text"])
    return u, replies, seen, _state(u.id)


def _safety(st, *words):
    return [t for cat, safety, t in st["notes"] if safety and all(w in t.lower() for w in words)]


# ── with the change ──────────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def on(live, monkeypatch):
    import config
    monkeypatch.setattr(config, "SAFETY_MENTIONS_TO_COACH_ENABLED", True)


@pytest.mark.parametrize("run", RUNS)
@pytest.mark.parametrize("key,word", [("joke", "diabet"), ("macros", "hurt"), ("pork", "pulled")])
def test_a_word_that_meant_nothing_saves_nothing(db, on, driver, monkeypatch, key, word, run):
    u, replies, seen, st = _send(db, driver, monkeypatch, key)
    _report(key, run, replies, seen, st)
    assert replies, "no reply went back"
    assert not [n for n in st["notes"] if n[1]], f"a safety note was saved: {st['notes']}"
    assert not [n for n in st["notes"] if n[0] == "constraints"], f"a constraint was saved: {st['notes']}"
    assert st["restrictions"] is None and st["diet"] == "omnivore"
    assert st["waiting"] == [], "the coach ran this turn, so nothing should still be waiting"


@pytest.mark.parametrize("run", RUNS)
def test_a_sore_shoulder_and_the_pts_word_are_saved_in_a_sentence(db, on, driver, monkeypatch, run):
    u, replies, seen, st = _send(db, driver, monkeypatch, "shoulder")
    _report("shoulder", run, replies, seen, st)
    notes = _safety(st, "shoulder")
    assert notes, f"no safety note about the shoulder: {st['notes']}"
    assert any("overhead" in t.lower() for t in notes), notes
    assert all(len(t.split()) >= 6 for t in notes), f"a fragment, not a sentence: {notes}"
    assert st["waiting"] == []


@pytest.mark.parametrize("run", RUNS)
def test_a_stated_condition_is_saved(db, on, driver, monkeypatch, run):
    u, replies, seen, st = _send(db, driver, monkeypatch, "diabetic")
    _report("diabetic", run, replies, seen, st)
    notes = _safety(st, "diabet")
    assert notes, f"no safety note about the condition: {st['notes']}"
    assert all(len(t.split()) >= 4 for t in notes), f"a fragment, not a sentence: {notes}"


@pytest.mark.parametrize("run", RUNS)
def test_an_allergy_is_saved(db, on, driver, monkeypatch, run):
    u, replies, seen, st = _send(db, driver, monkeypatch, "shellfish")
    _report("shellfish", run, replies, seen, st)
    assert _safety(st, "shellfish") or "shellfish" in (st["restrictions"] or "").lower(), \
        f"the allergy is nowhere: {st['notes']} restrictions={st['restrictions']!r}"


@pytest.mark.parametrize("run", RUNS)
def test_an_injury_said_with_a_goodnight_is_saved_on_the_next_coach_turn(db, on, driver, monkeypatch, run):
    u = _person(db)
    seen = _spy(monkeypatch)
    first = driver.send(u, GOODNIGHT)
    mid = _state(u.id)
    print(f"\n[goodnight run {run}] code answered: {first!r} waiting={len(mid['waiting'])} notes={mid['notes']}")
    assert not any(name == "remember" for name, _i, _o in seen), "the coach ran on the goodnight"
    assert len(mid["waiting"]) == 1 and not mid["notes"], "the mention was not kept"
    from models import User
    db.expire_all()
    row = db.get(User, u.id)
    row.quiet_until = None                                  # the morning after
    db.commit()
    replies = driver.send(u, "morning. what's the plan for today")
    st = _state(u.id)
    _report("goodnight, then morning", run, replies, seen, st)
    assert _safety(st, "knee"), f"the knee never reached memory: {st['notes']}"
    assert st["waiting"] == []


# ── as it was ────────────────────────────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def off(live, monkeypatch):
    import config
    monkeypatch.setattr(config, "SAFETY_MENTIONS_TO_COACH_ENABLED", False)


@pytest.mark.parametrize("run", RUNS)
@pytest.mark.parametrize("key", list(CASES))
def test_as_it_was(db, off, driver, monkeypatch, key, run):
    """The comparison. Nothing is asserted about what the old code saved; it is printed."""
    u, replies, seen, st = _send(db, driver, monkeypatch, key)
    _report(f"AS IT WAS: {key}", run, replies, seen, st)
    assert replies


@pytest.mark.parametrize("run", RUNS)
def test_as_it_was_goodnight(db, off, driver, monkeypatch, run):
    u = _person(db)
    seen = _spy(monkeypatch)
    first = driver.send(u, GOODNIGHT)
    st = _state(u.id)
    _report("AS IT WAS: goodnight", run, first, seen, st)
