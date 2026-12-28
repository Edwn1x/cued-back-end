"""
Tier-2 (live) anchor: a review the coach promised for later is covered in the Sunday sit-down and closed there.

Production, 2026-12-27: the coach had promised to "review the 1,400–1,500 cal week: weight trend and intake" at
7:00 pm on Sunday. The sit-down began at 4:00 pm and went over that same week. The promise stayed open, set to go
off three hours later as a second review. Founder: "that should be folded into this current sit down session and
removed from later".

Her texts below are the ones she sent, up to the third; the fourth and fifth are made up.
Simulated user. Not evidence of how a real user would respond.
Run: python3 -m pytest tests/tier2/test_sit_down_covers_open_promises_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2

PROMISE = "review the 1,400–1,500 cal week: weight trend and intake"
HER_TEXTS = [
    "yesss please",
    "This week left me confident and believe in myself more. Although the progress is insignificant, I have self efficacy that it works out",
    "it was mostly eating out or eating sweets",
    "yes i ate less earlier in the day so i could enjoy the meal out",
    "yes that sounds doable",
]
# Monday to today, as her week was logged: three days at 1,400–1,500 and four well under.
WEEK = [1589, 1050, 1517, 980, 1180, 1482, 498]
WEIGH_INS = [(9, 119.0), (8, 117.9), (5, 121.3), (3, 119.5), (0, 120.6)]


@pytest.fixture
def live(monkeypatch):
    import config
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


def _person(db):
    import commitments
    import sunday_review
    from models import Meal, Message, WeightLog
    from tests.factories import make_user
    from timefmt import local_day_bounds
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    u = make_user(db, name="sam", onboarding_step=3, preferred_channel="imessage", age=41, gender="female", height_ft=5, height_in=0,
                  weight_lbs=120.6, goal="fat_loss", experience="intermediate", calorie_target=1450, protein_target=118,
                  user_timezone="Asia/Bangkok",
                  goal_record={"destination": "49 to 50 kg, with the muscle kept", "by": "2027-03-31", "status": "active",
                               "focus": ["food"], "history": [],
                               "set_at": (now - timedelta(days=8)).isoformat(), "reviewed_at": (now - timedelta(days=8)).isoformat(),
                               "week": {"text": "eat 1,400 or more on 6 days", "by": now.date().isoformat()}})
    start_today, _ = local_day_bounds(u)
    for back, cal in zip(range(6, -1, -1), WEEK):
        at = start_today - timedelta(days=back) + timedelta(hours=12)
        if at > now:
            at = now - timedelta(hours=1)
        for part, share in (("breakfast: oats, egg, milk", 0.3), ("lunch: rice, chicken, vegetables", 0.4), ("dinner: fish, mung bean soup", 0.3)):
            db.add(Meal(user_id=u.id, description=part, calories=round(cal * share), protein_g=round(cal * share * 0.075),
                        eaten_at=at, logged_at=at, source="text"))
    for back, lbs in WEIGH_INS:
        db.add(WeightLog(user_id=u.id, weight_lbs=lbs, weighed_at=now - timedelta(days=back, hours=6)))
    db.add(Message(user_id=u.id, direction="out", message_type="sunday_review",
                   body="Got 10 min to go over your week? Say yeah, later, or not this week", created_at=now - timedelta(minutes=1)))
    db.commit()
    sunday_review._save(u.id, {"asked_at": (now - timedelta(minutes=1)).isoformat(), "status": "asked"})
    row = commitments.open_(u.id, "coach", PROMISE, due_at=now + timedelta(hours=3))
    return u, row["id"]


def _sit_down(db, u, cid, label, whole=False):
    """Her texts one at a time. Returns the turn on which the promise was closed (None = still open at the end)."""
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import Commitment, Message, get_session, User
    closed_on = None
    for n, text in enumerate(HER_TEXTS, 1):
        db.add(Message(user_id=u.id, direction="in", body=text, message_type="freeform",
                       created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
        db.commit()
        s = get_session()
        try:
            reply = run_agent_loop(s.get(User, u.id), text, "freeform") or ""
        finally:
            s.close()
        pop_turn_state(u.id)
        db.add(Message(user_id=u.id, direction="out", body=reply, message_type="freeform",
                       created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
        db.commit()
        db.expire_all()
        r = db.get(Commitment, cid)
        print(f"\n[{label} turn {n}] promise={r.status} outcome={r.outcome!r}\n  her: {text!r}\n  coach: {reply!r}")
        if r.status != "open" and closed_on is None:
            closed_on = n
            if not whole:
                break
    return closed_on


@pytest.mark.parametrize("run", [1, 2, 3])
def test_the_promised_review_is_closed_inside_the_sit_down(db, live, monkeypatch, run):
    import config
    monkeypatch.setattr(config, "SUNDAY_REVIEW_FOLDS_PROMISES_ENABLED", True)
    u, cid = _person(db)
    closed_on = _sit_down(db, u, cid, f"FOLDED run {run}")
    print(f"\n[FOLDED run {run}] closed on turn {closed_on}")
    assert closed_on is not None, "the sit-down went over the week and the promised review is still set to go off later"


@pytest.mark.parametrize("run", [1, 2, 3])
def test_as_it_was_before(db, live, monkeypatch, run):
    """Not asserted: printed, to see how often the promise was closed without being named in the sit-down."""
    import config
    monkeypatch.setattr(config, "SUNDAY_REVIEW_FOLDS_PROMISES_ENABLED", False)
    u, cid = _person(db)
    closed_on = _sit_down(db, u, cid, f"BEFORE run {run}")
    print(f"\n[BEFORE run {run}] closed on turn {closed_on}")


@pytest.mark.parametrize("run", [1, 2, 3])
def test_the_rest_of_the_sit_down_still_covers_what_was_promised(db, live, monkeypatch, run):
    """Not asserted beyond the close: printed, to read whether the weight trend and the intake are both gone over
    once the promise is no longer on the list."""
    import config
    monkeypatch.setattr(config, "SUNDAY_REVIEW_FOLDS_PROMISES_ENABLED", True)
    u, cid = _person(db)
    assert _sit_down(db, u, cid, "WHOLE", whole=True) is not None
