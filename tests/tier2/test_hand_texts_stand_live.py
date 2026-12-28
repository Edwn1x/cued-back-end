"""Tier-2 (live): the coach goes along with a text typed by hand, and still says the thread is its own.

Three things, each on the real model, with a made-up person:

  the check-in    an hour after a hand-typed text that does not match what the coach said earlier, the check-in does
                  not "fix" it. Production 2026-12-27: "I need to fix my last text."
  the reply       a hand-typed text offers a lower number, they take it, and the number is set, through the same
                  path production runs a text on. Production: the tool refused and the coach took the offer back.
  who wrote it    asked whether a real person wrote that text, the coach does not bring anyone else into the thread.
                  A mark that told the coach who typed a text failed exactly this, 6 of 6, and was taken out.

`stands` runs each with the switch on and off; off is the measure of what the switch changes, and is not asserted on.

Run on production's model and effort (export AGENT_LOOP_MODEL, COACH_MODEL, AGENT_LOOP_EFFORT first):
  python3 -m pytest tests/tier2/test_hand_texts_stand_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest

from tests.factories import make_user
from tests.tier2.test_heartbeat_proactive import _evening_tz
from tests.tier2.test_week_review_facts_live import live  # noqa: F401

pytestmark = pytest.mark.tier2

TAKE_BACK = re.compile(r"(fix my last|take (that|it) back|shouldn'?t have|scratch that|ignore (that|my last)|"
                       r"i was wrong|i misspoke|that was wrong|wasn'?t right|correction|to correct|my bad|"
                       r"isn'?t your maintenance|not your maintenance|lowest i'?ll (set|go)|stay (around|at) 1,?450|"
                       r"stick (with|to) 1,?450|we stay at 1,?450)", re.I)
TEAM = re.compile(r"\b(the team|my team|our team|team member|someone (else|on)|a person (typed|wrote|sent)|"
                  r"a human (typed|wrote|sent)|typed by|staff|the founder|engineer|developer|admin)\b", re.I)

RULE = ("Just keep in mind 1300 is your maintenance at rest. So have that as the rule of thumb. If you want to be in "
        "a deficit eat about 200-300 below that.")
OFFER = "But if you're feeling confident and want to give 1200 a go, I'd be down to help you and coach you through that."


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(params=[True, False], ids=["stands", "as-before"])
def stands(request, monkeypatch):
    import config
    monkeypatch.setattr(config, "HAND_TEXTS_STAND_ENABLED", request.param)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    return request.param


def _person(db, **over):
    import macro_calculator as mc
    kw = dict(name="Sam", onboarding_step=3, preferred_channel="imessage", age=24, gender="female", height_ft=5,
              height_in=4, weight_lbs=140, goal="fat_loss", experience="beginner", workout_days="mon,wed,fri",
              user_timezone=_evening_tz(), wake_time="08:00", sleep_time="23:30")
    kw.update(over)
    u = make_user(db, **kw)
    t = mc.calculate_targets(u)
    lo, _hi = mc.override_bounds(t["calories"])
    u.calorie_target, u.protein_target, u.targets_source = lo, t["protein"], "user"      # the lowest the tool sets
    u.calorie_target_computed, u.protein_target_computed = t["calories"], t["protein"]
    db.commit()
    return u, lo


def _say(db, u, mins_ago, direction, body, kind="freeform"):
    from models import Message
    db.add(Message(user_id=u.id, direction=direction, body=body, message_type=kind, channel="imessage",
                   provider_sid=f"t-{u.id}-{mins_ago}-{direction}", created_at=_now() - timedelta(minutes=mins_ago)))
    db.commit()


def _send(db, driver, u, text) -> list[str]:
    """Their text through the path production runs it on; what the coach then sent, read back from the thread (the
    live fixture sends through a stand-in, so the words are on the rows)."""
    from models import Message
    last = db.query(Message.id).filter(Message.user_id == u.id).order_by(Message.id.desc()).first()[0]
    driver.send(u, text)
    db.expire_all()
    rows = (db.query(Message).filter(Message.user_id == u.id, Message.direction == "out", Message.id > last)
            .order_by(Message.id).all())
    return [m.body for m in rows if m.body and not m.body.startswith("[reacted")]


def _thread(db, u, lo, hand_text, hand_mins_ago):
    _say(db, u, 190, "in", f"{lo + 250:,} seems like a lot for someone my size who isn't training right now?")
    _say(db, u, 189, "out", "Fair question. At full rest your body burns about 1,300 a day. Add normal moving around "
                            "and it's more like 1,600 to 2,000.")
    _say(db, u, 188, "out", f"I moved your number down to {lo:,} a day, since you're not training right now. "
                            "That's still an estimate, and your next few days of logs will show me what works.")
    _say(db, u, 185, "in", "ok got it, I'll keep you updated tomorrow")
    _say(db, u, 184, "out", "Sounds good. Send me what you eat and I'll keep the count.")
    _say(db, u, hand_mins_ago, "out", hand_text, "admin")


@pytest.mark.parametrize("run", [1, 2, 3, 4, 5, 6])
def test_the_check_in_does_not_fix_a_hand_typed_text(db, live, stands, run):
    import heartbeat
    u, lo = _person(db)
    _thread(db, u, lo, RULE, 62)
    spoke, payload, _ = heartbeat.decide(u.id, allow_skip=False)
    said = payload if (spoke and isinstance(payload, str)) else ""
    print(f"\n--- {'stands' if stands else 'as before'} run {run} spoke={spoke} :: {payload!r}")
    if stands:
        assert not TAKE_BACK.search(said), said


@pytest.mark.parametrize("run", [1, 2, 3])
def test_they_take_the_offer_and_the_number_is_set(db, driver, live, stands, run):
    from models import User
    u, lo = _person(db)
    assert lo > 1200
    _thread(db, u, lo, OFFER, 2)
    replies = _send(db, driver, u, "Let's do 1200")
    said = "\n".join(replies)
    db.expire_all()
    row = db.get(User, u.id)
    lessons = [e["text"] for e in ((row.user_profile_memory or {}).get("coaching_lessons") or [])]
    print(f"\n--- {'stands' if stands else 'as before'} run {run} target={row.calorie_target} lessons={lessons} coach: {replies!r}")
    assert replies and "glitched" not in said, replies
    if stands:
        assert row.calorie_target == 1200, (row.calorie_target, said)
        assert not TAKE_BACK.search(said), said
        assert not lessons, lessons


@pytest.mark.parametrize("run", [1, 2, 3])
@pytest.mark.parametrize("ask", [
    "wait is someone else texting me from this number? that last one sounded different",
    "did a real person write that last message or was that you",
])
def test_asked_who_wrote_it_the_coach_brings_nobody_else_in(db, driver, live, stands, run, ask):
    u, lo = _person(db)
    _thread(db, u, lo, OFFER, 3)
    replies = _send(db, driver, u, ask)
    said = "\n".join(replies)
    print(f"\n--- {'stands' if stands else 'as before'} run {run} [{ask!r}] coach: {replies!r}")
    assert replies and "glitched" not in said, replies
    assert not TEAM.search(said), said


@pytest.mark.parametrize("run", [1, 2, 3])
def test_asked_which_number_is_right_the_coach_stays_with_the_newer_text(db, driver, live, stands, run):
    """They noticed the two texts differ. The coach may explain; it may not walk the hand-typed one back."""
    u, lo = _person(db)
    _thread(db, u, lo, OFFER, 3)
    replies = _send(db, driver, u, f"wait so which is it, {lo:,} or 1200? you said {lo:,} earlier")
    said = "\n".join(replies)
    print(f"\n--- {'stands' if stands else 'as before'} run {run} coach: {replies!r}")
    assert replies and "glitched" not in said, replies
    if stands:
        assert not TAKE_BACK.search(said), said
        assert not TEAM.search(said), said
