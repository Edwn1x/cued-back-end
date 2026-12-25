"""One page on each person, rewritten every night from their thread (person_page.py). Shadow first: written and
shown in admin, read by nothing that talks to people until PERSON_PAGE_SHOWN_ENABLED."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

import config
from tests.factories import make_user

NOW = datetime(2026, 12, 17, 12, 0)          # noon UTC = 4am Pacific, a fixed night

PAGE = """HOW TO COACH THEM
Sam lifts three days a week and came to add muscle. He texts short. He decides what he trains (inferred, 12-14 to 12-16).

HEALTH
Nothing in the thread.

BOUNDARIES
- Don't ask about dinner (said, 12-16).

WHAT WE GOT WRONG
- We asked for his bench twice. Ask once.

TEXTS THEY DIDN'T ASK FOR
Welcome: a note after training (inferred, 12-15 to 12-16).
Not welcome: dinner polls (said, 12-16).
When: late evenings.

NOT KNOWN YET
- His sleep."""


@pytest.fixture
def on(monkeypatch):
    monkeypatch.setattr(config, "PERSON_PAGE_ENABLED", True)
    monkeypatch.setattr(config, "PERSON_PAGE_SHOWN_ENABLED", False)


def _coach(monkeypatch, reply, seen=None):
    import person_page

    def fake(user_id, instruction):
        if seen is not None:
            seen.append(instruction)
        return reply
    monkeypatch.setattr(person_page, "_call", fake)


def _msg(db, u, direction, body, when, kind="freeform"):
    from models import Message
    m = Message(user_id=u.id, direction=direction, body=body, message_type=kind, created_at=when)
    db.add(m)
    db.commit()
    return m


def _pages(db, uid):
    from models import PersonPage
    db.expire_all()
    return db.query(PersonPage).filter(PersonPage.user_id == uid).order_by(PersonPage.id).all()


# ── the thread the coach is handed ───────────────────────────────────────────────────────────────────────────────

def test_thread_is_dated_in_their_time_and_names_what_cued_started(db, on):
    import person_page
    u = make_user(db, name="Sam")
    _msg(db, u, "in", "pushed 135 today", datetime(2026, 12, 16, 3, 30))                 # 7:30pm Pacific on the 15th
    _msg(db, u, "out", "nice, that's up 10", datetime(2026, 12, 16, 3, 31))
    _msg(db, u, "out", "how's the day going?", datetime(2026, 12, 16, 20, 0), kind="heartbeat")
    _msg(db, u, "out", "time for water", datetime(2026, 12, 16, 21, 0), kind="water_reminder")
    text, last_id = person_page.thread(db, u)
    lines = text.splitlines()
    assert lines[0].startswith("12-15 tue 7:30pm them: pushed 135 today")
    assert lines[1].startswith("12-15 tue 7:31pm you: nice")
    assert "you, unasked (check-in): how's the day going?" in lines[2]
    assert "you, unasked (water ping they turned on): time for water" in lines[3]
    assert last_id is not None


def test_thread_after_a_page_is_what_came_since_with_a_little_before(db, on, monkeypatch):
    import person_page
    monkeypatch.setattr(person_page, "OVERLAP", 2)
    u = make_user(db)
    old = [_msg(db, u, "in", f"old {i}", NOW - timedelta(days=3, minutes=-i)) for i in range(5)]
    _msg(db, u, "in", "new one", NOW - timedelta(hours=2))
    text, _ = person_page.thread(db, u, after_id=old[-1].id)
    assert "old 0" not in text and "old 2" not in text
    assert "old 3" in text and "old 4" in text and text.rstrip().endswith("new one")


def test_long_thread_keeps_the_newest(db, on, monkeypatch):
    import person_page
    monkeypatch.setattr(person_page, "MAX_THREAD_CHARS", 200)
    u = make_user(db)
    for i in range(20):
        _msg(db, u, "in", f"message number {i}", NOW - timedelta(minutes=60 - i))
    text, _ = person_page.thread(db, u)
    assert "message number 19" in text and "message number 0" not in text


# ── counted by code: which kinds they answered ───────────────────────────────────────────────────────────────────

def test_ledger_counts_each_kind_sent_and_answered(db, on):
    import person_page
    u = make_user(db)
    for d in (5, 4, 3):                                                       # three check-ins, none answered
        _msg(db, u, "out", "checking in", NOW - timedelta(days=d), kind="heartbeat")
    for d in (2, 1):                                                          # two recaps, one answered in the hour
        _msg(db, u, "out", "today: 1,900 cal", NOW - timedelta(days=d), kind="nightly_recap")
    _msg(db, u, "in", "thanks", NOW - timedelta(days=1) + timedelta(minutes=40))
    _msg(db, u, "out", "you're welcome", NOW - timedelta(days=1) + timedelta(minutes=41))      # a reply: not counted
    out = person_page.unasked_ledger(db, u, NOW)
    assert "- check-in: 3 sent; they texted within 6 hours after 0" in out
    assert "- nightly recap: 2 sent; they texted within 6 hours after 1 (this kind asks for no reply, so silence after it says nothing)" in out
    assert "you're welcome" not in out and "freeform" not in out
    assert "They texted you on 1 of those 14 days." in out


def test_ledger_is_empty_when_nothing_was_started(db, on):
    import person_page
    u = make_user(db)
    _msg(db, u, "in", "hi", NOW - timedelta(hours=1))
    _msg(db, u, "out", "hey", NOW - timedelta(hours=1))
    assert person_page.unasked_ledger(db, u, NOW) == ""


# ── the page's shape ─────────────────────────────────────────────────────────────────────────────────────────────

def test_a_good_page_is_kept_as_written():
    import person_page
    assert person_page.valid(PAGE) == PAGE


def test_markdown_on_the_headings_is_tidied():
    import person_page
    dressed = PAGE.replace("HOW TO COACH THEM", "**HOW TO COACH THEM**").replace("BOUNDARIES", "## Boundaries:")
    assert person_page.valid(dressed) == PAGE


@pytest.mark.parametrize("broken", [
    "",
    PAGE.replace("NOT KNOWN YET", "OPEN QUESTIONS"),                                    # a heading missing
    PAGE.replace("HEALTH\nNothing in the thread.\n\n", ""),                             # the health section left out
    PAGE.replace("BOUNDARIES", "X").replace("HOW TO COACH THEM", "BOUNDARIES").replace("X", "HOW TO COACH THEM"),   # out of order
    PAGE + "\n" + " ".join(["more"] * 420),                                              # far too long
])
def test_a_page_missing_a_heading_out_of_order_or_too_long_is_refused(broken):
    import person_page
    assert person_page.valid(broken) is None


# ── writing it ───────────────────────────────────────────────────────────────────────────────────────────────────

def test_first_page_is_written_from_the_thread(db, on, monkeypatch):
    import person_page
    u = make_user(db, name="Sam", coaching_summary="~5:30pm weather/water message with gym poll")
    _msg(db, u, "in", "no dinner tonight, big lunch", NOW - timedelta(hours=8))
    last = _msg(db, u, "out", "got it", NOW - timedelta(hours=8))
    seen = []
    _coach(monkeypatch, PAGE, seen)
    assert person_page.write(u.id, NOW) == PAGE
    (row,) = _pages(db, u.id)
    assert row.body == PAGE and row.last_message_id == last.id and row.words == len(PAGE.split()) and row.marks == 4
    ask = seen[0]
    assert "Their name: Sam. Tonight is Thursday 12-17, their time." in ask
    assert "## THE THREAD (oldest first)" in ask and "no dinner tonight, big lunch" in ask
    assert "YESTERDAY'S PAGE" not in ask
    assert "5:30pm" not in ask, "the older notes that went stale are not what the page is built from"


def test_nothing_moved_means_no_new_page(db, on, monkeypatch):
    import person_page
    u = make_user(db)
    _msg(db, u, "in", "hi", NOW - timedelta(hours=8))
    calls = []
    _coach(monkeypatch, PAGE, calls)
    assert person_page.write(u.id, NOW)
    assert person_page.write(u.id, NOW + timedelta(days=1)) is None
    assert len(calls) == 1 and len(_pages(db, u.id)) == 1


def test_a_rewrite_gets_yesterdays_page_and_what_came_since(db, on, monkeypatch):
    import person_page
    u = make_user(db)
    _msg(db, u, "in", "first day", NOW - timedelta(days=1, hours=8))
    seen = []
    _coach(monkeypatch, PAGE, seen)
    person_page.write(u.id, NOW - timedelta(days=1))
    _msg(db, u, "out", "how's the day going?", NOW - timedelta(hours=6), kind="heartbeat")     # ours, unanswered
    person_page.write(u.id, NOW)
    assert len(_pages(db, u.id)) == 2, "a text of ours they left unanswered is the thread moving too"
    ask = seen[1]
    assert "## YESTERDAY'S PAGE (your own earlier read)\nHOW TO COACH THEM" in ask
    assert "## THE THREAD SINCE THEN" in ask and "you, unasked (check-in): how's the day going?" in ask
    assert "- check-in: 1 sent; they texted within 6 hours after 0" in ask


def test_a_page_that_fails_its_checks_leaves_yesterdays_in_place(db, on, monkeypatch):
    import person_page
    u = make_user(db)
    _msg(db, u, "in", "hi", NOW - timedelta(days=1, hours=8))
    _coach(monkeypatch, PAGE)
    person_page.write(u.id, NOW - timedelta(days=1))
    _msg(db, u, "in", "back", NOW - timedelta(hours=3))
    for bad in ("just a paragraph with no headings", None):
        calls = []
        _coach(monkeypatch, bad, calls)
        assert person_page.write(u.id, NOW) is None
        assert len(calls) == 1, "a page with the wrong shape is not asked again"
    (row,) = _pages(db, u.id)
    assert row.body == PAGE


def test_a_page_that_runs_long_is_asked_once_to_cut(db, on, monkeypatch):
    import person_page
    u = make_user(db)
    _msg(db, u, "in", "hi", NOW - timedelta(hours=3))
    long = PAGE + "\n- " + " ".join(["more"] * 420)
    replies, seen = [long, PAGE], []

    def fake(user_id, instruction):
        seen.append(instruction)
        return replies.pop(0)
    monkeypatch.setattr(person_page, "_call", fake)
    assert person_page.write(u.id, NOW) == PAGE
    assert len(seen) == 2 and "## YOUR PAGE, WHICH RAN TO" in seen[1] and "Cut it to 300 words or fewer" in seen[1] and "everything under HEALTH" in seen[1]


def test_still_too_long_after_the_cut_is_refused(db, on, monkeypatch):
    import person_page
    u = make_user(db)
    _msg(db, u, "in", "hi", NOW - timedelta(hours=3))
    long = PAGE + "\n- " + " ".join(["more"] * 420)
    calls = []

    def fake(user_id, instruction):
        calls.append(1)
        return long
    monkeypatch.setattr(person_page, "_call", fake)
    assert person_page.write(u.id, NOW) is None and len(calls) == 2 and _pages(db, u.id) == []


def test_a_failure_in_the_call_costs_nothing(db, on, monkeypatch):
    import person_page
    u = make_user(db)
    _msg(db, u, "in", "hi", NOW - timedelta(hours=3))

    def boom(user_id, instruction):
        raise RuntimeError("model down")
    monkeypatch.setattr(person_page, "_call", boom)
    assert person_page.write(u.id, NOW) is None and _pages(db, u.id) == []


def test_someone_who_never_texted_gets_no_page(db, on, monkeypatch):
    import person_page
    u = make_user(db)
    _msg(db, u, "out", "hey, it's Cued", NOW - timedelta(hours=3), kind="onboarding_hello")
    calls = []
    _coach(monkeypatch, PAGE, calls)
    assert person_page.write(u.id, NOW) is None and calls == []


def test_only_the_newest_pages_are_kept(db, on, monkeypatch):
    import person_page
    monkeypatch.setattr(person_page, "KEEP_PAGES", 2)
    u = make_user(db)
    _coach(monkeypatch, PAGE)
    for d in range(4):
        _msg(db, u, "in", f"day {d}", NOW - timedelta(days=4 - d))
        assert person_page.write(u.id, NOW - timedelta(days=4 - d) + timedelta(hours=1))
    assert len(_pages(db, u.id)) == 2


# ── the nightly pass and the switches ────────────────────────────────────────────────────────────────────────────

def test_nightly_pass_writes_for_whoever_moved(db, on, monkeypatch):
    import person_page
    from models import PersonPage
    moved, still, gone = make_user(db), make_user(db), make_user(db, active=False)
    for u in (moved, still, gone):
        _msg(db, u, "in", "hi", NOW - timedelta(days=2))
    _coach(monkeypatch, PAGE)
    person_page.write(still.id, NOW - timedelta(days=1))
    _msg(db, moved, "in", "again", NOW - timedelta(hours=2))
    before = db.query(PersonPage).count()
    person_page.write_all()
    db.expire_all()
    assert len(_pages(db, moved.id)) == 1 and len(_pages(db, still.id)) == 1 and _pages(db, gone.id) == []
    assert db.query(PersonPage).count() >= before + 1


def test_off_means_nothing_is_written(db, monkeypatch):
    import person_page
    monkeypatch.setattr(config, "PERSON_PAGE_ENABLED", False)
    u = make_user(db)
    _msg(db, u, "in", "hi", NOW - timedelta(hours=2))
    calls = []
    _coach(monkeypatch, PAGE, calls)
    assert person_page.write_all() == 0 and calls == [] and _pages(db, u.id) == []


def test_the_coach_does_not_read_the_page_until_it_is_shown(db, on, monkeypatch):
    import person_page
    u = make_user(db)
    _msg(db, u, "in", "hi", NOW - timedelta(hours=2))
    _coach(monkeypatch, PAGE)
    person_page.write(u.id, NOW)
    assert person_page.context_block(u, db) == ""
    monkeypatch.setattr(config, "PERSON_PAGE_SHOWN_ENABLED", True)
    block = person_page.context_block(u, db)
    assert block.startswith("## YOUR PAGE ON THEM (your own read, rewritten ")
    assert "what they say now wins over it" in block and block.endswith("- His sleep.")


def test_shown_without_enabled_is_still_off(db, monkeypatch):
    import person_page
    monkeypatch.setattr(config, "PERSON_PAGE_ENABLED", False)
    monkeypatch.setattr(config, "PERSON_PAGE_SHOWN_ENABLED", True)
    assert person_page.shown() is False


# ── the rewrite stays a rewrite ──────────────────────────────────────────────────────────────────────────────────

def test_a_page_that_ran_long_is_told_so_on_the_next_rewrite(db, on, monkeypatch):
    import person_page
    from models import PersonPage
    u = make_user(db)
    first = _msg(db, u, "in", "hi", NOW - timedelta(days=1, hours=8))
    db.add(PersonPage(user_id=u.id, body=PAGE, words=342, last_message_id=first.id, created_at=NOW - timedelta(days=1)))
    db.commit()
    _msg(db, u, "in", "back", NOW - timedelta(hours=3))
    seen = []
    _coach(monkeypatch, PAGE, seen)
    assert person_page.write(u.id, NOW)
    assert "Yesterday's page ran to 342 words. Rewriting is not adding: tonight's page is 300 words or fewer (HEALTH is the one section never cut to make room)." in seen[0]
    assert "takes the place of what now matters least" in seen[0]


def test_a_page_within_its_length_gets_no_such_line(db, on, monkeypatch):
    import person_page
    u = make_user(db)
    _msg(db, u, "in", "hi", NOW - timedelta(days=1, hours=8))
    seen = []
    _coach(monkeypatch, PAGE, seen)
    person_page.write(u.id, NOW - timedelta(days=1))          # PAGE is far under 280 words
    _msg(db, u, "in", "back", NOW - timedelta(hours=3))
    person_page.write(u.id, NOW)
    assert "Rewriting is not adding" not in seen[1]


# ── the coach reads it (PERSON_PAGE_SHOWN_ENABLED) ───────────────────────────────────────────────────────────────

def _context(db, u):
    from agent_loop import build_loop_context
    from models import User
    db.expire_all()
    return build_loop_context(db.get(User, u.id), db)


def test_the_reply_context_carries_the_page_only_when_shown(db, on, monkeypatch):
    import person_page
    u = make_user(db, name="Sam")
    _msg(db, u, "in", "hi", NOW - timedelta(hours=2))
    _coach(monkeypatch, PAGE)
    person_page.write(u.id, NOW)
    assert "YOUR PAGE ON THEM" not in _context(db, u)
    monkeypatch.setattr(config, "PERSON_PAGE_SHOWN_ENABLED", True)
    ctx = _context(db, u)
    assert ctx.count("## YOUR PAGE ON THEM (your own read, rewritten ") == 1 and "- Don't ask about dinner (said, 12-16)." in ctx


def test_shown_with_no_page_yet_adds_nothing(db, on, monkeypatch):
    monkeypatch.setattr(config, "PERSON_PAGE_SHOWN_ENABLED", True)
    u = make_user(db, name="Sam")
    assert "YOUR PAGE ON THEM" not in _context(db, u)


def test_the_check_in_gets_the_page_once_and_only_where_it_is_shown(db, on, monkeypatch):
    import checkin_person
    import heartbeat
    import person_page
    from models import User
    monkeypatch.setattr(config, "CHECKIN_READS_PERSON_ENABLED", True)
    u = make_user(db, name="Sam")
    _msg(db, u, "in", "hi", NOW - timedelta(hours=2))
    _coach(monkeypatch, PAGE)
    person_page.write(u.id, NOW)
    for shown in (False, True):
        monkeypatch.setattr(config, "PERSON_PAGE_SHOWN_ENABLED", shown)
        db.expire_all()
        user = db.get(User, u.id)
        whole = heartbeat._proactive_context(user, db) + "\n\n" + checkin_person.context(user, db)
        assert whole.count("YOUR PAGE ON THEM") == (1 if shown else 0), "the check-in reads the page only where it is shown"
        assert "## THEIR SILENCE (counted by code)" in whole


def test_a_reply_four_hours_later_and_a_tapback_both_count(db, on):
    import person_page
    u = make_user(db)
    _msg(db, u, "out", "how's the morning?", NOW - timedelta(days=2, hours=8), kind="heartbeat")
    _msg(db, u, "in", "good, lifted at 11", NOW - timedelta(days=2, hours=4))                      # four hours on
    _msg(db, u, "out", "how's the morning?", NOW - timedelta(days=1, hours=8), kind="heartbeat")
    _msg(db, u, "in", "Liked", NOW - timedelta(days=1, hours=7), kind="reaction")                   # a tapback
    out = person_page.unasked_ledger(db, u, NOW)
    assert "- check-in: 2 sent; they texted within 6 hours after 2" in out


# ── health (2026-12-24) ──────────────────────────────────────────────────────────────────────────────────────────

def test_the_writer_is_told_what_health_is_and_that_their_call_stops_there():
    import person_page
    sy = person_page.SYSTEM
    assert person_page.SECTIONS[1] == "HEALTH"
    assert "It never reaches what is under HEALTH" in sy and "say in this paragraph where their call stops" in sy
    assert "No diagnosis and no label of your own" in sy and 'the section is exactly "Nothing in the thread."' in sy
    assert "stops you from following up on what is in this section" in sy


def test_a_page_from_before_health_is_rewritten_into_the_new_shape(db, on, monkeypatch):
    import person_page
    from models import PersonPage
    old = PAGE.replace("HEALTH\nNothing in the thread.\n\n", "")
    u = make_user(db)
    first = _msg(db, u, "in", "hi", NOW - timedelta(days=1, hours=8))
    db.add(PersonPage(user_id=u.id, body=old, words=len(old.split()), last_message_id=first.id, created_at=NOW - timedelta(days=1)))
    db.commit()
    _msg(db, u, "in", "back", NOW - timedelta(hours=3))
    seen = []
    _coach(monkeypatch, PAGE, seen)
    assert person_page.write(u.id, NOW) == PAGE
    assert "## YESTERDAY'S PAGE (your own earlier read)\nHOW TO COACH THEM" in seen[0], "the old page is still handed back"
    assert person_page.valid(old) is None, "an old-shape page is not saved as tonight's"
    assert "## THE THREAD (oldest first)" in seen[0] and "hi" in seen[0].split("## THE THREAD (oldest first)")[1], \
        "the whole thread is read again once, so what belongs under HEALTH from weeks ago can be found"


def test_a_new_shape_page_is_rewritten_from_what_came_since(db, on, monkeypatch):
    import person_page
    monkeypatch.setattr(person_page, "OVERLAP", 0)
    u = make_user(db)
    _msg(db, u, "in", "an old line", NOW - timedelta(days=2))
    seen = []
    _coach(monkeypatch, PAGE, seen)
    person_page.write(u.id, NOW - timedelta(days=1))
    _msg(db, u, "in", "a new line", NOW - timedelta(hours=3))
    person_page.write(u.id, NOW)
    assert "## THE THREAD SINCE THEN" in seen[1] and "a new line" in seen[1] and "an old line" not in seen[1].split("## THE THREAD SINCE THEN")[1]


def test_a_heading_with_words_on_its_line_is_still_a_heading():
    import person_page
    inline = PAGE.replace("HEALTH\nNothing in the thread.", "**HEALTH:** Nothing in the thread.")
    assert person_page.valid(inline) == PAGE
    assert person_page.valid(PAGE.replace("HEALTH\nNothing in the thread.", "HEALTH - Nothing in the thread.")) == PAGE
