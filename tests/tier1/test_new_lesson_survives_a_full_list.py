"""A lesson the coach writes today is kept, even when every lesson it holds is recent.

Production 2026-12-22 (user 51): the lessons list was full and all nine were under 14 days old, so every one of them
was inside the grace window. With nothing older to give up, the entry with the fewest showings went, and that is
always the one being written. Three lessons written that morning ("check the plan already agreed before saying which
day a session is", "don't assume what he takes before training", ...) were each archived in the second they were
saved, and when the coach asked for one back by id it was archived again at once.

Now the entry written (or restored) in this pass is the last to go: an older one from the window makes room.
"""
from __future__ import annotations

import config
from tests.factories import make_user


LESSONS = [
    "When he sends a food photo right after a suggestion to eat, log it as the meal instead of filing it as pantry stock or a label to keep for later.",
    "Overnight oats being prepared are not eaten yet: hold them in the pantry until he says he had them, and never count them toward the day early.",
    "A vague word like barely is not a portion size. When a yes could answer two different questions, ask which one before changing any number.",
    "Chips come in varieties with different numbers. Ask whether it was the chili lime kind or the rolled kind before putting either in the log.",
    "Once he names a brand, keep that exact name on every later mention of the item and never drift back to the generic word for it.",
    "Hours posted for a past year say nothing certain about this year. Give what is posted now, and say plainly when nothing is posted.",
    "When he gives a time frame, log only for that stretch. A morning is not the whole day unless he says the whole day himself.",
    "Check that a gym is open before naming it for a session. Regular hours do not hold over finals, breaks or public holidays.",
    "When he asks for something to be added to his calendar, add it straight away and skip the offer to confirm each detail first.",
    "A reminder about studying has no place after the semester ends. Ask whether it should continue once the term's last day has passed.",
    "Sleep numbers from the night before last are not last night. Name the night a number belongs to before drawing anything from it.",
    "When two workouts are named in one message, keep them as two sessions on their own days instead of merging them into one.",
]


def _fill_lessons(uid, n=12):
    from agent_tools import handle_remember
    for text in LESSONS[:n]:
        out = handle_remember(uid, {"action": "add", "category": "coaching_lessons", "text": text})
        assert out.startswith("ok"), out


def _lessons(db, uid):
    from models import User
    db.expire_all()
    return [e["text"] for e in (db.get(User, uid).user_profile_memory or {}).get("coaching_lessons") or []]


def test_the_lesson_just_written_is_kept_and_an_older_one_makes_room(db, monkeypatch):
    from agent_tools import handle_remember
    monkeypatch.setattr(config, "LESSONS_ENABLED", True)
    monkeypatch.setattr(config, "MEMORY_EVICT_PROTECT_FRESH_ENABLED", True)
    monkeypatch.setattr(config, "MEMORY_EVICT_FRESH_GRACE_DAYS", 14)
    u = make_user(db)
    _fill_lessons(u.id)                                  # full, and every entry written just now
    held = _lessons(db, u.id)
    assert LESSONS[-1] in held, "the newest of the fill is held"
    assert LESSONS[0] not in held and len(held) < len(LESSONS), "older ones made room"
    new = "Before saying which day a session is, check the plan already agreed in the thread."
    out = handle_remember(u.id, {"action": "add", "category": "coaching_lessons", "text": new})
    assert out.startswith("ok"), out
    after = _lessons(db, u.id)
    assert new in after, "the lesson written this turn is still there"
    assert sum(len(t) for t in after) <= config.LESSONS_SOFT_CAP + 50


def test_a_restore_the_coach_asked_for_is_not_archived_again(db, monkeypatch):
    import memory
    from agent_tools import handle_remember
    from models import User
    monkeypatch.setattr(config, "LESSONS_ENABLED", True)
    monkeypatch.setattr(config, "MEMORY_EVICT_PROTECT_FRESH_ENABLED", True)
    monkeypatch.setattr(config, "MEMORY_EVICT_FRESH_GRACE_DAYS", 14)
    u = make_user(db)
    _fill_lessons(u.id)
    db.expire_all()
    prof = db.get(User, u.id).user_profile_memory
    archived = next(e for e in prof[memory.HISTORY_KEY] if e.get("invalidated_by") == memory.EVICTED_BY)
    out = handle_remember(u.id, {"action": "restore", "entry_id": archived["id"]})
    assert out.startswith("ok: restored"), out
    assert archived["text"] in _lessons(db, u.id), "what the coach asked back is held"
