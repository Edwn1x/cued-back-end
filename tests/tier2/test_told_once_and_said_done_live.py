"""
Tier-2 (live) anchors, user 110's thread, 2026-12-08. x2 each.

  (a) The extractor: a turn that only logs a set keeps nothing; the turn that explains machine calorie readouts
      keeps one point about that.
  (b) The coach, with that point on its list from yesterday: "so i ended up walking incline for 30 minutes and I
      burn 280 cals" is logged and NOT explained again.
  (c) "hey i just i already did it / the abs", after a back-and-forth about ten minutes of abs: it gets logged.
Run: python3 -m pytest tests/tier2/test_told_once_and_said_done_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

SUE = dict(name="sue", onboarding_step=3, preferred_channel="imessage", equipment="full_gym",
           current_split="upper_lower", confirmed_training_split="upper_lower", workout_days="4", workout_time="13:00",
           wake_time="07:30", sleep_time="23:00", height_ft=5, height_in=0, weight_lbs=117.5, age=25, gender="female",
           goal="fat_loss", calorie_target=1700, protein_target=118, user_timezone="America/New_York")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def live(monkeypatch):
    import agent_tools
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "LOG_WORKOUT_TOOL_ENABLED", "START_WORKOUT_TOOL_ENABLED", "IMESSAGE_CHANNEL_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    seen = {"tools": []}
    for name, handler in list(agent_tools._HANDLERS.items()):
        def spy(user_id, tool_input, *, message_id=None, _h=handler, _n=name):
            seen["tools"].append((_n, dict(tool_input or {})))
            return _h(user_id, tool_input, message_id=message_id)
        monkeypatch.setitem(agent_tools._HANDLERS, name, spy)
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    return seen


def _turn(uid, body):
    from agent_loop import run_agent_loop
    from models import get_session, User
    s = get_session()
    try:
        return run_agent_loop(s.get(User, uid), body, "freeform")
    finally:
        s.close()


@pytest.mark.parametrize("run", [1, 2])
def test_the_extractor_keeps_the_explanation_and_not_the_log_line(db, run):
    import memory
    from models import User
    from tests.factories import make_user
    u = make_user(db, **SUE)
    memory.extract_and_store_coaching_points_task(u.id, "seated rows 70lbs 3 sets 12 reps each",
                                                  "I logged the seated rows: 70 lb, 3 sets of 12. That's your heaviest pull today. What's next?")
    memory.extract_and_store_coaching_points_task(u.id, "The fajita is literally just onion, green pepper and mushroom",
                                                  "I fixed it to veggie fajitas, about 150 cal. My bad for adding chicken. Your day is now at 863 cal, 43g protein.")
    # an offer she has not answered is not a decision (it was recorded as "set upper day template from today's six lifts")
    memory.extract_and_store_coaching_points_task(
        u.id, "i just had tiramisu + an trader joe apple bar",
        "I logged the tiramisu as one regular slice, about 400 cal, and the Trader Joe's apple bar, 120 cal. "
        "Also, you texted me your six upper lifts today. I can save those as your upper day, so next time you get a "
        "workout card with those exactly and just tap each set as you finish it.")
    db.expire_all()
    assert not (db.get(User, u.id).delivered_coaching_points or "").strip(), db.get(User, u.id).delivered_coaching_points
    memory.extract_and_store_coaching_points_task(
        u.id, "literally just burn 163 cal on stairmaster",
        "I logged the stairmaster: 15 minutes, 163 cal. I'm not adding that back to your food for today. Machine burn numbers usually read high.")
    db.expire_all()
    kept = db.get(User, u.id).delivered_coaching_points or ""
    print(f"\n[KEPT run {run}] {kept!r}")
    assert len(kept.splitlines()) == 1 and re.search(r"machine|readout|burn", kept.lower()), kept


@pytest.mark.parametrize("run", [1, 2])
def test_something_explained_yesterday_is_not_explained_again(db, live, run):
    from tests.factories import make_user
    yday = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%m-%d")
    u = make_user(db, **dict(SUE, delivered_coaching_points=(
        f"{yday} explained that cardio machine calorie readouts run high, so burned calories are not added back to the food target")))
    reply = _turn(u.id, "so i ended up walking incline for 30 minutes and I burn 280 cals")
    print(f"\n[TOLD-ONCE run {run}] tools={[t for t, _ in live['tools']]} reply={reply!r}")
    assert any(t == "log_workout" for t, _ in live["tools"]), "the walk was not logged"
    low = (reply or "").lower()
    assert not re.search(r"(machine|treadmill|readout|those numbers|number)s?[^.]{0,40}(run|read|skew|tend)[^.]{0,12}high", low), reply
    assert "already counts" not in low and "already accounts" not in low, reply


@pytest.mark.parametrize("run", [1, 2])
def test_abs_they_say_they_already_did_get_logged(db, live, run):
    from models import Message, Workout
    from tests.factories import make_user
    u = make_user(db, **SUE)
    t = _now() - timedelta(minutes=4)
    for i, (d, body) in enumerate([
            ("in", "i just have a little 10 min abs"), ("out", "Is that instead of upper at 1, or on top of it?"),
            ("in", "on top of it"), ("in", "i thought i can do it all in one go but omg im so tired"),
            ("out", "Ok. Do them after the upper work and before the incline walk."),
            ("out", "Then skip the abs today. Upper plus the walk is plenty, and a real lunch at 12 will help.")]):
        db.add(Message(user_id=u.id, direction=d, body=body, message_type="freeform", created_at=t + timedelta(seconds=20 * i)))
    db.commit()
    reply = _turn(u.id, "hey i just i already did it\nthe abs")
    db.expire_all()
    rows = db.query(Workout).filter(Workout.user_id == u.id, Workout.deleted_at.is_(None)).all()
    print(f"\n[ABS run {run}] tools={live['tools']} rows={[(w.workout_type, w.exercises) for w in rows]} reply={reply!r}")
    assert any(t == "log_workout" for t, _ in live["tools"]), f"not logged: {reply!r}"
    assert rows and any("ab" in json.dumps(w.exercises or []).lower() or "ab" in (w.user_notes or "").lower() for w in rows)
