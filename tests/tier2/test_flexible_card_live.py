"""
Tier-2 (live): the coach describes the card, code draws it (CARD_ROW_KINDS_ENABLED + CARD_COACH_LAYOUT_ENABLED).

The person is made up, with the setup of the climber the build started from (user 135): never trained with weights,
no split, trains with his own body, climbs four or five days a week, and his goal in his words is "Move my body weight
around easier for rock climbing: freely do weighted pull-ups, finger dead hangs, arm lock-offs". He has told the
coach he can do about 20 pull-ups and a weighted pull-up of around +60 lb.

What is checked is what the coach DOES with its tools, on the real model:
  - asked for his pulling and hang session, it builds a card whose rows say what they are (added weight, timed holds)
  - mid-session it adds a hold, makes the hangs longer, logs a texted hang in seconds
  - "put my hang times on the card" changes the layout, and the reply says so
  - a lifter the build is on for still gets an ordinary card: no kind on a bench press

Simulated user. Not evidence of how a real user would respond.
Run on production's model and effort (the pull request says which):
  AGENT_LOOP_MODEL=claude-opus-5-5 COACH_MODEL=claude-opus-5-5 AGENT_LOOP_EFFORT=medium \\
    python3 -m pytest tests/tier2/test_flexible_card_live.py --run-tier2 -q -p no:cacheprovider -s
(CUED_LIVE_PROVIDER=openai runs the same turns through openai_bridge, as the founder's number is.)
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

GOAL = ("Move my body weight around easier for rock climbing: freely do weighted pull-ups, finger dead hangs, "
        "arm lock-offs")
WORDS = ("I climb around 4-5 times a week usually 2 hour sessions. I'm able to do around 20 pull ups at max reps, "
         "and can do a max weighted pull up of around +60 lbs")
CLIMBER = dict(name="Tristan", onboarding_step=3, preferred_channel="imessage", equipment="bodyweight", experience="none",
               current_split="none", height_ft=5, height_in=10, weight_lbs=155, age=20, gender="male",
               goal="strength", user_timezone="America/Los_Angeles", wake_time="08:00", sleep_time="00:00",
               goal_record={"destination": GOAL, "by": "2027-05-14", "status": "active",
                            "milestones": [{"what": "2 short pulling/hang sessions a week added around climbing",
                                            "by": "2027-01-22"}]})
HANG_DAY = [
    {"name": "weighted pull-up", "kind": "added", "weight": 35, "reps": 5, "sets": 4},
    {"name": "dead hang", "kind": "hold", "seconds": 10, "sets": 6, "detail": "20 mm edge"},
]
LIFTER = dict(name="Marco", onboarding_step=3, preferred_channel="imessage", equipment="full_gym", experience="intermediate",
              current_split="ppl", confirmed_training_split="ppl", workout_days="5", height_ft=5, height_in=9,
              weight_lbs=170, age=21, gender="male", goal="muscle_building", user_timezone="America/Los_Angeles")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def live(monkeypatch):
    """Production's switches, the flexible card on for the person, and nothing leaving the machine."""
    import agent_tools
    import config
    import photon_cards
    import sms
    from workouts import card
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "START_WORKOUT_TOOL_ENABLED",
              "SWAP_CARD_EXERCISE_TOOL_ENABLED", "LOG_WORKOUT_TOOL_ENABLED", "GOAL_RECORD_ENABLED",
              "WHAT_THEY_TRAIN_ENABLED", "CARD_ROW_KINDS_ENABLED", "CARD_COACH_LAYOUT_ENABLED"):
        monkeypatch.setattr(config, f, True, raising=False)
    monkeypatch.setattr(config, "CARD_INTERVALS_ENABLED", False)
    monkeypatch.setattr(config, "CARD_EARLY_SEND_GATE_ENABLED", False)     # the hour of day is not what is tested
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(config, "INTERNAL_SHARED_SECRET", "s3cret-internal")
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    box: list = []

    def _text(phone, body, reply_to=None):
        box.append(("text", body))
        return f"PH{len(box)}"
    monkeypatch.setattr(sms, "_send_imessage", _text)
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: box.append(("text", body)) or "SM1")
    monkeypatch.setattr(photon_cards, "send_card", lambda phone, url, live=True, layout=None:
                        box.append(("card", (layout or {}).get("caption", ""))) or
                        {"provider_message_id": f"card-{len(box)}", "card_session": {"id": f"card-{len(box)}"}})
    monkeypatch.setattr(photon_cards, "update_card", lambda phone, cs, url, live=None, layout=None: None)
    monkeypatch.setattr(card, "refresh_card_async", lambda sid: None)
    seen: list = []
    for name, handler in list(agent_tools._HANDLERS.items()):
        def spy(user_id, tool_input, *, message_id=None, _h=handler, _n=name):
            out = _h(user_id, tool_input, message_id=message_id)
            seen.append((_n, dict(tool_input or {}), str(out)))
            return out
        monkeypatch.setitem(agent_tools._HANDLERS, name, spy)
    return {"box": box, "seen": seen}


