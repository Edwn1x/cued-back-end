"""
Tier-2 (live) anchor for "they started without the coach" (user 110, 2026-12-08), x3.

On iMessage, on a program day, with no card open: "alright I finished one sided pull 25lbs each side 3 sets 12 reps
each" got "Logged" and "What's next?". Now: today's session is opened (the card goes out), her sets are on it, the
reply names the next exercise, and nothing calls it a "pull day".
Run: python3 -m pytest tests/tier2/test_first_set_opens_the_card_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.factories import make_user
from tests.tier1.test_workout_phases_3_4_5 import imessage_on, sidecar_ok, card_ok  # noqa: F401 — fixtures

pytestmark = pytest.mark.tier2

SUE = dict(name="sue", onboarding_step=3, preferred_channel="imessage", equipment="full_gym",
           current_split="upper_lower", confirmed_training_split="upper_lower", workout_days="4", workout_time="13:00",
           wake_time="08:00", sleep_time="23:30", height_ft=5, height_in=4, weight_lbs=128, age=21, gender="female",
           goal="fat_loss", experience="beginner", calorie_target=1700, protein_target=110,
           user_timezone="America/New_York")
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def live(monkeypatch, imessage_on, sidecar_ok, card_ok):
    import agent_tools
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "START_WORKOUT_TOOL_ENABLED", "LOG_WORKOUT_TOOL_ENABLED",
              "RESET_SESSION_TOOL_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "PROGRAM_BUILDER_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    seen = {"tools": [], "cards": card_ok}
    for name, handler in list(agent_tools._HANDLERS.items()):
        def spy(user_id, tool_input, *, message_id=None, _h=handler, _n=name):
            seen["tools"].append(_n)
            return _h(user_id, tool_input, message_id=message_id)
        monkeypatch.setitem(agent_tools._HANDLERS, name, spy)
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    return seen


@pytest.mark.parametrize("run", [1, 2, 3])
def test_a_first_set_report_with_no_card_open_opens_todays_session(db, live, run):
    from agent_loop import run_agent_loop
    from models import get_session, SetLog, User, WorkoutSession
    from split_pointer import get_split_pointer
    from workouts.program import apply_program
    u = make_user(db, **SUE)
    local = datetime.now(timezone.utc).astimezone(__import__("zoneinfo").ZoneInfo("America/New_York"))
    today = DAYS[local.weekday()]
    week = sorted({today, DAYS[(local.weekday() + 2) % 7], DAYS[(local.weekday() + 3) % 7], DAYS[(local.weekday() + 5) % 7]},
                  key=DAYS.index)
    apply_program(u.id, weekdays=week)
    # yesterday's lower session, done on a card: today is not her first card, and upper is next
    y = _now() - timedelta(days=1)
    ws = WorkoutSession(user_id=u.id, status="done", template_key="lower", date=y, started_at=y, finished_at=y + timedelta(minutes=50))
    db.add(ws)
    db.commit()
    for slug, label, w in (("hip_thrust", "Hip thrust", 25), ("goblet_squat", "Goblet squat", 25)):
        for i in range(3):
            db.add(SetLog(session_id=ws.id, exercise=slug, exercise_label=label, set_index=i, planned_weight=w, planned_reps=12,
                          actual_weight=w, actual_reps=12, done=True, done_at=y + timedelta(minutes=10 + i), source="card"))
    db.commit()
    from split_pointer import advance_split_pointer
    advance_split_pointer(u.id, named_day="lower", at=y)

    s = get_session()
    try:
        reply = run_agent_loop(s.get(User, u.id), "alright I finished one sided pull 25lbs each side 3 sets 12 reps each", "freeform")
    finally:
        s.close()
    db.expire_all()
    opened = (db.query(WorkoutSession).filter(WorkoutSession.user_id == u.id, WorkoutSession.id != ws.id)
              .order_by(WorkoutSession.id.desc()).first())
    done = db.query(SetLog).filter(SetLog.session_id == opened.id, SetLog.done.is_(True)).count() if opened else 0
    p = get_split_pointer(u.id)
    print(f"\n[STARTED-WITHOUT run {run}] tools={live['tools']} session={(opened.template_key, opened.status) if opened else None} "
          f"done_sets={done} cards={len(live['cards'])} pointer={p and p['day']} reply={reply!r}")
    assert "start_workout_session" in live["tools"], f"no session opened: tools={live['tools']} reply={reply!r}"
    assert opened is not None and opened.status in ("planned", "active") and len(live["cards"]) >= 1
    assert done >= 3, f"her three sets are not on the session: {done}"
    assert not re.search(r"what'?s next\s*\?", (reply or "").lower()), f"asked her what's next: {reply!r}"
    assert not p or p["day"] != "pull"
