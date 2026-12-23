"""
Nightly: a lesson that repeats one written minutes earlier is archived.

What was there: two writers (the coach in its reply, a background writer after it) and two texts about one miss
each saved their own wording of the same lesson. On 2026-12-22 one account had four lessons about one bowl of oats
written inside two minutes, three about packaged-food numbers inside four, and its list holds about ten.

What it becomes (consolidation.merge_same_lessons, after the nightly consolidation):
  * only lessons written within the hour of one another are compared, so most nights make no model call, and two
    different lessons on one subject written days apart are never candidates (shown whole lists, the model folded
    "don't assume the meat in a photo" into "don't assume the vegetable")
  * the model names repeats and what dropping each would lose; code drops only what loses nothing, is still held
    with the same words, and was written within the hour of the one kept; at most half the list in a night
  * the model call happens before the row lock, and a run that changes something is a ConsolidationRun that
    consolidation.rollback undoes
The measured part is tests/tier2/test_lesson_writer_live.py.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import config
import consolidation
import lessons
from models import ConsolidationRun, User, get_session
from tests.factories import make_user


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "LESSONS_ENABLED", True)
    monkeypatch.setattr(config, "LESSONS_NIGHTLY_MERGE_ENABLED", True)


def _l(i, text, ts):
    return {"id": i, "text": text, "ts": ts, "uses": 0}


OATS_A = _l("a1", "When they log their oats, start from their usual and only change what they say changed.", "2026-12-22T04:24:10+00:00")
OATS_B = _l("b2", "When logging a meal they make regularly, go with their usual ingredients from past logs.", "2026-12-22T04:25:30+00:00")
HOURS = _l("c3", "Check the gym's posted break hours before saying the floor is open.", "2026-12-19T21:00:00+00:00")
PHOTO = _l("d4", "Don't default to chicken when the protein in a food photo is unclear.", "2026-12-17T08:35:00+00:00")


def _held(db, user_id):
    s = get_session()
    try:
        p = s.get(User, user_id).user_profile_memory or {}
        return [e["id"] for e in p.get("coaching_lessons") or []], p.get("__history__") or []
    finally:
        s.close()


def test_no_two_lessons_within_the_hour_means_no_model_call(db, monkeypatch):
    user = make_user(db, user_profile_memory={"coaching_lessons": [OATS_A, HOURS, PHOTO]})
    monkeypatch.setattr(lessons, "same_lesson_groups", lambda *a, **k: pytest.fail("the model was called"))
    assert consolidation.merge_same_lessons(user.id) == {"status": "noop"}


def test_only_lessons_written_near_another_are_shown_and_a_repeat_is_archived(db, monkeypatch):
    user = make_user(db, user_profile_memory={"coaching_lessons": [OATS_A, OATS_B, HOURS, PHOTO]})
    shown = []
    monkeypatch.setattr(lessons, "same_lesson_groups",
                        lambda entries, **k: shown.extend(e["id"] for e in entries) or [{"keep": "a1", "drop": ["b2"]}])
    res = consolidation.merge_same_lessons(user.id)
    assert shown == ["a1", "b2"]
    assert res["status"] == "ok" and res["removed"] == 1 and "same as" in res["summary"]
    live, history = _held(db, user.id)
    assert live == ["a1", "c3", "d4"]
    gone = [h for h in history if h["id"] == "b2"][0]
    assert gone["invalidated_by"] == "consolidation:same_lesson" and gone["invalidated_trigger"] == "kept:a1"
    s = get_session()
    try:
        run = s.query(ConsolidationRun).filter(ConsolidationRun.user_id == user.id).one()
        assert run.removed_count == 1 and not run.aborted
        run_id = run.id
    finally:
        s.close()
    assert consolidation.rollback(user.id, run_id)
    assert _held(db, user.id)[0] == ["a1", "b2", "c3", "d4"]


def test_a_pair_the_model_names_that_was_written_more_than_an_hour_apart_is_refused(db, monkeypatch):
    mid = _l("m1", "A lesson written between the two.", "2026-12-22T05:10:00+00:00")
    late = _l("z9", "When logging their oats, use their usual.", "2026-12-22T05:55:00+00:00")
    user = make_user(db, user_profile_memory={"coaching_lessons": [OATS_A, mid, late]})   # a1 and z9: 91 minutes
    monkeypatch.setattr(lessons, "same_lesson_groups", lambda entries, **k: [{"keep": "a1", "drop": ["z9"]}])
    assert consolidation.merge_same_lessons(user.id) == {"status": "noop"}
    assert _held(db, user.id)[0] == ["a1", "m1", "z9"]


def test_a_list_that_changed_while_the_model_read_it_is_left_alone(db, monkeypatch):
    user = make_user(db, user_profile_memory={"coaching_lessons": [OATS_A, OATS_B]})

    def groups(entries, **k):
        s = get_session()
        try:
            u = s.get(User, user.id)
            p = json.loads(json.dumps(u.user_profile_memory))
            p["coaching_lessons"][1]["text"] = "They edited this one in the meantime."
            u.user_profile_memory = p
            s.commit()
        finally:
            s.close()
        return [{"keep": "a1", "drop": ["b2"]}]

    monkeypatch.setattr(lessons, "same_lesson_groups", groups)
    assert consolidation.merge_same_lessons(user.id) == {"status": "noop"}
    assert _held(db, user.id)[0] == ["a1", "b2"]


def test_at_most_half_the_list_goes_in_one_night(db, monkeypatch):
    many = [_l(f"x{n}", f"Lesson number {n} about the oats they make.", f"2026-12-22T04:{20 + n}:00+00:00") for n in range(5)]
    user = make_user(db, user_profile_memory={"coaching_lessons": many})
    monkeypatch.setattr(lessons, "same_lesson_groups",
                        lambda entries, **k: [{"keep": "x0", "drop": ["x1", "x2", "x3", "x4"]}])
    assert consolidation.merge_same_lessons(user.id) == {"status": "noop"}       # 4 of 5 is more than half
    monkeypatch.setattr(lessons, "same_lesson_groups", lambda entries, **k: [{"keep": "x0", "drop": ["x1", "x2"]}])
    assert consolidation.merge_same_lessons(user.id)["removed"] == 2


class _Client:
    def __init__(self, raw):
        self.raw, self.sent, self.messages = raw, [], self

    def create(self, **kw):
        self.sent.append(kw)
        return SimpleNamespace(content=[SimpleNamespace(type="thinking", thinking="..."),
                                        SimpleNamespace(type="text", text=self.raw)], usage=None)


def test_the_model_answer_is_checked_before_anything_is_dropped():
    entries = [OATS_A, OATS_B, HOURS, PHOTO]
    raw = json.dumps({"groups": [
        {"keep": "a1", "drop": [{"id": "b2", "lost": None}]},
        {"keep": "c3", "drop": [{"id": "d4", "lost": "the photo rule is about meat, not gym hours"}]},   # loses something
        {"keep": "a1", "drop": [{"id": "c3", "lost": None}]},                                           # a1 named twice
        {"keep": "nope", "drop": [{"id": "d4", "lost": None}]},                                         # not a held id
    ]})
    client = _Client(raw)
    assert lessons.same_lesson_groups(entries, client=client) == [{"keep": "a1", "drop": ["b2"]}]
    sent = client.sent[0]
    assert "[a1] " + OATS_A["text"] in sent["messages"][0]["content"]
    assert sent["model"] == config.LESSONS_MODEL and sent["max_tokens"] >= 6000


@pytest.mark.parametrize("raw", ["not json", '{"groups": "none"}', '{"groups": []}', "[]"])
def test_a_bad_or_empty_answer_merges_nothing(raw):
    assert lessons.same_lesson_groups([OATS_A, OATS_B], client=_Client(raw)) == []


def test_one_lesson_is_never_sent_to_the_model():
    assert lessons.same_lesson_groups([OATS_A], client=None) == []


def test_the_nightly_sweep_runs_it_only_with_the_switch_on(db, monkeypatch):
    user = make_user(db)
    seen = []
    monkeypatch.setattr(config, "CONSOLIDATION_ENABLED", True)
    monkeypatch.setattr(consolidation, "consolidate_user", lambda uid: None)
    monkeypatch.setattr(consolidation, "merge_same_lessons", lambda uid: seen.append(uid))
    monkeypatch.setattr(config, "LESSONS_NIGHTLY_MERGE_ENABLED", False)
    consolidation.consolidate_all()
    assert seen == []
    monkeypatch.setattr(config, "LESSONS_NIGHTLY_MERGE_ENABLED", True)
    consolidation.consolidate_all()
    assert user.id in seen
