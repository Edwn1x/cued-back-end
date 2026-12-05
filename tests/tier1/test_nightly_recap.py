"""The nightly recap: the week at a glance with one line, on by default (build plan step 4.2).

Founder, 2026-12-04: "brief end of day recaps just so the user can see some progress or know
what they are working towards" ... "it should be a stat card if possible" ... "this should be by
default no opt in". And: never send a card dry.

  - on for anyone with a goal on file, with no opt-in
  - in their evening, before their usual sleep time; once a day; only on a day something happened
  - the card goes with one line the coach writes for that day. No line, no card (in code)
  - the first one says what it is and how to stop it; "stop the recaps" turns it off
  - it fades when recaps go unanswered, and it respects the same quiet rules as any check-in
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import config
from tests.factories import make_user

TZ = ZoneInfo("America/Los_Angeles")
DAY = date(2026, 12, 9)                                  # a wednesday in the goal's week


def _at(day: date, hour, minute=0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ).astimezone(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _flags(monkeypatch):
    monkeypatch.setattr(config, "GOAL_RECORD_ENABLED", True)
    monkeypatch.setattr(config, "NIGHTLY_RECAP_ENABLED", True)


@pytest.fixture
def out(monkeypatch):
    monkeypatch.setattr(config, "QUIET_HOURS_FROM_PROFILE_ENABLED", True)      # as in production
    monkeypatch.setattr(config, "HEARTBEAT_STANDING_QUIET_ENABLED", True)
    """The coach's line and the card, recorded instead of sent; the guardrails say go."""
    import heartbeat
    import nightly_recap as nr
    import stat_cards
    box = {"line": "2 of 3 in and wednesday's not over. dinner's the only thing left today.", "cards": [], "why": None}
    monkeypatch.setattr(nr, "write_line", lambda user, p, today_note: box["line"])
    monkeypatch.setattr(stat_cards, "send_stat_card", lambda uid, kind, **kw: box["cards"].append((uid, kind)) or {"mode": "image"})
    monkeypatch.setattr(heartbeat, "guardrail_reason", lambda u, session, now=None: box["why"])
    return box


def _user(db, **over):
    kw = dict(onboarding_step=3, name="Jordan", user_timezone="America/Los_Angeles", preferred_channel="sms",
              sleep_time="00:30", wake_time="08:30", calorie_target=2400, protein_target=140)
    kw.update(over)
    u = make_user(db, **kw)
    u.goal_record = {"destination": "bench 225", "by": "2027-05-14", "month": {"text": "3 a week", "by": "2027-01-03"},
                     "week": {"text": "3 sessions, log dinner 4 days", "by": "2026-12-13", "sessions": 3, "food_days": 4},
                     "status": "active", "focus": ["training"], "history": []}
    db.commit()
    return u


def _meal(db, user, day=DAY, hour=13):
    from models import Meal
    db.add(Meal(user_id=user.id, eaten_at=_at(day, hour), logged_at=_at(day, hour), description="lunch", calories=700, protein_g=40))
    db.commit()


def _texts(db, user, kind="nightly_recap"):
    from models import Message
    db.expire_all()
    return [m.body for m in db.query(Message).filter(Message.user_id == user.id, Message.direction == "out",
                                                     Message.message_type == kind).order_by(Message.id)]


def _run(now):
    import nightly_recap as nr
    return nr.sweep(now=now)


EVENING = _at(DAY, 22, 45)                               # sleep 12:30am → the window is 10pm to 11:30pm


def test_on_by_default_the_line_then_the_card(db, out):
    u = _user(db)
    _meal(db, u)
    assert _run(EVENING) == 1
    lines = _texts(db, u)
    assert len(lines) == 1 and lines[0].startswith(out["line"])
    assert out["cards"] == [(u.id, "progress")]


def test_the_first_one_says_what_it_is_and_how_to_stop_it(db, out):
    import nightly_recap as nr
    u = _user(db)
    _meal(db, u)
    _run(EVENING)
    assert _texts(db, u)[0].endswith(nr.FIRST_NOTE) and "stop the recaps" in nr.FIRST_NOTE
    _meal(db, u, DAY + timedelta(days=1))
    _run(EVENING + timedelta(days=1))
    assert _texts(db, u)[1] == out["line"]               # said once


