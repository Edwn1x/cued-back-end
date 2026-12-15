"""Learned, not assumed (calendar_not_theirs.py, how_they_talk.py, lessons model gate).

2026-12-13/14: user 128 has 18 "Calculus" events on her own calendar for a class she doesn't take; the coach asked
"How'd calc go?" and offered to delete them from her real calendar. User 51 said "I was being sarcastic" and nothing
was kept. The founder: "im also thinking about in the case where it doesnt have prior info on the user or how they are?"
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def cal_on(monkeypatch):
    monkeypatch.setattr(config, "CALENDAR_NOT_THEIRS_ENABLED", True)


def _ev(db, user, title, days, series=None, source="gcal", ext=None):
    from models import Event
    e = Event(user_id=user.id, source=source, event_type="scheduled", title=title, raw_text=title,
              occurred_at=_now() + timedelta(days=days), external_id=ext or f"primary:{title}:{days}", series_id=series)
    db.add(e)
    db.commit()
    return e


def test_marking_hides_every_entry_of_it_and_its_series_and_keeps_their_words(db, cal_on):
    import calendar_not_theirs as cnt
    from models import Event, User, active, get_session
    u = make_user(db)
    a = _ev(db, u, "Calculus", 1, series="s1")
    _ev(db, u, "Calculus", 3, series="s1")
    _ev(db, u, "calculus ", 5)                            # same title, its own entry
    _ev(db, u, "Calc discussion (moved)", 2, series="s1")  # same series, another title
    keep = _ev(db, u, "CS 61C final", 1)
    out = cnt.handle_mark(u.id, {"event_id": a.id, "theirs": False, "their_words": "i dont take calc"})
    assert out.startswith("ok:") and "4 entries hidden" in out and "Their real calendar is unchanged" in out
    s = get_session()
    try:
        left = [e.title for e in active(s, Event, user_id=u.id).all()]
        user = s.get(User, u.id)
    finally:
        s.close()
    assert left == ["CS 61C final"] and keep.id
    block = cnt.context_block(user)
    assert "Calculus: \"i dont take calc\"" in block


def test_the_sync_keeps_them_out_and_theirs_again_lets_them_back(db, cal_on):
    import calendar_not_theirs as cnt
    from models import User, get_session
    u = make_user(db)
    _ev(db, u, "Calculus", 1, series="s1")
    cnt.mark(u.id, False, "dropped it", title="Calculus")
    s = get_session()
    try:
        user = s.get(User, u.id)
        rows = [{"title": "Calculus", "series_id": None}, {"title": "x", "series_id": "s1"}, {"title": "Gym", "series_id": None}]
        assert [r["title"] for r in cnt.filter_rows(user, rows)] == ["Gym"]
    finally:
        s.close()
    cnt.mark(u.id, True, "no wait calc is mine", title="Calculus")
    s = get_session()
    try:
        user = s.get(User, u.id)
        assert cnt.filter_rows(user, rows) == rows and cnt.context_block(user) is None
    finally:
        s.close()


def test_switch_off_nothing_changes(db, monkeypatch):
    import calendar_not_theirs as cnt
    monkeypatch.setattr(config, "CALENDAR_NOT_THEIRS_ENABLED", False)
    u = make_user(db, features_introduced={"not_theirs": {"calculus": {"title": "Calculus", "series": [], "words": "x"}}})
    rows = [{"title": "Calculus"}]
    assert cnt.filter_rows(u, rows) == rows and cnt.context_block(u) is None and cnt.tools() == []
    assert cnt.handle_mark(u.id, {"title": "Calculus", "theirs": False, "their_words": "nope"}).startswith("error")


def test_the_coach_is_told_to_say_never_mentioned_entries_as_what_the_calendar_shows(db, cal_on):
    from agent_loop import build_loop_context
    from models import User, get_session
    u = make_user(db)
    _ev(db, u, "Calculus", 1)
    s = get_session()
    try:
        ctx = build_loop_context(s.get(User, u.id), s)
    finally:
        s.close()
    assert "An entry they have never mentioned is what their calendar shows" in ctx


def test_how_they_talk_not_known_yet_until_something_is_learned(db, monkeypatch):
    import how_they_talk
    monkeypatch.setattr(config, "HOW_THEY_TALK_ENABLED", True)
    fresh = make_user(db)
    assert "Not known yet" in how_they_talk.context_block(fresh)
    learned = make_user(db, user_profile_memory={"communication_preferences": [
        {"id": "a1", "text": "jokes with sarcasm about school", "ts": "2026-12-14T23:00:00+00:00"}]})
    assert how_they_talk.context_block(learned) is None
    monkeypatch.setattr(config, "HOW_THEY_TALK_ENABLED", False)
    assert how_they_talk.context_block(fresh) is None


def test_lessons_model_gate_reads_a_correction_no_phrase_list_knows(monkeypatch):
    import lessons
    assert not lessons.looks_like_correction("I was being sarcastic dumbass")     # the old gate: nothing learned
    monkeypatch.setattr(config, "LESSONS_ENABLED", True)
    monkeypatch.setattr(config, "LESSONS_EXTRACT_ENABLED", True)
    seen = []
    monkeypatch.setattr(lessons, "_lesson_written_recently", lambda uid: False)
    monkeypatch.setattr(lessons, "_prior_coach_message", lambda uid, resp: "What made it fun?")
    monkeypatch.setattr(lessons, "extract_lesson", lambda m, p, r, user_id=None: seen.append(m) or None)
    monkeypatch.setattr(config, "LESSONS_MODEL_GATE_ENABLED", False)
    lessons.extract_and_store_lesson_task(1, "I was being sarcastic dumbass", "My bad, I missed that.")
    assert seen == []
    monkeypatch.setattr(config, "LESSONS_MODEL_GATE_ENABLED", True)
    lessons.extract_and_store_lesson_task(1, "I was being sarcastic dumbass", "My bad, I missed that.")
    assert seen == ["I was being sarcastic dumbass"]


class _C:
    def __init__(self, raw):
        self.raw = raw
        self.messages = self

    def create(self, **kw):
        from types import SimpleNamespace
        return SimpleNamespace(content=[SimpleNamespace(text=self.raw)], usage=None)


@pytest.mark.parametrize("quote,ok", [("i was being sarcastic", True), ("", False), ("you got my tone wrong", False)])
def test_with_the_model_gate_a_lesson_needs_the_correcting_words_in_their_message(monkeypatch, quote, ok):
    import json
    import lessons
    monkeypatch.setattr(config, "LESSONS_MODEL_GATE_ENABLED", True)
    raw = json.dumps({"correction": quote, "lesson": "They joke with sarcasm about school; read it as a joke.",
                      "generalizable": True, "confidence": "high"})
    out = lessons.extract_lesson("I was being sarcastic dumbass", "What made it fun?", "My bad.", client=_C(raw))
    assert bool(out) is ok


def test_an_over_long_lesson_keeps_its_first_whole_clause(monkeypatch):
    import json
    import lessons
    long = ("They use sarcasm to downplay difficult experiences; when they describe something going well right after "
            "something hard, read it as a joke and match their tone instead of congratulating them on it.")
    raw = json.dumps({"correction": "i was being sarcastic", "lesson": long, "generalizable": True, "confidence": "high"})
    out = lessons.extract_lesson("I was being sarcastic", "p", "r", client=_C(raw))
    assert out == "They use sarcasm to downplay difficult experiences."
