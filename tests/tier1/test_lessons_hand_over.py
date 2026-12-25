"""Lessons are kept on the page, where the coach reads the page (person_page.hands_over).

Production 2026-12-22 to 12-24: a full list of lessons (1,500 characters, about eleven) gave up whichever was
oldest or least shown. User 51 lost 16 in two days; user 110 lost the four she had been coached by longest. The
founder: "this seems very primitive of a system". The nightly page is written from the whole thread, so it can say
which miss still matters; a lesson is handed to it the night after it is saved and then leaves the list.
"""
from __future__ import annotations

from datetime import datetime

import pytest

import config
from tests.factories import make_user
from tests.tier1.test_person_page import NOW, PAGE, _msg, _pages

WRONG = ("- We asked for his bench twice. Ask once.\n"
         "- A food photo right after you suggest eating is the meal he is eating. Log it.\n"
         "- Check this year's posted hours before sending him to a gym.")
PAGE_WITH = PAGE.replace("- We asked for his bench twice. Ask once.", WRONG)
RECORD = "\n\nLESSONS HANDED OVER\n[aaa111] kept\n[bbb222] kept\n- [ccc333] dropped: a fault in the app, since fixed"


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(config, "PERSON_PAGE_ENABLED", True)
    monkeypatch.setattr(config, "PERSON_PAGE_SHOWN_ENABLED", True)
    monkeypatch.setattr(config, "LESSONS_TO_PAGE_ENABLED", True)
    monkeypatch.setattr(config, "LESSONS_ENABLED", True)


def _lessons(db, u, *pairs):
    u.user_profile_memory = {"coaching_lessons": [{"id": i, "text": t, "ts": "2026-12-16T20:00:00", "uses": 3}
                                                  for i, t in pairs]}
    db.commit()


def _coach(monkeypatch, reply, seen):
    import person_page

    def fake(user_id, instruction, **kw):
        seen.append((instruction, kw))
        return reply(instruction) if callable(reply) else reply
    monkeypatch.setattr(person_page, "_call", fake)


def _profile(db, u):
    db.expire_all()
    from models import User
    p = db.get(User, u.id).user_profile_memory or {}
    return [e["id"] for e in p.get("coaching_lessons") or []], {e["id"]: e for e in p.get("__history__") or []}


THREE = (("aaa111", "A food photo right after I suggest eating is the meal he's eating: log it."),
         ("bbb222", "Check this year's posted hours before suggesting a gym."),
         ("ccc333", "Don't send the card twice."))


def test_the_lessons_on_the_list_are_handed_to_the_page_and_then_leave_it(db, on, monkeypatch):
    import person_page
    u = make_user(db, name="Sam")
    _msg(db, u, "in", "pushed 135 today", datetime(2026, 12, 16, 3, 30))
    _lessons(db, u, *THREE)
    seen = []
    _coach(monkeypatch, PAGE_WITH + RECORD, seen)
    body = person_page.write(u.id, NOW)
    instruction, kw = seen[0]
    assert kw == {"system": person_page.SYSTEM_HANDED_OVER}
    assert "## LESSONS SAVED SINCE THE LAST PAGE" in instruction
    assert "[aaa111] A food photo right after I suggest eating is the meal he's eating: log it." in instruction
    assert body == PAGE_WITH and _pages(db, u.id)[-1].body == PAGE_WITH          # the record is not on the page
    held, history = _profile(db, u)
    assert held == []
    assert history["aaa111"]["invalidated_trigger"] == "page: kept"
    assert history["ccc333"]["invalidated_trigger"] == "page: dropped: a fault in the app, since fixed"


def test_a_lesson_that_left_for_the_page_can_be_brought_back(db, on, monkeypatch):
    import memory
    import person_page
    u = make_user(db, name="Sam")
    _msg(db, u, "in", "pushed 135 today", datetime(2026, 12, 16, 3, 30))
    _lessons(db, u, *THREE)
    _coach(monkeypatch, PAGE_WITH + RECORD, [])
    person_page.write(u.id, NOW)
    db.expire_all()
    from models import User
    profile = dict(db.get(User, u.id).user_profile_memory)
    assert memory.restore_entry(profile, "ccc333") == "coaching_lessons"
    assert [e["id"] for e in profile["coaching_lessons"]] == ["ccc333"]


def test_a_lesson_the_writer_did_not_account_for_stays_on_the_list(db, on, monkeypatch):
    import person_page
    u = make_user(db, name="Sam")
    _msg(db, u, "in", "pushed 135 today", datetime(2026, 12, 16, 3, 30))
    _lessons(db, u, *THREE)
    _coach(monkeypatch, PAGE_WITH + "\n\nLESSONS HANDED OVER\n[aaa111] kept\n[zzz999] kept", [])
    person_page.write(u.id, NOW)
    held, history = _profile(db, u)
    assert held == ["bbb222", "ccc333"] and set(history) == {"aaa111"}           # an id it made up changes nothing


def test_no_record_means_nothing_leaves_the_list(db, on, monkeypatch):
    import person_page
    u = make_user(db, name="Sam")
    _msg(db, u, "in", "pushed 135 today", datetime(2026, 12, 16, 3, 30))
    _lessons(db, u, *THREE)
    _coach(monkeypatch, PAGE_WITH, [])
    assert person_page.write(u.id, NOW) == PAGE_WITH
    assert _profile(db, u)[0] == ["aaa111", "bbb222", "ccc333"]