def test_nothing_on_a_day_nothing_happened(db, out):
    u = _user(db)
    assert _run(EVENING) == 0 and out["cards"] == []
    _meal(db, u, DAY - timedelta(days=1))                # yesterday's lunch is not today
    assert _run(EVENING) == 0


def test_a_text_from_them_or_a_session_counts_as_something_happening(db, out):
    from models import Message, WorkoutSession
    a, b = _user(db), _user(db)
    db.add(Message(user_id=a.id, direction="in", body="rough day", message_type="freeform", created_at=_at(DAY, 15)))
    db.add(WorkoutSession(user_id=b.id, date=_at(DAY, 9), template_key="push", status="done", started_at=_at(DAY, 9), finished_at=_at(DAY, 10)))
    db.commit()
    assert _run(EVENING) == 2


def test_one_a_day(db, out):
    u = _user(db)
    _meal(db, u)
    assert _run(EVENING) == 1 and _run(EVENING + timedelta(minutes=20)) == 0
    assert len(out["cards"]) == 1


@pytest.mark.parametrize("sleep,hour,minute,sends", [
    ("00:30", 21, 0, False), ("00:30", 22, 5, True), ("00:30", 23, 20, True), ("00:30", 23, 40, False), ("00:30", 0, 40, False),
    ("01:30", 22, 10, True), ("01:30", 0, 35, False),      # a 1:30am sleeper still gets it in the evening, not at 12:35am
    ("22:30", 20, 45, True), ("22:30", 22, 10, False),
])
def test_it_goes_in_the_evening_before_they_usually_sleep(db, out, sleep, hour, minute, sends):
    u = _user(db, sleep_time=sleep)
    _meal(db, u)
    now = _at(DAY if hour >= 12 else DAY + timedelta(days=1), hour, minute)
    assert _run(now) == (1 if sends else 0)


def test_with_no_sleep_time_on_file_it_goes_before_their_quiet_hours_start(db, out):
    """Fourteen simulated days, not one recap (2026-12-05): with no sleep time the quiet hours start at 9 pm and the
    window was 9:00 to 10:30 pm. Now it is the ninety minutes before 9."""
    import heartbeat
    u = _user(db, sleep_time=None, wake_time=None)
    _meal(db, u)
    assert heartbeat._in_standing_quiet_hours(u, now=_at(DAY, 21, 15).replace(tzinfo=timezone.utc)) is True
    assert heartbeat._in_standing_quiet_hours(u, now=_at(DAY, 20, 30).replace(tzinfo=timezone.utc)) is False
    assert _run(_at(DAY, 19, 0)) == 0 and _run(_at(DAY, 21, 15)) == 0
    assert _run(_at(DAY, 20, 30)) == 1


def test_a_sleep_time_with_no_wake_time_is_held_to_the_same_rule(db, out):
    """Their quiet hours cannot be worked out from one time, so they start at 9 pm for them too."""
    u = _user(db, sleep_time="23:30", wake_time=None)
    _meal(db, u)
    assert _run(_at(DAY, 22, 0)) == 0 and _run(_at(DAY, 20, 30)) == 1


def test_a_card_with_no_line_is_never_sent(db, out):
    u = _user(db)
    _meal(db, u)
    for bad in (None, "", "   "):
        out["line"] = bad
        assert _run(EVENING) == 0
    assert out["cards"] == [] and _texts(db, u) == []


def test_the_line_is_kept_to_one_short_bubble(db, out):
    u = _user(db)
    _meal(db, u)
    out["line"] = "solid day.\n---\nsecond bubble that should not exist. " + "x" * 400
    _run(EVENING)
    line = _texts(db, u)[0]
    assert "---" not in line and "second bubble" not in line and line.startswith("solid day.")


def test_stop_the_recaps_turns_it_off_and_back_on(db, out):
    import nightly_recap as nr
    u = _user(db)
    _meal(db, u)
    assert nr.handle_text(u.id, "what should i eat tonight") is None
    assert "no more nightly recaps" in nr.handle_text(u.id, "stop the recaps")
    assert _run(EVENING) == 0
    assert nr.handle_text(u.id, "turn the recaps back on") is not None
    assert _run(EVENING) == 1


