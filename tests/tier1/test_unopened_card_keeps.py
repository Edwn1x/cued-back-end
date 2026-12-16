"""A card nobody has logged on is not closed by the 6-hour sweep (UNOPENED_CARD_KEEPS_ENABLED).

Live 2026-12-15 (user 120): "No pressure this week, just open it whenever you get a lift in", and the card would have
closed at 3:30pm. Founder: "yes" to the fix.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import config
from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _ws(db, user, hours_ago, status="planned", done=False):
    from models import SetLog, WorkoutSession
    ws = WorkoutSession(user_id=user.id, date=_now() - timedelta(hours=hours_ago), template_key="pull", status=status,
                        started_at=_now() - timedelta(hours=hours_ago))
    db.add(ws)
    db.flush()
    db.add(SetLog(session_id=ws.id, exercise="deadlift", exercise_label="deadlift", set_index=0, planned_weight=135,
                  planned_reps=5, done=done, done_at=(_now() - timedelta(hours=hours_ago)) if done else None))
    db.commit()
    return ws.id


def _status(db, sid):
    from models import WorkoutSession
    db.expire_all()
    return db.get(WorkoutSession, sid).status


def test_untouched_cards_wait_a_week_touched_ones_still_close_after_6h(db, monkeypatch):
    from workouts.session_ops import abandon_stale
    monkeypatch.setattr(config, "UNOPENED_CARD_KEEPS_ENABLED", True)
    u = make_user(db)
    fresh_untouched = _ws(db, u, 8)
    active_untouched = _ws(db, make_user(db), 30, status="active")
    old_untouched = _ws(db, make_user(db), 24 * 8)
    touched = _ws(db, make_user(db), 8, status="active", done=True)
    abandon_stale()
    assert _status(db, fresh_untouched) == "planned"
    assert _status(db, active_untouched) == "active"
    assert _status(db, old_untouched) == "abandoned"
    assert _status(db, touched) == "abandoned"


def test_switch_off_keeps_the_6h_rule(db, monkeypatch):
    from workouts.session_ops import abandon_stale
    monkeypatch.setattr(config, "UNOPENED_CARD_KEEPS_ENABLED", False)
    sid = _ws(db, make_user(db), 8)
    abandon_stale()
    assert _status(db, sid) == "abandoned"
