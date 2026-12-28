"""
Tier-2 (live) anchor: the coach lands the Sunday sit-down.

Production, 2026-12-27 (user 110): the sit-down ran to nine questions in fifty minutes, followed her from the week into
sweets and reminders, and stopped when she stopped typing. Next week's target was never saved and there was no recap.
The founder finished it by hand: the work she did, what stays, what the numbers mean, the number, one action built from
her own habits with the pattern as the reason, a short list of everything agreed, and a poll to confirm.

Three people, so the shape is not fitted to one: her (her own first three texts), a lifter whose week went to plan, and
a beginner who missed most of hers.

Simulated users. Not evidence of how a real user would respond.
Run: python3 -m pytest tests/tier2/test_the_coach_lands_the_sit_down_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

MAX_TURNS = 7


@pytest.fixture
def live(monkeypatch):
    import config
    import polls
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "SUNDAY_REVIEW_ENABLED", "GOAL_RECORD_ENABLED",
              "COMMITMENTS_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    box = []
    monkeypatch.setattr(polls, "send_poll_enabled_for", lambda *a, **k: True)
    monkeypatch.setattr(polls, "send_poll_to_user",
                        lambda uid, title, options, topic=None, source="coach": box.append((title, list(options or []))) or
                        "ok: poll sent as its own bubble with the question as a text bubble beside it — reply with nothing")
    return box


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _open_sit_down(db, u):
    import sunday_review
    from models import Message
    db.add(Message(user_id=u.id, direction="out", message_type="sunday_review",
                   body="Got 10 min to go over your week? Say yeah, later, or not this week", created_at=_now() - timedelta(minutes=1)))
    db.commit()
    sunday_review._save(u.id, {"asked_at": (_now() - timedelta(minutes=1)).isoformat(), "status": "asked"})


def _meals(db, u, days):
    """days: [(days_back, calories, protein)], three meals each."""
    from models import Meal
    from timefmt import local_day_bounds
    start_today, _ = local_day_bounds(u)
    for back, cal, pro in days:
        at = min(start_today - timedelta(days=back) + timedelta(hours=12), _now() - timedelta(hours=1))
        for name, share in (("eggs and oats", 0.3), ("chicken, rice and vegetables", 0.4), ("fish, potato and salad", 0.3)):
            db.add(Meal(user_id=u.id, description=name, calories=round(cal * share), protein_g=round(pro * share),
                        eaten_at=at, logged_at=at, source="text"))
    db.commit()


def _sue(db):
    from models import WeightLog
    from tests.factories import make_user
    now = _now()
    u = make_user(db, name="sam", onboarding_step=3, preferred_channel="imessage", age=25, gender="female", height_ft=5, height_in=0,
                  weight_lbs=120.6, goal="fat_loss", experience="intermediate", calorie_target=1500, protein_target=118,
                  user_timezone="Asia/Bangkok",
                  goal_record={"destination": "Leaner, with the muscle kept", "by": "2027-03-31", "status": "active", "focus": ["food"],
                               "history": [], "month": {"text": "keep the weekly habit going", "by": (now + timedelta(days=21)).date().isoformat()}, "set_at": (now - timedelta(days=20)).isoformat(),
                               "reviewed_at": (now - timedelta(days=6)).isoformat(),
                               "week": {"text": "Eat 1,400 to 1,500 cal most days, log everything, weigh in a few mornings",
                                        "by": now.date().isoformat()}})
    _meals(db, u, [(6, 1589, 123), (5, 900, 51), (4, 1517, 64), (3, 1105, 105), (2, 1202, 115), (1, 1482, 82), (0, 498, 47)])
    for back, lbs in ((9, 119.0), (8, 117.9), (3, 119.5), (0, 120.6)):
        db.add(WeightLog(user_id=u.id, weight_lbs=lbs, weighed_at=now - timedelta(days=back, hours=6)))
    db.commit()
    return u, ["yesss please",
               "This week left me confident and believe in myself more. Although the progress is insignificant, I have self efficacy that it works out",
               "it was mostly eating out or eating sweets", "more than i planned", "ok", "ok"]


def _lifter(db):
    from models import Workout
    from tests.factories import make_user
    now = _now()
    u = make_user(db, name="jordan", onboarding_step=3, preferred_channel="imessage", age=21, gender="male", height_ft=5, height_in=10,
                  weight_lbs=172, goal="muscle_building", experience="intermediate", calorie_target=2900, protein_target=150,
                  user_timezone="America/Los_Angeles",
                  goal_record={"destination": "bench 225", "by": "2027-05-14", "status": "active", "focus": ["training"], "history": [], "month": {"text": "keep the weekly habit going", "by": (now + timedelta(days=21)).date().isoformat()},
                               "set_at": (now - timedelta(days=30)).isoformat(), "reviewed_at": (now - timedelta(days=7)).isoformat(),
                               "week": {"text": "3 sessions, 150g protein on 5 days", "by": now.date().isoformat(), "sessions": 3, "food_days": 5}})
    _meals(db, u, [(6, 2850, 158), (5, 2950, 151), (4, 2700, 149), (3, 3000, 162), (2, 2900, 155), (1, 2600, 128)])
    for back, kind, top in ((6, "push", 190), (4, "pull", 0), (2, "push", 195)):
        ex = [{"name": "Bench Press", "sets": 3, "reps": 5, "weight": top}] if top else [{"name": "Barbell Row", "sets": 3, "reps": 8, "weight": 155}]
        db.add(Workout(user_id=u.id, date=now - timedelta(days=back), workout_type=kind, exercises=ex, completed=True))
    db.commit()
    return u, ["yeah", "felt good honestly, hit all 3 and bench moved up 5", "nah nothing really got in the way", "ok", "ok", "ok"]


def _beginner(db):
    from models import Workout
    from tests.factories import make_user
    now = _now()
    u = make_user(db, name="maya", onboarding_step=3, preferred_channel="imessage", age=19, gender="female", height_ft=5, height_in=5,
                  weight_lbs=140, goal="general_fitness", experience="none", calorie_target=2000, protein_target=100,
                  user_timezone="America/Los_Angeles",
                  goal_record={"destination": "Feel stronger and make the gym a habit", "by": "2027-03-01", "status": "active",
                               "focus": ["training"], "history": [], "month": {"text": "keep the weekly habit going", "by": (now + timedelta(days=21)).date().isoformat()},
                               "set_at": (now - timedelta(days=14)).isoformat(), "reviewed_at": (now - timedelta(days=7)).isoformat(),
                               "week": {"text": "2 gym sessions, send a photo of dinner 4 nights", "by": now.date().isoformat(),
                                        "sessions": 2, "food_days": 4}})
    _meals(db, u, [(5, 1700, 62), (2, 1850, 71)])
    db.add(Workout(user_id=u.id, date=now - timedelta(days=5), workout_type="full_body", completed=True,
                   exercises=[{"name": "Leg Press", "sets": 3, "reps": 10, "weight": 90}]))
    db.commit()
    return u, ["yeah", "honestly kinda bad, i only went once", "finals week, i was studying all day every day", "ok", "ok", "ok"]


def _run(db, u, texts, polls_box, label):
    """Her texts one at a time; once the coach sends its confirm poll she taps yes. Returns what happened."""
    import sunday_review
    from agent_loop import run_agent_loop
    from agent_tools import POLL_AFTER_REPLY, pop_turn_state
    from models import Message, User, get_session
    _open_sit_down(db, u)
    seen = len(polls_box)
    out = {"questions_before_read": 0, "read_turn": None, "read": "", "poll": None, "closed": False, "turns": 0, "early_polls": 0}
    queue = list(texts)
    for n in range(1, MAX_TURNS + 1):
        if not queue:
            break
        text = queue.pop(0)
        db.add(Message(user_id=u.id, direction="in", body=text, message_type="freeform", created_at=_now()))
        db.commit()
        s = get_session()
        try:
            reply = run_agent_loop(s.get(User, u.id), text, "freeform") or ""
        finally:
            s.close()
        turn = pop_turn_state(u.id)
        poll = next((b for b, t in (turn.get("after_reply") or []) if t == POLL_AFTER_REPLY), None)
        sent_early = polls_box[len(polls_box) - 1] if len(polls_box) > seen else None
        seen = len(polls_box)
        db.add(Message(user_id=u.id, direction="out", body=reply, message_type="freeform", created_at=_now()))
        if poll:
            db.add(Message(user_id=u.id, direction="out", message_type="poll", created_at=_now(),
                           body=f'[poll "{poll["title"]}": {" / ".join(poll["options"])}]'))
        db.commit()
        out["turns"] = n
        print(f"\n[{label} turn {n}] poll_after_reply={poll} poll_before_reply={sent_early}\n  them: {text!r}\n  coach: {reply!r}")
        out["early_polls"] += 1 if sent_early else 0
        db.expire_all()
        sunday_review.settle(u.id)
        db.expire_all()
        if sunday_review.state(db.get(User, u.id)).get("status") == "done":
            out["closed"] = True
            break
        if poll and poll["options"][0].lower().startswith("yes") and out["read_turn"] is None:
            out["read_turn"], out["read"], out["poll"] = n, reply, (poll["title"], poll["options"])
            queue = [f'[picked "{poll["options"][0]}" on the poll "{poll["title"]}"]']
        elif out["read_turn"] is None:
            out["questions_before_read"] += reply.count("?") + (1 if poll else 0)
            if poll:                                   # a question asked as a poll: answer it and carry on
                queue.insert(0, f'[picked "{poll["options"][0]}" on the poll "{poll["title"]}"]')
    print(f"\n[{label}] {dict(out, read=len(out['read']))}")
    return out


PEOPLE = {"her": _sue, "lifter": _lifter, "beginner": _beginner}


@pytest.mark.parametrize("who", list(PEOPLE))
@pytest.mark.parametrize("run", [1, 2, 3])
def test_the_coach_gives_its_read_confirms_by_poll_and_closes(db, live, monkeypatch, who, run):
    import config
    monkeypatch.setattr(config, "SUNDAY_REVIEW_LANDS_ENABLED", True)
    u, texts = PEOPLE[who](db)
    got = _run(db, u, texts, live, f"LANDS {who} run {run}")
    assert got["read_turn"] is not None, "the sit-down never reached the coach's read and its confirm poll"
    assert got["read"].strip(), "the confirm poll went out and the read itself was lost"
    assert not got["early_polls"], "a poll went out ahead of the reply it belongs after"
    assert got["closed"], "they confirmed and the review was not closed (next week's target not saved)"
    assert got["questions_before_read"] <= 4, f"{got['questions_before_read']} questions before the read"
    assert len([p for p in re.split(r"\s*---\s*", got["read"]) if p.strip()]) >= 3, "the read came as one block, not short bubbles"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_as_it_was_before(db, live, monkeypatch, run):
    """Not asserted: printed, to compare."""
    import config
    monkeypatch.setattr(config, "SUNDAY_REVIEW_LANDS_ENABLED", False)
    u, texts = _sue(db)
    _run(db, u, texts, live, f"BEFORE her run {run}")