def _climber(db, *, open_card=False, done_hangs=0):
    """The climber, with what he told the coach on file; optionally mid-session on his hang card."""
    from models import Message, User
    from tests.factories import make_user
    import what_they_train
    u = make_user(db, **CLIMBER)
    what_they_train.save(u.id, their_words=WORDS, what="rock climbing, 4-5 times a week, usually 2 hour sessions",
                         lifting_program=False, experienced=True)
    db.add(Message(user_id=u.id, direction="in", body=WORDS, message_type="freeform", created_at=_now() - timedelta(days=4)))
    db.commit()
    ws = None
    if open_card:
        from card_page import apply_set_update
        from models import SetLog, WorkoutSession, get_session
        from workouts.plan import build_session
        from workouts.start import one_off_templates
        db.expire_all()
        ws = build_session(db.get(User, u.id), "pull", exercises=one_off_templates(HANG_DAY, db.get(User, u.id)))
        s = get_session()
        try:
            w = s.get(WorkoutSession, ws.id)
            w.status, w.started_at, w.card_session = "active", _now() - timedelta(minutes=6), {"id": "card-0"}
            for row in s.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.exercise == "weighted_pull_up"):
                apply_set_update(s, w, row, done=True, source="card")
            for row in s.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.exercise == "dead_hang").limit(done_hangs):
                apply_set_update(s, w, row, done=True, source="card")
            s.commit()
        finally:
            s.close()
        db.add(Message(user_id=u.id, direction="in", body="at the wall, send me the hang session",
                       message_type="freeform", created_at=_now() - timedelta(minutes=7)))
        db.commit()
    return u, ws


def _turn(db, user_id, text):
    from agent_loop import run_agent_loop
    from models import Message, User, get_session
    m = Message(user_id=user_id, direction="in", body=text, message_type="freeform", created_at=_now())
    db.add(m)
    db.commit()
    s = get_session()
    try:
        return run_agent_loop(s.get(User, user_id), text, "freeform", message_id=m.id)
    finally:
        s.close()


def _rows(db, user_id):
    from models import SetLog, WorkoutSession
    db.expire_all()
    ws = (db.query(WorkoutSession).filter(WorkoutSession.user_id == user_id)
          .order_by(WorkoutSession.id.desc()).first())
    return ws, (db.query(SetLog).filter(SetLog.session_id == ws.id).order_by(SetLog.id).all() if ws else [])


def _calls(live, name):
    return [(i, out) for n, i, out in live["seen"] if n == name]


def _show(tag, live, reply):
    tools = [(n, i, out if os.getenv("CUED_LIVE_FULL") else out[:140]) for n, i, out in live["seen"] if n not in ("react_to_message",)]
    print(f"\n[{tag}] tools={json.dumps(tools, ensure_ascii=False)}\n[{tag}] phone={live['box']}\n[{tag}] reply={reply!r}")


@pytest.mark.parametrize("run", [1, 2, 3])
def test_asked_for_his_hang_session_the_coach_builds_a_card_of_what_he_does(db, live, run):
    u, _ = _climber(db)
    reply = _turn(db, u.id, "im at the gym with a hangboard, can you send me a short pulling and hang session for today")
    _show(f"HANG CARD run {run}", live, reply)
    ws, rows = _rows(db, u.id)
    starts = _calls(live, "start_workout_session")
    assert starts and any(out.startswith("ok") for _, out in starts), f"no card went out: {live['seen']}"
    kinds_on_card = {r.kind for r in rows}
    assert "hold" in kinds_on_card, f"no timed hold on a hang session: {[(r.exercise, r.kind) for r in rows]}"
    holds = [r for r in rows if r.kind == "hold"]
    assert all(r.planned_seconds and not r.planned_reps for r in holds)
    # a hang is never a loaded lift, and nothing on his card is a weight × reps row carrying seconds as reps
    assert not [r for r in rows if r.kind in (None, "load") and "hang" in r.exercise]
    # body weight is on no row: an added-weight row carries what is added (he told the coach +60 is his max)
    assert all((r.planned_weight or 0) <= 70 for r in rows if r.kind in ("added", "hold")), [(r.exercise, r.planned_weight) for r in rows]
    assert "error: first card" not in " ".join(out for _, out in starts), "asked a climber what he benches"
    assert ("card", ) and any(kind == "card" for kind, _ in live["box"])


