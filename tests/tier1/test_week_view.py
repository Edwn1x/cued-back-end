"""The week card shows their week (week_view.py): every calendar row, not only deadlines; a card's own title; their own
word for training that is not a lifting program; like things folded into one chip and the rest in "+N"; and a send
result that says exactly what was drawn. The deadline rule and the plan card are unchanged."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from tests.factories import make_user

PT = ZoneInfo("America/Los_Angeles")
SUN_NIGHT = datetime(2026, 10, 4, 20, 41, tzinfo=PT)     # the card shows Mon 10-05 to Fri 10-09
NOW = SUN_NIGHT.astimezone(timezone.utc)


def _naive(aware):
    return aware.astimezone(timezone.utc).replace(tzinfo=None)


def _row(user_id, title, when_aware, *, source="gcal", all_day=False, ends=None):
    from events import upsert_external_event
    return upsert_external_event(user_id, source=source, external_id=f"{title}@{when_aware.isoformat()}", title=title,
                                 occurred_at=_naive(when_aware), ends_at=_naive(ends) if ends else None, all_day=all_day)


def _day(d, h=0, m=0):
    """A local time on Mon 10-05 (d=0) .. Fri 10-09 (d=4)."""
    return datetime(2026, 10, 5 + d, h, m, tzinfo=PT)


def _by(state):
    return {d["dow"]: d for d in state["week"]}


def _non_lifter(db, what, days=None):
    return make_user(db, confirmed_training_days=days, current_split="none",
                     features_introduced={"what_they_train": {"what": what, "where": "home", "words": what,
                                                              "lifting_program": False}})


# ─── what shows ──────────────────────────────────────────────────────────────

def test_classes_and_other_events_now_show(db):
    """Before: only deadline-titled rows and lift days. A lecture, a discussion, an internship shift and an event the
    coach added (source model) were never drawn."""
    from stat_cards import week_state
    import week_view
    u = make_user(db)
    _row(u.id, "CS 61A Lecture", _day(0, 10), ends=_day(0, 11))
    _row(u.id, "Math 1A Discussion", _day(0, 13), ends=_day(0, 14))
    _row(u.id, "Internship shift", _day(1, 9), ends=_day(1, 17))
    from events import record_event
    record_event(u.id, "scheduled", source="model", title="Dentist", raw_text="Dentist",
                 occurred_at=_naive(_day(2, 15)))
    days = {d["date"].strftime("%a").lower(): d["items"] for d in week_view.days(u, _day(0).date(), 5, now=NOW)}
    assert [(i["kind"], i["label"], i["time"]) for i in days["mon"]] == [
        ("class", "CS 61A Lecture", "10:00"), ("class", "Math 1A Discussion", "13:00")]
    assert [(i["kind"], i["source"], i["status"]) for i in days["tue"]] == [("event", "gcal", "upcoming")]
    assert [(i["kind"], i["source"], i["label"]) for i in days["wed"]] == [("event", "model", "Dentist")]

    s = week_state(u.id, now_utc=NOW)
    by = _by(s)
    assert by["mon"]["items"] == [{"text": "2 class", "tone": "class"}]           # like items fold into one chip
    assert by["tue"]["items"] == [{"text": "internship", "tone": "event"}]
    assert by["wed"]["items"] == [{"text": "dentist", "tone": "event"}]
    assert s["subcaption"] == "2 classes · 2 events" and s["empty_note"] is None


def test_the_deadline_rule_is_unchanged(db):
    """exam / due are exactly the rows the deadline radar (schedule.deadline_items) returns, on the same local days;
    a class-typed title is a class unless it carries the 'due: ' prefix or a note that makes that day the quiz."""
    from schedule import deadline_items
    import week_view
    u = make_user(db)
    rows = [("Ochem midterm", _day(1, 10), False), ("due: Homework 4: RISC-V [CS61C]", _day(3), True),
            ("due: Lab 3 report", _day(2, 23, 59), False), ("Econ problem set due", _day(4, 17), False),
            ("cs70 Discussion (friday = quiz)", _day(2, 12), False),          # a Wednesday: a class
            ("cs70 Discussion (friday = quiz)", _day(4, 12), False),          # the Friday: the quiz
            ("Physics lab", _day(0, 14), False), ("Team dinner", _day(0, 19), False)]
    for title, when, all_day in rows:
        _row(u.id, title, when, source="bcourses" if title.startswith("due:") else "gcal", all_day=all_day)
    radar = {(d.when.replace(tzinfo=timezone.utc).astimezone(PT).date(), d.title, d.is_exam)
             for d in deadline_items(u.id, days=6, now=_naive(SUN_NIGHT))}
    view = {(d["date"], it["label"], it["kind"] == "exam")
            for d in week_view.days(u, _day(0).date(), 5, now=NOW) for it in d["items"] if it["kind"] in ("exam", "due")}
    from schedule import display_title
    assert view == {(d, display_title(t), e) for d, t, e in radar} and len(view) == 5
    kinds = {it["label"]: it["kind"] for d in week_view.days(u, _day(0).date(), 5, now=NOW) for it in d["items"]
             if it["kind"] in ("class", "event")}
    assert kinds == {"cs70 Discussion (friday = quiz)": "class", "Physics lab": "class", "Team dinner": "event"}


def test_a_deadline_already_past_today_drops_off_but_an_all_day_one_stays(db):
    """As the radar did: a timed deadline is gone from its due time; an all-day one is due all of its day."""
    from stat_cards import week_state
    u = make_user(db)
    tue_noon = _day(1, 12).astimezone(timezone.utc)
    _row(u.id, "Quiz 3", _day(1, 9))
    _row(u.id, "Essay due", _day(1), all_day=True)
    _row(u.id, "Chem lecture", _day(1, 10), ends=_day(1, 11))                 # over by noon
    _row(u.id, "Chem lecture", _day(1, 14), ends=_day(1, 15))
    tue = _by(week_state(u.id, now_utc=tue_noon))["tue"]
    assert tue["items"] == [{"text": "essay", "tone": "due"}, {"text": "chem", "tone": "class"}]


def test_the_card_title_the_coach_set_is_what_the_day_says(db):
    from models import WorkoutSession
    from stat_cards import week_state
    u = make_user(db, confirmed_training_days="mon,wed", current_split="ppl")
    db.add(WorkoutSession(user_id=u.id, date=_naive(_day(0, 17)), template_key="pull", status="planned",
                          title="Hangboard"))
    db.commit()
    by = _by(week_state(u.id, now_utc=NOW))
    assert by["mon"]["items"] == [{"text": "hangboard", "tone": "lift"}]
    assert by["mon"]["drawn"][0]["what"] == ["Hangboard at 5pm (a card you planned)"]
    assert by["wed"]["items"] == [{"text": "push", "tone": "lift"}]        # a planned card does not use up a split day


def test_someone_whose_training_is_not_lifting_gets_their_own_word(db):
    """walks + kettlebell four days a week: their days say 'walks', never 'full body' or 'lift'."""
    from stat_cards import week_state
    u = _non_lifter(db, "walks + kettlebell 4x a week", days="mon,tue,thu,fri")
    s = week_state(u.id, now_utc=NOW)
    by = _by(s)
    assert [by[d]["items"] for d in ("mon", "tue", "wed", "thu", "fri")] == [
        [{"text": "walks", "tone": "lift"}], [{"text": "walks", "tone": "lift"}], [],
        [{"text": "walks", "tone": "lift"}], [{"text": "walks", "tone": "lift"}]]
    assert s["subcaption"] == "4 training days"
    assert "lift" not in str(by["mon"]["drawn"])


@pytest.mark.parametrize("what,word", [
    ("walks + kettlebell 4x a week", "walks"),
    ("climbing, 8-10 hours a week", "climbing"),
    ("muay thai 3x", "muay thai"),
    ("bouldering and hangboard", "bouldering"),
    ("", "training"),
])
def test_their_word(db, what, word):
    import week_view
    assert week_view.their_word(_non_lifter(db, what or "x") if what else make_user(db)) == word


def test_the_empty_card_never_asks_a_non_lifter_for_lift_days(db):
    from stat_cards import week_state
    climber = _non_lifter(db, "climbing, 8-10 hours a week")
    s = week_state(climber.id, now_utc=NOW)
    assert s["empty_note"] == "nothing on the calendar." and "lift" not in (s["empty_short"] or "")
    lifter = make_user(db)
    s = week_state(lifter.id, now_utc=NOW)
    assert s["empty_note"] == "nothing on the calendar. tell me your lift days and they'll show here."
    assert s["empty_short"] == "nothing yet · tell me your lift days"


# ─── the send result ─────────────────────────────────────────────────────────

@pytest.fixture
def turn():
    from agent_tools import begin_turn, pop_turn_state
    started = []

    def _start(uid):
        begin_turn(uid)
        started.append(uid)
    yield _start
    for uid in started:
        pop_turn_state(uid)


def test_the_result_lists_every_chip_and_what_went_into_plus_n(db, turn, monkeypatch):
    import stat_cards
    from agent_tools import dispatch_tool
    u = make_user(db, confirmed_training_days="tue", current_split="ppl")
    _row(u.id, "Ochem midterm", _day(1, 8))
    _row(u.id, "Essay 1 due", _day(1, 9))
    _row(u.id, "Chem lecture", _day(1, 11), ends=_day(1, 12))
    _row(u.id, "Bio lecture", _day(1, 13), ends=_day(1, 14))
    _row(u.id, "Club meeting", _day(1, 18))
    real = stat_cards.week_state
    monkeypatch.setattr(stat_cards, "week_state", lambda uid, now_utc=None: real(uid, now_utc=NOW))
    turn(u.id)
    out = dispatch_tool("send_stat_card", {"kind": "week"}, u.id)
    assert out.startswith("ok: the this week card goes out right after your reply. It shows 1 exam · 1 due · "
                          "2 classes · 1 event · 1 lift day.")
    assert ("tue 10/6: \"ochem\" = exam 'Ochem midterm' 8am | \"push\" = push (next day in their split by their "
            "training days, no card yet) | \"essay\" = due 'Essay 1 due' 9am | \"+3\" = class 'Chem lecture' 11am; "
            "class 'Bio lecture' 1pm; event 'Club meeting' 6pm") in out
    assert "mon 10/5: nothing" in out and "Only what is listed here is on the card" in out


def test_the_result_says_the_empty_note(db, turn, monkeypatch):
    import stat_cards
    from agent_tools import dispatch_tool
    u = make_user(db)
    real = stat_cards.week_state
    monkeypatch.setattr(stat_cards, "week_state", lambda uid, now_utc=None: real(uid, now_utc=NOW))
    turn(u.id)
    out = dispatch_tool("send_stat_card", {"kind": "week", "first": True}, u.id)
    assert "BEFORE your text" in out and "nothing on these days" in out
    assert "The empty card says: 'nothing on the calendar. tell me your lift days and they'll show here.'" in out


def test_the_tool_description_says_what_the_week_card_shows():
    from agent_tools import SEND_STAT_CARD_TOOL
    d = SEND_STAT_CARD_TOOL["description"]
    assert "classes, other events" in d and "'3 class'" in d and "'+N'" in d


# ─── the picture ─────────────────────────────────────────────────────────────

def test_long_labels_shrink_before_they_are_cut():
    from stat_card_image import chip_text
    assert chip_text("push", 45.2) == ("push", 10)
    assert chip_text("full body", 45.2) == ("full body", 10)
    assert chip_text("2 events", 42) == ("2 events", 9)
    assert chip_text("discussion", 45.2) == ("discussion", 8)
    text, pt = chip_text("chest + biceps", 45.2)
    assert pt == 8 and text.endswith("…") and text.startswith("chest")


def test_the_busy_week_draws_at_two_to_one(db):
    import io
    from PIL import Image
    from stat_card_image import render_png, render_jpeg
    from stat_cards import week_state
    u = make_user(db, confirmed_training_days="mon,tue,wed,thu,fri", current_split="bro_split")
    for d in range(5):
        for h in (9, 11, 13, 15, 18):
            _row(u.id, f"Lecture {h}", _day(d, h), ends=_day(d, h + 1))
        _row(u.id, "A very long event title that never fits", _day(d, 20))
        _row(u.id, "Final exam", _day(d, 8))
        _row(u.id, "Problem set due", _day(d, 23))
    s = week_state(u.id, now_utc=NOW)
    assert all(len(d["items"]) == 3 and d["more"] for d in s["week"])
    assert Image.open(io.BytesIO(render_png(s))).size == (1200, 600)
    assert render_jpeg(s)[:2] == b"\xff\xd8"


def test_the_page_draws_class_and_event_chips(client, db, monkeypatch):
    import stat_cards
    from stat_cards import stat_token
    u = make_user(db)
    _row(u.id, "Chem lecture", _day(0, 10))
    _row(u.id, "Coffee with a friend", _day(1, 15))
    real = stat_cards.week_state
    monkeypatch.setattr(stat_cards, "week_state", lambda uid, now_utc=None: real(uid, now_utc=NOW))
    html = client.get(f"/card/stat/week?t={stat_token('week', u.id)}").get_data(as_text=True)
    assert 'class="chip class"' in html and 'class="chip event"' in html
    assert '<meta property="og:image:height" content="600">' in html


# ─── the plan card is untouched ──────────────────────────────────────────────

def test_the_plan_card_still_reads_their_program_and_can_disagree(db):
    """This step changes the week card only. The plan card reads users.program["days"] by weekday; the week card walks
    their split from the last day they trained. After a skipped day the two name different days for the same date.
    Recorded here as it stands today; the shared week (the next step) is where they become one answer."""
    import plan_card
    from stat_cards import week_state
    days = {"mon": "upper", "tue": "lower", "thu": "upper", "fri": "lower"}
    u = make_user(db, confirmed_training_days="mon,tue,thu,fri", current_split="upper_lower",
                  program={"days": dict(days)}, split_pointer_day="upper",
                  split_pointer_at=_naive(SUN_NIGHT - timedelta(days=2)))      # upper on Friday, not lower
    plan = plan_card.state(u, now=NOW)
    assert [w["label"] for w in plan["week"]] == ["up", "low", "", "up", "low", "", ""]
    wk = _by(week_state(u.id, now_utc=NOW))
    assert [wk[d]["items"][0]["text"] for d in ("mon", "tue", "thu", "fri")] == ["lower", "upper", "lower", "upper"]
