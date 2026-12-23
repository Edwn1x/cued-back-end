"""
A lesson is written when the person corrected the coach, once.

What was there: since 2026-12-14 the background lesson writer reads every exchange and decides for itself whether
the person corrected the coach. On 2026-12-21 and 12-22 it wrote 46 lessons for one account and 11 for another,
onto lists that hold about ten. "I wanna break a 6min mile", "Tell me about my heart rate" and "And 3 sips of
mango brisk" each produced one. Read by hand, 75 of its 97 lessons since 12-14 followed a text that corrected
nothing; the coach's own in-reply saves were 19 lessons, 18 of them after a real correction. And one correction
("Bro yk how I make the oats already???") was saved by both writers, twice over two minutes.

What it becomes:
  * the writer runs on a model that can tell a correction from a text (config.LESSONS_MODEL), called with room
    to think, and its answer is read from the text block
  * its instruction asks for the coach's miss AND the person's words that point at it, says it is not grading
    the coach, and says a guess the coach invited a fix for is the log working
  * it is shown the lessons already held, and one that is already written down is not written again
  * the "a lesson was just saved" check sees a lesson the list had no room for
The measured part is tests/tier2/test_lesson_writer_live.py.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import config
import lessons
from tests.factories import make_user


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "LESSONS_ENABLED", True)
    monkeypatch.setattr(config, "LESSONS_EXTRACT_ENABLED", True)
    monkeypatch.setattr(config, "LESSONS_MODEL_GATE_ENABLED", True)


class _Client:
    """Returns the given content blocks and keeps what it was sent."""

    def __init__(self, *blocks):
        self.blocks = list(blocks)
        self.sent = []
        self.messages = self

    def create(self, **kw):
        self.sent.append(kw)
        return SimpleNamespace(content=self.blocks, usage=None)


def _answer(**over):
    data = {"miss": "said the ribeye was still uneaten", "correction": "i ate the steak already",
            "lesson": "Check the food log before suggesting a food for later; they may have eaten it.",
            "already_held": False, "generalizable": True, "confidence": "high"}
    data.update(over)
    return SimpleNamespace(type="text", text=json.dumps(data))


def test_the_writer_is_shown_the_lessons_already_held():
    client = _Client(_answer())
    out = lessons.extract_lesson("I ate the steak already wym?", "Then the ribeye can be dinner.", "My bad.",
                                 client=client, held=["Verify the meat type in a photo before logging it."])
    assert out == "Check the food log before suggesting a food for later; they may have eaten it."
    sent = client.sent[0]["messages"][0]["content"]
    assert "- Verify the meat type in a photo before logging it." in sent
    assert "already holds" in sent


def test_with_nothing_held_the_writer_is_told_so():
    client = _Client(_answer())
    lessons.extract_lesson("I ate the steak already wym?", "p", "r", client=client)
    assert "(none yet)" in client.sent[0]["messages"][0]["content"]


def test_a_lesson_already_held_is_not_written_again():
    client = _Client(_answer(already_held=True))
    assert lessons.extract_lesson("I ate the steak already wym?", "p", "r", client=client,
                                  held=["Check the log before suggesting a food they may have eaten."]) is None


def test_the_answer_is_read_past_a_thinking_block():
    """Haiku 5.5 thinks first: content[0] is a thinking block with no text (live 2026-12-22, every answer was
    lost and the writer wrote nothing at all)."""
    client = _Client(SimpleNamespace(type="thinking", thinking="..."), _answer())
    assert lessons.extract_lesson("I ate the steak already wym?", "p", "r", client=client)


def test_a_thinking_model_gets_room_and_the_old_one_keeps_its_settings(monkeypatch):
    assert config.LESSONS_MODEL == "claude-haiku-5-5"
    assert lessons._call_settings("claude-haiku-4-5-20251001") == {"max_tokens": 300}
    new = lessons._call_settings("claude-haiku-5-5")
    assert new["max_tokens"] >= 2048 and new["output_config"] == {"effort": "low"}
    client = _Client(_answer())
    monkeypatch.setattr(config, "LESSONS_MODEL", "claude-haiku-5-5")
    lessons.extract_lesson("I ate the steak already wym?", "p", "r", client=client)
    assert client.sent[0]["model"] == "claude-haiku-5-5" and client.sent[0]["max_tokens"] >= 2048


def test_the_instruction_says_what_a_correction_is_and_is_not():
    p = lessons._PROMPT
    assert "You are not grading the coach" in p
    assert "the MISS" in p and "the WORDS" in p
    assert "the log is working as designed" in p          # a guess the coach invited a fix for
    assert "(the correction)" not in p                    # the old label told the model every text was one


def test_the_task_passes_the_held_lessons(db, monkeypatch):
    user = make_user(db, user_profile_memory={"coaching_lessons": [
        {"id": "a1", "text": "Verify the meat type in a photo before logging it.", "ts": "2026-12-01T00:00:00+00:00"}]})
    seen = {}
    monkeypatch.setattr(lessons, "_prior_coach_message", lambda uid, resp: "p")
    monkeypatch.setattr(lessons, "extract_lesson", lambda m, p, r, **kw: seen.update(kw) or None)
    lessons.extract_and_store_lesson_task(user.id, "I ate the steak already wym?", "My bad.")
    assert seen["held"] == ["Verify the meat type in a photo before logging it."]


def test_a_just_saved_lesson_the_list_had_no_room_for_still_counts_as_saved(db):
    """Until 2026-12-22 a new lesson on a full list was archived as it was saved, so the check below read the held
    list, saw nothing fresh, and the background writer saved the same correction a second time."""
    now = datetime(2026, 12, 22, 4, 25, tzinfo=timezone.utc)
    fresh = (now - timedelta(seconds=40)).isoformat()
    old = (now - timedelta(days=3)).isoformat()
    archived = make_user(db, user_profile_memory={
        "coaching_lessons": [{"id": "a1", "text": "An older lesson that is still held.", "ts": old}],
        "__history__": [{"id": "b2", "category": "coaching_lessons", "invalidated_by": "cap", "ts": fresh,
                         "text": "When they log their oats, start from their usual."}]})
    assert lessons._lesson_written_recently(archived.id, now=now)
    nothing_fresh = make_user(db, user_profile_memory={
        "coaching_lessons": [{"id": "a1", "text": "An older lesson that is still held.", "ts": old}],
        "__history__": [{"id": "b2", "category": "coaching_lessons", "invalidated_by": "cap", "ts": old,
                         "text": "An older archived lesson."},
                        {"id": "c3", "category": "food_preferences", "invalidated_by": "cap", "ts": fresh,
                         "text": "Likes oats."}]})
    assert not lessons._lesson_written_recently(nothing_fresh.id, now=now)