def test_the_same_quiet_rules_as_any_check_in(db, out):
    u = _user(db)
    _meal(db, u)
    out["why"] = "active_conversation"
    assert _run(EVENING) == 0 and out["cards"] == []


def test_it_fades_when_recaps_go_unanswered(db, out):
    """A session logged on the card each day, never a text back."""
    from models import WorkoutSession
    u = _user(db)
    sent = []
    for i in range(8):
        day = DAY + timedelta(days=i)
        db.add(WorkoutSession(user_id=u.id, date=_at(day, 9), template_key="push", status="done",
                              started_at=_at(day, 9), finished_at=_at(day, 10)))
        db.commit()
        sent.append(_run(_at(day, 22, 45)))
    assert sent[:2] == [1, 1]                            # two unanswered …
    assert sent[2:4] == [0, 1]                           # … then every other day …
    assert sum(sent[4:]) <= 1                            # … then it stops until they text


def test_only_people_with_a_goal_on_file_and_only_when_switched_on(db, out, monkeypatch):
    from models import Meal
    nobody = make_user(db, onboarding_step=3, user_timezone="America/Los_Angeles", sleep_time="00:30")
    db.add(Meal(user_id=nobody.id, eaten_at=_at(DAY, 13), logged_at=_at(DAY, 13), description="lunch", calories=700, protein_g=40))
    db.commit()
    assert _run(EVENING) == 0
    u = _user(db)
    _meal(db, u)
    monkeypatch.setattr(config, "NIGHTLY_RECAP_ENABLED", False)
    assert _run(EVENING) == 0


def test_the_card_is_a_sendable_kind_with_a_page(db):
    import stat_cards
    assert "progress" in stat_cards.KINDS
    u = _user(db)
    state = stat_cards.build_state("progress", u.id, now_utc=EVENING.replace(tzinfo=timezone.utc))
    from app import app
    with app.app_context():
        html = stat_cards.render(state)
    assert "3 sessions, log dinner 4 days" in html and html.count('class="pcell ') == 7


def test_not_on_the_night_they_finished_setup(db, out):
    u = _user(db, onboarding_completed_at=_at(DAY, 21, 35))
    _meal(db, u)
    assert _run(EVENING) == 0
    _meal(db, u, DAY + timedelta(days=1))
    assert _run(EVENING + timedelta(days=1)) == 1


def test_the_first_note_is_its_own_sentence(db, out):
    """Simulated 2026-12-05: "…that's the whole target this is your nightly recap btw"."""
    import nightly_recap as nr
    out["line"] = "Tomorrow just text me when the sandwich goes down, that's the whole target"
    u = _user(db)
    _meal(db, u)
    _run(EVENING)
    assert _texts(db, u)[0] == out["line"] + ". " + nr.FIRST_NOTE


def test_someone_who_asked_for_fewer_texts_is_not_sent_it(db, out):
    """Simulated 2026-12-05: "ok this is way too many texts" → "I'll back off", and the next evening a recap line
    and its card. Fewer texts means the evening check-in stops, and this is one."""
    import nightly_recap as nr
    from models import User
    u = _user(db, checkin_level="less")
    _meal(db, u)
    assert _run(EVENING) == 0 and _texts(db, u) == [] and out["cards"] == []
    db.expire_all()
    assert nr.due(db, db.get(User, u.id), EVENING) == (False, "fewer_texts")


def test_unless_they_asked_for_the_recap_by_name(db, out):
    import nightly_recap as nr
    u = _user(db, checkin_level="less")
    _meal(db, u)
    assert nr.handle_text(u.id, "recaps back on") is not None
    assert _run(EVENING) == 1


def test_back_at_the_normal_level_it_returns(db, out):
    from models import User
    u = _user(db, checkin_level="less")
    _meal(db, u)
    assert _run(EVENING) == 0
    db.get(User, u.id).checkin_level = "normal"
    db.commit()
    assert _run(EVENING) == 1