def test_a_page_that_fails_its_checks_takes_nothing_off_the_list(db, on, monkeypatch):
    import person_page
    u = make_user(db, name="Sam")
    _msg(db, u, "in", "pushed 135 today", datetime(2026, 12, 16, 3, 30))
    _lessons(db, u, *THREE)
    _coach(monkeypatch, PAGE_WITH.replace("BOUNDARIES", "LIMITS") + RECORD, [])
    assert person_page.write(u.id, NOW) is None
    assert _profile(db, u)[0] == ["aaa111", "bbb222", "ccc333"] and _pages(db, u.id) == []


def test_a_lesson_reworded_while_the_page_was_being_written_stays(db, on, monkeypatch):
    import person_page
    from models import User
    u = make_user(db, name="Sam")
    _msg(db, u, "in", "pushed 135 today", datetime(2026, 12, 16, 3, 30))
    _lessons(db, u, *THREE)

    def reply(instruction):
        row = db.get(User, u.id)
        p = dict(row.user_profile_memory)
        p["coaching_lessons"] = [dict(e, text="Check the posted hours AND the holiday page.") if e["id"] == "bbb222" else e
                                 for e in p["coaching_lessons"]]
        row.user_profile_memory = p
        db.commit()
        return PAGE_WITH + RECORD
    _coach(monkeypatch, reply, [])
    person_page.write(u.id, NOW)
    assert _profile(db, u)[0] == ["bbb222"]


def test_the_page_has_room_of_its_own_for_the_lessons(db, on):
    import person_page
    long = PAGE_WITH.replace("- His sleep.", "- " + " ".join(["word"] * 470))
    assert len(long.split()) > person_page.MAX_WORDS
    assert person_page.valid(long) is None                                       # the ordinary page: still 400
    assert person_page.valid(long, room=person_page.HANDOVER_WORDS) == long
    assert person_page.valid(long + " " + " ".join(["word"] * 100), room=person_page.HANDOVER_WORDS) is None


def test_someone_with_no_lessons_tonight_is_still_asked_the_handed_over_way(db, on, monkeypatch):
    """The section's wording is the same every night for them: lines already on the page are kept by it."""
    import person_page
    u = make_user(db, name="Sam")
    _msg(db, u, "in", "pushed 135 today", datetime(2026, 12, 16, 3, 30))
    seen = []
    _coach(monkeypatch, PAGE_WITH, seen)
    assert person_page.write(u.id, NOW) == PAGE_WITH
    assert seen[0][1] == {"system": person_page.SYSTEM_HANDED_OVER} and "LESSONS SAVED SINCE" not in seen[0][0]


@pytest.mark.parametrize("off", ["LESSONS_TO_PAGE_ENABLED", "PERSON_PAGE_SHOWN_ENABLED"])
def test_where_the_page_is_not_read_or_the_switch_is_off_nothing_changes(db, on, monkeypatch, off):
    import person_page
    monkeypatch.setattr(config, off, False)
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset())
    u = make_user(db, name="Sam")
    _msg(db, u, "in", "pushed 135 today", datetime(2026, 12, 16, 3, 30))
    _lessons(db, u, *THREE)
    seen = []
    _coach(monkeypatch, PAGE, seen)
    assert person_page.write(u.id, NOW) == PAGE
    assert seen[0][1] == {} and "LESSONS SAVED" not in seen[0][0]                # asked exactly as before
    assert _profile(db, u)[0] == ["aaa111", "bbb222", "ccc333"]


def test_it_reaches_the_trial_list_while_the_page_is_shown_to_nobody_else(db, on, monkeypatch):
    import person_page
    monkeypatch.setattr(config, "PERSON_PAGE_SHOWN_ENABLED", False)
    me, other = make_user(db, name="Ed"), make_user(db, name="Sam")
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({me.id}))
    assert person_page.hands_over(me) and not person_page.hands_over(other)


def test_the_ordinary_pages_instructions_are_untouched():
    import person_page
    assert "Up to 4 bullets: a miss of yours in the thread" in person_page.SYSTEM
    assert "LESSONS HANDED OVER" not in person_page.SYSTEM
    assert "Up to 4 bullets: a miss of yours in the thread" not in person_page.SYSTEM_HANDED_OVER
    assert person_page.SYSTEM_HANDED_OVER.count("WHAT WE GOT WRONG") == person_page.SYSTEM.count("WHAT WE GOT WRONG")


def test_the_lesson_writer_checks_a_new_lesson_against_the_pages_lines_too(db, on, monkeypatch):
    import lessons
    from models import PersonPage
    u = make_user(db, name="Sam")
    _lessons(db, u, ("ddd444", "Don't ask about dinner twice."))
    db.add(PersonPage(user_id=u.id, body=PAGE_WITH, words=len(PAGE_WITH.split()), last_message_id=1, marks=3))
    db.commit()
    held = lessons.held_lessons(u.id)
    assert held[0] == "Don't ask about dinner twice."
    assert "Check this year's posted hours before sending him to a gym." in held and len(held) == 4
    monkeypatch.setattr(config, "LESSONS_TO_PAGE_ENABLED", False)
    assert lessons.held_lessons(u.id) == ["Don't ask about dinner twice."]
