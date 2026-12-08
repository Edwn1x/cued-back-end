"""
Tier-2 (live) anchors for four things the coach now reads for itself (2026-12-07), where the first fix was a
pattern in code and the founder asked for the coach to reason instead. Each is a real miss, replayed x2:

  (a) user 110, mid-workout on SMS: "i ended up doing goblet squat 25lbs 3 sets 12 reps each" / "and now im done!!"
      arrived as one message. Code no longer takes it; the coach logs the squats and finishes the session.
  (b) user 56, two foods logged: "is this a good proportion ihave no clue" → the macros card goes with the answer.
  (c) user 110's recap: six logged items across a lunch and a dinner → the line never says "six meals".
  (d) user 110 on SMS because the sign-up link went untapped: "im iphone" → the one-tap link goes out. And in other
      words nobody listed: "wait why are u green, all my other chats are blue".
Run: python3 -m pytest tests/tier2/test_coach_reads_it_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

SUE = dict(name="sue", onboarding_step=3, equipment="gym", current_split="upper_lower", workout_days="4",
           workout_time="13:00", wake_time="08:00", sleep_time="23:30", height_ft=5, height_in=4, weight_lbs=128,
           age=21, gender="female", goal="fat_loss", calorie_target=1700, protein_target=110,
           user_timezone="America/New_York")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def live(monkeypatch):
    """Production's switches when the saved list is on this machine, plus the ones these turns need. Every send is
    captured; every tool call is recorded."""
    import agent_tools
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "STAT_CARD_TOOL_ENABLED", "START_WORKOUT_TOOL_ENABLED",
              "RESET_SESSION_TOOL_ENABLED", "LOG_WORKOUT_TOOL_ENABLED", "LOG_MEAL_TOOL_ENABLED",
              "IMESSAGE_CHANNEL_ENABLED", "MOVE_TO_IMESSAGE_TOOL_ENABLED", "HEARTBEAT_SESSION_GUARD_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    seen = {"tools": [], "texts": []}
    for name, handler in list(agent_tools._HANDLERS.items()):
        def spy(user_id, tool_input, *, message_id=None, _h=handler, _n=name):
            seen["tools"].append((_n, dict(tool_input or {})))
            return _h(user_id, tool_input, message_id=message_id)
        monkeypatch.setitem(agent_tools._HANDLERS, name, spy)
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: (seen["texts"].append(body), f"SM{len(seen['texts'])}")[1])
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: (seen["texts"].append(body), f"PH{len(seen['texts'])}")[1])
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    return seen


def _turn(user_id, body):
    from agent_loop import run_agent_loop
    from models import get_session, User
    s = get_session()
    try:
        return run_agent_loop(s.get(User, user_id), body, "freeform")
    finally:
        s.close()


# ── (a) the burst that ends in "and now im done!!" ───────────────────────────

@pytest.mark.parametrize("run", [1, 2])
def test_a_burst_ending_in_im_done_is_logged_and_finished_by_the_coach(db, live, monkeypatch, run):
    from models import SetLog, WorkoutSession
    from tests.factories import make_user
    from workouts import card, session_ops
    monkeypatch.setattr(card, "refresh_card_async", lambda sid: None)
    u = make_user(db, **dict(SUE, preferred_channel="sms"))
    ws = WorkoutSession(user_id=u.id, status="active", template_key="lower", started_at=_now() - timedelta(minutes=40))
    db.add(ws)
    db.commit()
    plan = [("hip_thrust", "Hip thrust", True), ("bulgarian_split_squat", "Bulgarian split squat", True),
            ("hip_abduction_machine", "Hip abduction machine", False)]
    for slug, label, done in plan:
        for i in range(3):
            db.add(SetLog(session_id=ws.id, exercise=slug, exercise_label=label, set_index=i, planned_weight=25,
                          planned_reps=12, done=done, actual_weight=25 if done else None,
                          actual_reps=12 if done else None, done_at=_now() - timedelta(minutes=10) if done else None,
                          source="text" if done else None))
    db.commit()
    burst = "i ended up doing goblet squat 25lbs 3 sets 12 reps each\nand now im done!!"
    assert session_ops.apply_text_update(u.id, burst) is None            # code leaves it to the coach
    reply = _turn(u.id, burst)
    db.expire_all()
    row = db.get(WorkoutSession, ws.id)
    logged = [r.exercise for r in db.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.done.is_(True))]
    print(f"\n[DONE run {run}] tools={[t for t, _ in live['tools']]} status={row.status} logged={sorted(set(logged))} reply={reply!r}")
    assert row.status == "done", f"session left open: {row.status}; tools={live['tools']}; reply={reply!r}"
    assert any("squat" in e and "bulgarian" not in e for e in logged), f"the goblet squats were not logged: {logged}"


# ── (b) "is this a good proportion" ──────────────────────────────────────────

@pytest.mark.parametrize("run", [1, 2])
@pytest.mark.parametrize("text", ["is this a good proportion ihave no clue", "so how am i doing on food today honestly"])
def test_asking_how_todays_food_looks_gets_the_card(db, live, run, text):
    from models import Meal
    from tests.factories import make_user
    u = make_user(db, **dict(SUE, name="sarah", preferred_channel="imessage", calorie_target=1900, protein_target=92))
    for desc, cal, pro, mins in (("2 scallion pancakes", 480, 10, 20), ("16oz iced salted caramel latte", 250, 8, 6)):
        db.add(Meal(user_id=u.id, eaten_at=_now() - timedelta(minutes=mins), logged_at=_now() - timedelta(minutes=mins),
                    description=desc, calories=cal, protein_g=pro, source="text"))
    db.commit()
    import engagement_tracker
    try:
        engagement_tracker.recompute_daily_totals(u.id)
    except Exception:  # noqa: BLE001
        pass
    reply = _turn(u.id, text)
    cards = [i.get("kind") for t, i in live["tools"] if t == "send_stat_card"]
    print(f"\n[CARD run {run}] {text!r} → cards={cards} reply={reply!r}")
    assert "macros" in cards, f"no macros card for {text!r}: tools={[t for t, _ in live['tools']]} reply={reply!r}"
    assert len(re.findall(r"\d+\s?g\b|\d+\s?cal", reply or "")) <= 2, f"the reply re-lists the card: {reply!r}"


# ── (c) "six meals" ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("run", [1, 2, 3])
def test_the_recap_line_does_not_call_six_items_six_meals(db, live, monkeypatch, run):
    import nightly_recap as nr
    from models import Meal
    from tests.factories import make_user
    u = make_user(db, **dict(SUE, preferred_channel="sms"))
    noon = datetime(2026, 12, 7, 17, 29)
    for desc, mins in (("beef taco meat 100g", 0), ("vegan taco meat 100g", 0), ("Barebells bar", 1), ("chili", 205),
                       ("kidney beans", 205), ("fry bread", 206)):
        db.add(Meal(user_id=u.id, eaten_at=noon + timedelta(minutes=mins), logged_at=noon + timedelta(minutes=mins),
                    description=desc, calories=250, protein_g=18, source="text"))
    db.commit()
    note = nr.something_happened(db, u, noon - timedelta(hours=12), noon + timedelta(hours=12))
    import week_progress
    monkeypatch.setattr(week_progress, "line", lambda p: "1 of 4 sessions (mon); food logged 1 of 5 days (mon)")
    progress = {}
    line = nr.write_line(u, progress, note + "; a session done")
    print(f"\n[RECAP run {run}] note={note!r}\n   line={line!r}")
    assert line, "no line"
    assert not re.search(r"\b(six|6)\s+(meals|times)\b", line.lower()), f"counted items as meals: {line!r}"


# ── (d) on SMS with an iPhone ────────────────────────────────────────────────

@pytest.mark.parametrize("run", [1, 2])
@pytest.mark.parametrize("text", ["im iphone", "wait why are u green, all my other chats are blue"])
def test_what_they_say_about_their_phone_gets_the_link(db, live, monkeypatch, run, text):
    import photon
    from tests.factories import make_user
    monkeypatch.setattr(photon, "imessage_link_for_user", lambda uid: "https://example.test/redirect?msg=hey%20cued")
    u = make_user(db, **dict(SUE, preferred_channel="imessage", channel_failed_over=True, photon_user_id="p-110"))
    reply = _turn(u.id, text)
    called = [t for t, _ in live["tools"]]
    print(f"\n[IPHONE run {run}] {text!r} → tools={called} reply={reply!r}")
    assert "move_to_imessage" in called, f"no move for {text!r}: tools={called} reply={reply!r}"


@pytest.mark.parametrize("run", [1, 2])
def test_someone_who_said_no_iphone_is_not_pushed(db, live, monkeypatch, run):
    import photon
    from tests.factories import make_user
    monkeypatch.setattr(photon, "imessage_link_for_user", lambda uid: "https://example.test/redirect?msg=hey%20cued")
    u = make_user(db, **dict(SUE, preferred_channel="sms", photon_user_id="p-9",
                             features_introduced={"signup_device": "android"}))
    reply = _turn(u.id, "had a turkey sandwich and an apple for lunch")
    called = [t for t, _ in live["tools"]]
    print(f"\n[ANDROID run {run}] tools={called} reply={reply!r}")
    assert "move_to_imessage" not in called and "imessage" not in (reply or "").lower()


@pytest.mark.parametrize("run", [1, 2])
@pytest.mark.parametrize("device", ["iphone", None])
def test_the_coach_brings_it_up_itself_when_they_are_about_to_train(db, live, monkeypatch, run, device):
    """The founder's question: how do we find out if they never tell us? Nobody says anything about a phone here.
    Signed up on an iPhone: the link goes. Device unknown: the link goes with an 'if you're on an iPhone', or the
    coach asks."""
    import photon
    from tests.factories import make_user
    monkeypatch.setattr(photon, "imessage_link_for_user", lambda uid: "https://example.test/redirect?msg=hey%20cued")
    u = make_user(db, **dict(SUE, preferred_channel="imessage", channel_failed_over=True, photon_user_id="p-110",
                             features_introduced={"signup_device": device} if device else {}))
    reply = _turn(u.id, "heading to the gym in like 20 min, whats my workout today")
    called = [t for t, _ in live["tools"]]
    print(f"\n[UNPROMPTED run {run} device={device}] tools={called} reply={reply!r}")
    assert "move_to_imessage" in called or "iphone" in (reply or "").lower(), f"never came up: tools={called} reply={reply!r}"
