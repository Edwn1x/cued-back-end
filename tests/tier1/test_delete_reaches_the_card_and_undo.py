"""Deleting a logged workout takes its card session with it, and a delete can be undone.

Live 2026-12-09, user 56: a five-minute card session tapped through as a product demo. "can you delete that
workout card and data" soft-deleted the `workouts` row only; the card session stayed `done` and its nine sets
kept counting as a finished leg day, as PRs and as the next card's starting weights, while the coach said it was
gone. Then "oh like earlier workouts" deleted a dance rehearsal the coach described as "the walks" (the list gave
only the type, "cardio"), and "keep the walks" got a NEW entry logged from memory, because there was no undo."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _card_session(db, user, *, when=None):
    """A finished card session with done sets and its mirrored `workouts` row, as a close leaves them."""
    from models import SetLog, Workout, WorkoutSession
    # Seconds ago and finished in the same second: a session that starts on one side of local midnight and finishes on
    # the other is counted on two days of the week (this failed when the suite ran at 1:55 am Pacific, 2026-12-11).
    when = when or _now() - timedelta(seconds=20)
    ws = WorkoutSession(user_id=user.id, date=when, template_key="legs", status="done", started_at=when,
                        finished_at=when + timedelta(seconds=1), total_volume_lb=1425, pr_count=1)
    db.add(ws)
    db.flush()
    for i in range(3):
        db.add(SetLog(session_id=ws.id, exercise="squat", exercise_label="Squat", set_index=i, planned_weight=95,
                      planned_reps=5, actual_weight=95, actual_reps=5, done=True, done_at=when + timedelta(seconds=i),
                      source="card"))
    w = Workout(user_id=user.id, workout_type="legs", completed=True, date=when, user_notes=f"card session #{ws.id}",
                exercises=[{"name": "Squat", "sets": 3, "reps": 5, "weight": 95.0}])
    db.add(w)
    db.commit()
    return ws.id, w.id


def _manage(user_id, **tool_input):
    from agent_tools import handle_manage_log
    return handle_manage_log(user_id, tool_input)


def test_deleting_a_card_workout_takes_the_session_and_its_sets_out_of_history(db):
    from models import WorkoutSession, get_session
    from workouts.plan import _last_session_sets
    from workouts.review import exercise_history
    import week_progress
    u = make_user(db, name="Sarah", onboarding_step=3)
    ws_id, w_id = _card_session(db, u)
    s = get_session()
    try:
        from models import User
        assert len(_last_session_sets(s, u.id, "squat")) == 3 and exercise_history(s, u.id, "squat")
        assert week_progress.progress(s.get(User, u.id), s)["sessions"]["done"] == 1
    finally:
        s.close()

    out = _manage(u.id, action="delete", entity="workout", id=w_id)
    assert out.startswith("ok: deleted workout") and "card session and sets are out of their history" in out
    assert "legs" in out and "Squat" in out and "a card session" in out          # it says what it deleted
    assert "restore" in out

    db.expire_all()
    assert db.get(WorkoutSession, ws_id).status == "deleted"
    s = get_session()
    try:
        assert _last_session_sets(s, u.id, "squat") == []                         # not the next card's starting point
        assert exercise_history(s, u.id, "squat") == []                           # not a PR baseline or review history
        from models import User
        prog = week_progress.progress(s.get(User, u.id), s)
    finally:
        s.close()
    assert prog["sessions"]["done"] == 0 and prog["sessions"]["days"] == []         # not a session this week


def test_restore_puts_the_same_workout_and_its_card_session_back(db):
    from models import Workout, WorkoutSession, get_session
    from workouts.plan import _last_session_sets
    u = make_user(db, name="Sarah", onboarding_step=3)
    ws_id, w_id = _card_session(db, u)
    _manage(u.id, action="delete", entity="workout", id=w_id)
    out = _manage(u.id, action="restore", entity="workout", id=w_id)
    assert out.startswith(f"ok: restored workout id={w_id}") and "count again" in out
    db.expire_all()
    assert db.get(Workout, w_id).deleted_at is None and db.get(WorkoutSession, ws_id).status == "done"
    assert db.query(Workout).filter(Workout.user_id == u.id).count() == 1         # the same row, not a new one
    s = get_session()
    try:
        assert len(_last_session_sets(s, u.id, "squat")) == 3
    finally:
        s.close()


def test_a_text_logged_workout_is_restored_as_it_was_and_named_for_what_it_is(db):
    from models import Workout
    u = make_user(db, name="Sarah", onboarding_step=3, user_timezone="America/Los_Angeles")
    w = Workout(user_id=u.id, workout_type="cardio", completed=True, date=datetime(2026, 12, 8, 5, 6),   # Mon Dec 7, 9:06 pm Pacific
                exercises=[{"name": "dance rehearsal"}], user_notes="finished dance, said 'holy death'")
    db.add(w)
    db.commit()
    out = _manage(u.id, action="delete", entity="workout", id=w.id)
    assert "cardio" in out and "Mon Dec 7" in out and "dance rehearsal" in out    # the day and what it was, not just "cardio"
    assert "card session" not in out
    back = _manage(u.id, action="restore", entity="workout", id=w.id)
    assert back.startswith("ok: restored workout") and "dance rehearsal" in back
    db.expire_all()
    row = db.get(Workout, w.id)
    assert row.deleted_at is None and row.exercises == [{"name": "dance rehearsal"}]
    assert db.query(Workout).filter(Workout.user_id == u.id).count() == 1


def test_list_says_what_each_workout_is_and_what_was_deleted_lately(db):
    from models import Meal, Workout
    u = make_user(db, name="Sarah", onboarding_step=3, user_timezone="America/Los_Angeles")
    now = _now()
    kept = Workout(user_id=u.id, workout_type="cardio", completed=True, date=now - timedelta(days=1), exercises=[{"name": "walk"}])
    gone = Workout(user_id=u.id, workout_type="cardio", completed=True, date=now - timedelta(days=2),
                   exercises=[{"name": "dance rehearsal"}], deleted_at=now - timedelta(hours=1))
    old = Workout(user_id=u.id, workout_type="push", completed=True, date=now - timedelta(days=30), deleted_at=now - timedelta(days=20))
    meal = Meal(user_id=u.id, description="burrito", calories=700, protein_g=40, eaten_at=now, logged_at=now, source="text",
                deleted_at=now - timedelta(minutes=5))
    db.add_all([kept, gone, old, meal])
    db.commit()
    out = _manage(u.id, action="list")
    head, _, deleted = out.partition("DELETED IN THE LAST WEEK")
    assert f"workout [id {kept.id}] cardio" in head and "walk" in head
    assert f"[id {gone.id}]" not in head and f"workout [id {gone.id}]" in deleted and "dance rehearsal" in deleted
    assert f"meal [id {meal.id}] burrito" in deleted
    assert f"[id {old.id}]" not in out                                             # deleted long ago: not offered


def test_a_restored_meal_counts_in_the_day_again(db):
    from models import Meal, User
    u = make_user(db, name="Sarah", onboarding_step=3)
    now = _now()
    m = Meal(user_id=u.id, description="burrito", calories=700, protein_g=40, eaten_at=now, logged_at=now, source="text")
    db.add(m)
    db.commit()
    assert _manage(u.id, action="delete", entity="meal", id=m.id).startswith("ok: deleted meal")
    db.expire_all()
    assert (db.get(User, u.id).calories_today or 0) == 0
    out = _manage(u.id, action="restore", entity="meal", id=m.id)
    assert out.startswith(f"ok: restored meal id={m.id} (burrito")
    db.expire_all()
    assert db.get(Meal, m.id).deleted_at is None
    assert db.get(User, u.id).calories_today == 700 and db.get(User, u.id).protein_today == 40
    assert "700" in out                                                           # the result quotes the day's total


def test_restore_refuses_what_it_should(db):
    from models import Workout
    u = make_user(db, name="Sarah", onboarding_step=3)
    other = make_user(db, name="Other", onboarding_step=3)
    live = Workout(user_id=u.id, workout_type="push", completed=True, date=_now())
    theirs = Workout(user_id=other.id, workout_type="push", completed=True, date=_now(), deleted_at=_now())
    db.add_all([live, theirs])
    db.commit()
    assert "not deleted" in _manage(u.id, action="restore", entity="workout", id=live.id)
    assert _manage(u.id, action="restore", entity="workout", id=theirs.id).startswith("error: no workout")   # someone else's row
    assert _manage(u.id, action="restore", entity="event", id=1).startswith("error: restore works on")
    assert _manage(u.id, action="restore", entity="workout").startswith("error: restore requires an id")
    db.expire_all()
    assert db.get(Workout, theirs.id).deleted_at is not None


def test_a_deleted_session_is_closed_to_the_card_and_not_an_unfinished_card(db):
    from models import WorkoutSession
    import card_page
    import inspect
    u = make_user(db, name="Sarah", onboarding_step=3)
    ws_id, w_id = _card_session(db, u)
    _manage(u.id, action="delete", entity="workout", id=w_id)
    db.expire_all()
    assert db.get(WorkoutSession, ws_id).status == "deleted"
    src = inspect.getsource(card_page)
    # seven write paths since 2026-12-28 (the warm-ups route, workouts/warmups.py), every one closed to a deleted session
    assert 'in ("done", "abandoned")' not in src and src.count('in ("done", "abandoned", "deleted")') == 7
