"""The automatic nightly recap in the labelled layout (NIGHTLY_RECAP_LAYOUT_ENABLED).

Founder, 2026-12-09, on the recap demos: one text of short labelled sections, bold capitals, bullets, specific
numbers ("i like the v4 with specific numbers"). That shipped for a recap the coach gives when asked. The
automatic nightly text stayed one line; on 12-10 he asked "did we ever finish the recap and summary work".

  - with the switch (and the day's facts) on, the nightly text is the laid-out recap, then the same week card
  - what comes back that is not a labelled recap, or is a wall of text, falls back to the one line
  - the first-time note sits on its own line under it
  - switch off: exactly the one line, as before
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

import config
from tests.factories import make_user

TZ = ZoneInfo("America/Los_Angeles")
DAY = date(2026, 12, 9)
RAW = ("food: shake at lunch · steak bowl at dinner · protein came up 25g short · 1,540 of 2,400 cal · 115 of 140g protein\n"
       "training: lower 38 min · incline walk 60 min\n"
       "also: weighed 117.5 lb (−0.5 lb since Sun)\n"
       "tomorrow: eat lunch before 1")


def _at(hour, minute=0) -> datetime:
    return datetime(DAY.year, DAY.month, DAY.day, hour, minute, tzinfo=TZ).astimezone(timezone.utc).replace(tzinfo=None)


EVENING = _at(22, 45)


@pytest.fixture
def out(monkeypatch):
    import heartbeat
    import nightly_recap as nr
    import stat_cards
    for f in ("GOAL_RECORD_ENABLED", "NIGHTLY_RECAP_ENABLED", "DAY_RECAP_ENABLED", "NIGHTLY_RECAP_LAYOUT_ENABLED",
              "QUIET_HOURS_FROM_PROFILE_ENABLED", "HEARTBEAT_STANDING_QUIET_ENABLED"):
        monkeypatch.setattr(config, f, True)
    box = {"raw": RAW, "line": "dinner's the only thing left today.", "cards": [], "asked": [], "line_calls": 0}

    def write_recap(user, progress, today_note):
        box["asked"].append(today_note)
        return box["raw"]

    def write_line(user, progress, today_note):
        box["line_calls"] += 1
        return box["line"]
    monkeypatch.setattr(nr, "write_recap", write_recap)
    monkeypatch.setattr(nr, "write_line", write_line)
    monkeypatch.setattr(stat_cards, "send_stat_card", lambda uid, kind, **kw: box["cards"].append((uid, kind)) or {"mode": "image"})
    monkeypatch.setattr(heartbeat, "guardrail_reason", lambda u, session, now=None: None)
    return box


def _user(db, intro_seen=True):
    from models import Meal
    u = make_user(db, onboarding_step=3, name="Jordan", user_timezone="America/Los_Angeles", preferred_channel="sms",
                  sleep_time="00:30", wake_time="08:30", calorie_target=2400, protein_target=140)
    u.goal_record = {"destination": "bench 225", "by": "2027-05-14", "month": {"text": "3 a week", "by": "2027-01-03"},
                     "week": {"text": "3 sessions, log dinner 4 days", "by": "2026-12-13", "sessions": 3, "food_days": 4},
                     "status": "active", "focus": ["training"], "history": []}
    if intro_seen:
        u.features_introduced = {**(u.features_introduced or {}), "nightly_recap_intro": True}
    db.add(Meal(user_id=u.id, eaten_at=_at(13), logged_at=_at(13), description="steak bowl", calories=700, protein_g=40))
    db.commit()
    return u


def _n(text: str) -> str:
    """The test person is on SMS, where a bullet and a typographic minus go out as '-' (sms_encoding.py)."""
    return text.replace("•", "-").replace("−", "-")


def _texts(db, user):
    from models import Message
    db.expire_all()
    return [m.body for m in db.query(Message).filter(Message.user_id == user.id, Message.direction == "out",
                                                     Message.message_type == "nightly_recap").order_by(Message.id)]


def test_the_nightly_text_is_the_labelled_recap_then_the_week_card(db, out):
    import nightly_recap as nr
    from workouts.summary_card import bold
    u = _user(db)
    assert nr.sweep(now=EVENING) == 1
    (text,) = _texts(db, u)                                                    # ONE text
    heads = [bold(x) for x in ("FOOD", "TRAINING", "ALSO", "TOMORROW")]
    assert [l for l in text.split("\n") if l in heads] == heads                # each label bold, on its own line, in order
    assert "- steak bowl at dinner" in text and "- 1,540 of 2,400 cal" in text and "- 115 of 140g protein" in text
    assert "- lower 38 min" in text and "- weighed 117.5 lb (-0.5 lb since Sun)" in _n(text)  # the specific numbers stay
    assert _n(nr.shape_recap(RAW)) == _n(text) and "• steak bowl at dinner" in nr.shape_recap(RAW)   # bullets on iMessage
    assert f"\n\n{bold('TRAINING')}\n" in text                                 # a blank line between sections
    assert out["cards"] == [(u.id, "progress")]                               # the same week card follows
    assert out["line_calls"] == 0                                             # no second model call
    assert "FOOD" in out["asked"][0] and "steak bowl" in out["asked"][0]       # it was handed the day's facts


def test_the_first_one_carries_the_note_on_its_own_line(db, out):
    import nightly_recap as nr
    u = _user(db, intro_seen=False)
    nr.sweep(now=EVENING)
    (text,) = _texts(db, u)
    assert text.lower().rstrip().endswith("if u don't want it") or text.lower().rstrip().endswith("if you don't want it")
    body, _, note = text.rpartition("\n\n")
    assert "recap" in note.lower() and "- eat lunch before 1" in body


@pytest.mark.parametrize("raw", [
    "Solid day. You logged lunch and trained, and dinner is the only thing left.",        # prose, no labels
    "food: steak bowl at dinner",                                                         # one section is not a recap
    None, "",
    "food: " + " · ".join(["a very long item about the meal they ate"] * 30) + "\ntraining: lower",   # a wall of text
])
def test_anything_that_is_not_a_short_labelled_recap_falls_back_to_the_one_line(db, out, raw):
    import nightly_recap as nr
    out["raw"] = raw
    u = _user(db)
    assert nr.sweep(now=EVENING) == 1
    assert _texts(db, u) == [out["line"]] and out["line_calls"] == 1
    assert out["cards"] == [(u.id, "progress")]


def test_a_green_bubble_phone_gets_a_tighter_length_limit(db, out):
    """Bold capitals send at 67 characters a segment and carriers refuse past about ten: 560 keeps it to nine."""
    import nightly_recap as nr
    long_ok_on_imessage = ("food: " + " · ".join(f"meal number {i} with some detail" for i in range(17))
                           + "\ntraining: lower 38 min · incline walk 60 min\ntomorrow: eat lunch before 1")
    laid = nr.shape_recap(long_ok_on_imessage)
    assert laid is not None and nr.RECAP_MAX_CHARS_SMS < len(laid) <= nr.RECAP_MAX_CHARS
    assert nr.shape_recap(long_ok_on_imessage, max_chars=nr.RECAP_MAX_CHARS_SMS) is None
    out["raw"] = long_ok_on_imessage
    u = _user(db)                                                              # on SMS
    nr.sweep(now=EVENING)
    assert _texts(db, u) == [out["line"]]                                      # the one line went instead


def test_switch_off_or_day_facts_off_sends_the_one_line_as_before(db, out, monkeypatch):
    import nightly_recap as nr
    monkeypatch.setattr(config, "NIGHTLY_RECAP_LAYOUT_ENABLED", False)
    u = _user(db)
    nr.sweep(now=EVENING)
    assert _texts(db, u) == [out["line"]] and out["asked"] == []
    monkeypatch.setattr(config, "NIGHTLY_RECAP_LAYOUT_ENABLED", True)
    monkeypatch.setattr(config, "DAY_RECAP_ENABLED", False)
    assert nr.layout_enabled() is False


def test_the_layout_survives_plain_voice_and_a_stray_separator():
    import nightly_recap as nr
    import plain_voice
    text = nr.shape_recap(RAW.replace("\ntraining", "\n---\ntraining") + "\ndid the barre class happen?")
    assert "---" not in text and text.count("\n\n") == 4
    plained = plain_voice.plainify(text)
    assert plained.split("\n")[:6] == text.split("\n")[:6]                     # labels and bullets untouched
    assert plained.rstrip().endswith("id the barre class happen?")


def test_the_instructions_put_the_days_totals_in_the_text_only_when_no_day_card_follows():
    import day_recap
    assert "close the food line with the day's totals" in day_recap.how_text(totals="text")
    assert "send_stat_card" in day_recap.how_text(totals="card") and "close the food line" not in day_recap.how_text(totals="card")
    assert "send_stat_card" not in day_recap.how_text(totals="none")


def test_the_recap_writer_is_told_what_tomorrow_is_in_their_program(db, anthropic_stub, monkeypatch):
    """Production 2026-12-17 (user 103): push / pull / legs on Mon / Wed / Fri, legs done on Tuesday. The 8:04pm recap
    said "TOMORROW: legs at the gym" (Friday is the legs slot); three minutes later a check-in sent "Correction:
    tomorrow is push, not legs." The writer was never told what the program has next; now it is, with the cycle
    already rolled past the day done out of order."""
    import nightly_recap as nr
    from agent_tools import handle_log_workout
    from models import User, get_session
    u = make_user(db, confirmed_training_split="ppl", confirmed_training_days="mon,wed,fri", workout_days="mon,wed,fri",
                  workout_time="08:00", user_timezone="America/Los_Angeles")
    assert handle_log_workout(u.id, {"split_day": "legs", "already_done": True, "date": "2026-12-15",
                                     "exercises": [{"name": "leg press", "sets": 3, "reps": 10}]}).startswith("ok")
    s = get_session()
    try:
        user = s.get(User, u.id)
        thursday_night = datetime(2026, 12, 17, 20, 4, tzinfo=TZ).astimezone(timezone.utc)
        fact = nr.tomorrow_training(user, now=thursday_night)
        assert fact.startswith("Tomorrow in their program") and "(fri): push day" in fact, fact
        assert "next:" not in fact
        seen = []
        anthropic_stub.reply_with(lambda kw: (seen.append(kw["messages"][-1]["content"]), RAW)[1])
        monkeypatch.setattr(nr, "tomorrow_training", lambda user, now=None: fact)
        import week_progress
        progress = week_progress.progress(user, s, now=thursday_night.replace(tzinfo=None))
        nr.write_recap(user, progress, "food logged (1,295 cal, 90g protein in all)")
        assert fact in str(seen[0]), "the fact is in what the writer reads"
    finally:
        s.close()


def test_no_program_fact_for_someone_who_left_training_out(db, monkeypatch):
    import goals
    import nightly_recap as nr
    from models import User, get_session
    u = make_user(db, confirmed_training_split="ppl", confirmed_training_days="mon,wed,fri", workout_days="mon,wed,fri")
    monkeypatch.setattr(goals, "trains_now", lambda user: False)        # training is not part of what they are doing
    s = get_session()
    try:
        assert nr.tomorrow_training(s.get(User, u.id)) == ""
    finally:
        s.close()
