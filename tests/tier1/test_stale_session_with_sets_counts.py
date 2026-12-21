"""A session left open with sets on it is a workout that happened.

Production, 30 days to 2026-12-18: 3 of 7 sessions that had sets logged were never closed. The person texted their
numbers, or tapped some sets, and never slid the card shut; six hours later the sweep marked the session abandoned and
nothing was on record. User 119 logged all 13 sets of a lower day by text on 12-14 and was told on 12-18 "Your last
lift was upper, so today is lower". User 103 texted his pull numbers on 12-18; that night's recap had no training in
it, and his week card said 2 sessions.

Now the sweep closes such a session as done, as of its last set, with no message. One with nothing logged is still
abandoned, as before.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import config
from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _session(db, user, *, started_h_ago: float, sets: list[tuple[float, int, float]] = ()):
    """An open pull session; `sets` = (weight, reps, hours_ago) for the sets logged on it."""
    from models import SetLog, WorkoutSession
    ws = WorkoutSession(user_id=user.id, date=_now() - timedelta(hours=started_h_ago), template_key="pull",
                        status="active", started_at=_now() - timedelta(hours=started_h_ago))
    db.add(ws)
    db.flush()
    for i in range(3):
        row = SetLog(session_id=ws.id, exercise="lat_pulldown", exercise_label="lat pulldown", set_index=i,
                     planned_weight=75.0, planned_reps=10, done=False)
        if i < len(sets):
            w, r, h = sets[i]
            row.actual_weight, row.actual_reps, row.done, row.source = w, r, True, "text"
            row.done_at = _now() - timedelta(hours=h)
        db.add(row)
    db.commit()
    return ws.id


def test_a_session_with_sets_is_closed_as_done_at_its_last_set_and_nobody_is_texted(db, monkeypatch):
    import sms
    from models import Workout, WorkoutSession
    from workouts.session_ops import abandon_stale
    sent = []
    monkeypatch.setattr(sms, "send_sms", lambda *a, **k: sent.append(a))
    u = make_user(db, confirmed_training_split="ppl", confirmed_training_days="mon,wed,fri")
    sid = _session(db, u, started_h_ago=12, sets=[(115.0, 8, 7.0), (130.0, 6, 6.5)])
    assert abandon_stale(now=_now()) == 1
    db.expire_all()
    ws = db.get(WorkoutSession, sid)
    assert ws.status == "done" and ws.closed_via == "stale"
    assert abs((ws.finished_at - (_now() - timedelta(hours=6.5))).total_seconds()) < 120, "done as of the last set"
    w = db.query(Workout).filter(Workout.user_id == u.id).one()
    assert w.workout_type == "pull" and w.completed and w.exercises[0]["name"] == "lat pulldown"
    assert w.exercises[0]["weight"] == 130.0 and w.exercises[0]["sets"] == 2
    assert sent == [], "the sweep never messages anyone"
    assert abandon_stale(now=_now()) == 0, "closed once"


def test_a_session_with_nothing_logged_is_still_abandoned_and_the_switch_turns_it_off(db, monkeypatch):
    from models import Workout, WorkoutSession
    from workouts.session_ops import abandon_stale
    u = make_user(db)
    empty = _session(db, u, started_h_ago=8)
    assert abandon_stale(now=_now()) == 1
    db.expire_all()
    assert db.get(WorkoutSession, empty).status == "abandoned" and db.query(Workout).count() == 0

    monkeypatch.setattr(config, "STALE_SESSION_WITH_SETS_COUNTS_ENABLED", False)
    u2 = make_user(db, phone="+15550007777")
    sid = _session(db, u2, started_h_ago=12, sets=[(115.0, 8, 7.0)])
    assert abandon_stale(now=_now()) == 1
    db.expire_all()
    assert db.get(WorkoutSession, sid).status == "abandoned", "off = as before"


def test_a_session_still_being_worked_on_is_left_alone(db):
    from models import WorkoutSession
    from workouts.session_ops import abandon_stale
    u = make_user(db)
    sid = _session(db, u, started_h_ago=7, sets=[(115.0, 8, 0.2)])
    assert abandon_stale(now=_now()) == 0
    db.expire_all()
    assert db.get(WorkoutSession, sid).status == "active"