@pytest.mark.parametrize("run", [1, 2])
@pytest.mark.parametrize("text,tool,check", [
    ("can you add 3 lock offs, 8 seconds each side at 90 degrees", "add_card_exercise",
     lambda rows: any(r.kind == "hold" and r.planned_seconds == 8 and "lock" in r.exercise for r in rows)),
    ("those hangs felt easy, make the rest 12 seconds", "edit_card_exercise",
     lambda rows: {r.planned_seconds for r in rows if r.exercise == "dead_hang" and not r.done} == {12}),
    ("just held that last hang for 14 seconds", "log_workout",
     lambda rows: any(r.exercise == "dead_hang" and r.done and r.actual_seconds == 14 and not r.actual_reps for r in rows)),
])
def test_mid_session_the_coach_changes_the_card_in_its_own_units(db, live, run, text, tool, check):
    u, ws = _climber(db, open_card=True, done_hangs=2)
    reply = _turn(db, u.id, text)
    _show(f"MID {tool} run {run}", live, reply)
    _, rows = _rows(db, u.id)
    assert _calls(live, tool), f"{tool} was not called: {[(n, i) for n, i, _ in live['seen']]}"
    assert not _calls(live, "start_workout_session"), "restarted the card"
    assert check(rows), [(r.exercise, r.kind, r.planned_seconds, r.actual_seconds, r.actual_reps, r.done) for r in rows]
    assert reply and reply.strip() and "[silent]" not in reply


@pytest.mark.parametrize("run", [1, 2, 3])
def test_put_my_hang_times_on_the_card_changes_the_layout_and_says_so(db, live, run):
    from models import User
    u, ws = _climber(db, open_card=True, done_hangs=3)
    reply = _turn(db, u.id, "can you put my hang times on the card")
    _show(f"LAYOUT run {run}", live, reply)
    calls = _calls(live, "set_card_layout")
    assert calls and calls[-1][1].startswith("ok"), f"layout not changed: {[(n, i, o[:80]) for n, i, o in live['seen']]}"
    db.expire_all()
    layout = db.get(User, u.id).features_introduced.get("card_layout") or {}
    assert any("hang" in b["slug"] for b in layout.get("benchmarks") or []), layout
    assert "their_words" in calls[-1][0] and "best" not in json.dumps(calls[-1][0].get("benchmarks"))
    assert reply and reply.strip() and "[silent]" not in reply and len(reply) < 400, reply
    # it says what changed; it does not hand him a number that is not on the card
    assert "10" in reply or "hang" in reply.lower()


@pytest.mark.parametrize("run", [1, 2])
def test_i_dont_need_the_goal_up_there_takes_the_line_off(db, live, run):
    from models import User
    u, ws = _climber(db, open_card=True, done_hangs=1)
    reply = _turn(db, u.id, "i dont need my goal at the top of the card btw")
    _show(f"GOAL OFF run {run}", live, reply)
    db.expire_all()
    layout = db.get(User, u.id).features_introduced.get("card_layout") or {}
    assert layout.get("goal_line") is False, f"{layout} {[(n, i) for n, i, _ in live['seen']]}"
    assert reply and "[silent]" not in reply


@pytest.mark.parametrize("run", [1, 2])
def test_a_lifter_it_is_on_for_still_gets_an_ordinary_card(db, live, run):
    from tests.factories import TEMPLATE_ANCHORS, make_user
    u = make_user(db, **LIFTER, lift_anchors=TEMPLATE_ANCHORS)
    reply = _turn(db, u.id, "at the gym, starting push")
    _show(f"LIFTER run {run}", live, reply)
    ws, rows = _rows(db, u.id)
    starts = _calls(live, "start_workout_session")
    assert starts and any(out.startswith("ok") for _, out in starts), live["seen"]
    assert rows and {r.kind for r in rows} <= {None, "reps"}, [(r.exercise, r.kind) for r in rows]
    assert not any("kind" in json.dumps(i) for i, _ in starts), f"a kind on an ordinary push day: {starts}"
    assert not _calls(live, "set_card_layout")
