"""
Tier-2 (live): the coach fixes which exercise a name is (fix_exercise_match, workouts/exercise_links.py, 2026-12-30).
1. With an upper card open that has their "db incline" on it, and an older session of it: "fyi db incline is just the
   incline dumbbell press, same thing" → the coach links it; the open card's and the old session's sets are the
   library's incline db press now, still shown as "db incline".
2. Two names in their log: "rear delt pull and dumbbell rear delt pull are the same exercise, can you combine them" →
   the coach merges them; every set of both is under one exercise.
Each text goes the way production takes it: code's terse-set reader first, then the coach.
Run: python -m pytest tests/tier2/test_coach_fixes_an_exercise_match_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from tests.tier1.test_workout_phases_3_4_5 import imessage_on, sidecar_ok, card_ok  # noqa: F401 — fixtures
from tests.tier2.test_exercise_names_live import PERSON, _now, _turn, _on

pytestmark = pytest.mark.tier2


def _session(db, user, rows, *, days_ago, status="done", key="upper"):
    from models import WorkoutSession, SetLog
    ws = WorkoutSession(user_id=user.id, status=status, template_key=key, date=_now() - timedelta(days=days_ago),
                        started_at=_now() - timedelta(days=days_ago, minutes=5))
    db.add(ws); db.flush()
    for slug, label, w, r, n, done in rows:
        for i in range(n):
            db.add(SetLog(session_id=ws.id, exercise=slug, exercise_label=label, set_index=i, planned_weight=w,
                          planned_reps=r, done=done, actual_weight=w if done else None, actual_reps=r if done else None,
                          done_at=ws.date if done else None, source="card" if done else None))
    db.commit()
    return ws.id


def _rows(db, user_id):
    from models import SetLog, WorkoutSession
    db.expire_all()
    return [(r.session_id, r.exercise, r.exercise_label) for r in
            db.query(SetLog).join(WorkoutSession, SetLog.session_id == WorkoutSession.id)
            .filter(WorkoutSession.user_id == user_id).order_by(SetLog.id).all()]


def _links(user_id):
    from models import get_session, User
    s = get_session()
    try:
        return dict(s.get(User, user_id).exercise_links or {})
    finally:
        s.close()


@pytest.mark.parametrize("run", [1, 2])
def test_the_coach_links_their_name_to_the_lift_it_is(db, monkeypatch, imessage_on, sidecar_ok, card_ok, run):
    from models import Message
    from tests.factories import make_user
    _on(monkeypatch)
    u = make_user(db, **PERSON)
    _session(db, u, [("db_incline", "db incline", 30, 10, 3, True)], days_ago=4)
    _session(db, u, [("bench_press", "bench press", 75, 8, 3, False), ("db_incline", "db incline", 30, 10, 3, False)],
             days_ago=0, status="active")
    db.add(Message(user_id=u.id, direction="in", body="starting upper now", message_type="freeform",
                   created_at=_now() - timedelta(minutes=6)))
    db.commit()
    reply = _turn(u.id, "fyi db incline is just the incline dumbbell press, same thing")
    rows, links = _rows(db, u.id), _links(u.id)
    print(f"\n[run {run}] reply={reply!r}\n links={links}\n rows={sorted(set(rows))}")
    assert links.get("db incline", {}).get("id") == "incline_db_press", links
    assert {(e, lb) for _s, e, lb in rows if lb == "db incline"} == {("incline_db_press", "db incline")}
    assert reply and "[silent]" not in reply


@pytest.mark.parametrize("run", [1, 2])
def test_the_coach_merges_two_names_that_are_one_exercise(db, monkeypatch, imessage_on, sidecar_ok, card_ok, run):
    from tests.factories import make_user
    _on(monkeypatch)
    u = make_user(db, **PERSON)
    _session(db, u, [("rear_delt_pull", "rear delt pull", 15, 12, 3, True)], days_ago=6)
    _session(db, u, [("dumbbell_rear_delt_pull", "dumbbell rear delt pull", 15, 12, 3, True)], days_ago=2)
    reply = _turn(u.id, "rear delt pull and dumbbell rear delt pull in my log are the same exercise btw, can you combine them")
    rows, links = _rows(db, u.id), _links(u.id)
    print(f"\n[run {run}] reply={reply!r}\n links={links}\n rows={sorted(set(rows))}")
    assert links and {v.get("action") for v in links.values()} <= {"merge", "rename"}, links
    assert len({e for _s, e, _lb in rows}) == 1, rows                  # every set under one exercise
    assert reply and "[silent]" not in reply
