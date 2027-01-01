"""From reading every thread on 2026-12-19/20: the coach was careful with what it had and was handed the wrong or half
the facts. Each section is one of them: the plan read as what was done, a food log with no days on it, a verb list
deciding what a promise is, a meal time stored as a bedtime, term hours in a break, a finished card counted twice, a
week's lean nobody mentioned, a blank card that came out as a pull day, and which text they were replying to.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

import config
from tests.factories import make_user, TEMPLATE_ANCHORS

TZ = ZoneInfo("America/Los_Angeles")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ── 1. what they lifted, not what was planned ────────────────────────────────

def _card(db, u, sets, key="push", status="active"):
    """sets: [(exercise, planned (w, r), done (w, r) or None)]"""
    from models import SetLog, WorkoutSession
    ws = WorkoutSession(user_id=u.id, date=_now(), template_key=key, status=status, started_at=_now(),
                        finished_at=_now() if status == "done" else None, closed_via="card" if status == "done" else None)
    db.add(ws)
    db.flush()
    for i, (ex, (pw, pr), did) in enumerate(sets):
        db.add(SetLog(session_id=ws.id, exercise=ex, exercise_label=ex.replace("_", " "), set_index=i, planned_weight=pw,
                      planned_reps=pr, done=bool(did), actual_weight=did[0] if did else None,
                      actual_reps=did[1] if did else None, done_at=_now() if did else None))
    db.commit()
    return ws


PRESS = [("overhead_press", (45, 8), d) for d in ((35, 15), (35, 10), (45, 7), (45, 6))]


def test_the_open_card_shows_the_sets_they_did_with_their_numbers(db):
    from workouts.session_ops import active_session_brief
    u = make_user(db)
    _card(db, u, PRESS + [("lateral_raise", (15, 12), (15, 12)), ("lateral_raise", (15, 12), None), ("dips", (0, 10), None)])
    block = active_session_brief(u)
    assert "overhead press DID 35×15, 35×10, 45×7, 45×6;" in block
    assert "lateral raise DID 15×12 (still planned: 1×12 @ 15)" in block and "dips 1×10" in block
    assert "4×8" not in block and "never the plan's" in block


def test_a_card_that_just_closed_says_what_was_on_it(db):
    from workouts.session_ops import recent_close_brief
    u = make_user(db)
    _card(db, u, PRESS, status="done")
    assert "4 sets logged (overhead press DID 35×15, 35×10, 45×7, 45×6)" in recent_close_brief(u)


# ── 2. the log has days on it ────────────────────────────────────────────────

def _meal(db, u, desc, at, cal=500, pro=20):
    from models import Meal
    m = Meal(user_id=u.id, description=desc, calories=cal, protein_g=pro, eaten_at=at, logged_at=at, source="text")
    db.add(m)
    db.commit()
    return m


def test_every_row_sits_under_its_day_and_an_older_one_can_be_found(db):
    from agent_tools import handle_manage_log
    from timefmt import local_day_bounds
    u = make_user(db)
    start, _ = local_day_bounds(u)
    pasta = _meal(db, u, "pasta", start - timedelta(days=4) + timedelta(hours=1, minutes=5), 600, 20)
    for d in range(4):
        for i in range(6):
            _meal(db, u, f"snack {d}-{i}", start - timedelta(days=d) + timedelta(hours=9, minutes=i), 100, 5)
    out = handle_manage_log(u.id, {"action": "list"})
    lines = out.splitlines()
    row = next(i for i, line in enumerate(lines) if f"meal [id {pasta.id}] pasta — 600cal/20g" in line)
    head = next(line for line in reversed(lines[:row]) if not line.startswith("  "))
    day = (start - timedelta(days=4)).replace(tzinfo=timezone.utc).astimezone(TZ).strftime("%a %b %-d")
    assert head == f"{day}: 600 cal / 20g" and lines[row].endswith("1:05am")
    assert any(line.startswith("TODAY, ") and "600 cal / 30g" in line for line in lines)


def test_the_days_are_theirs_when_their_day_rolls_late(db):
    """Someone whose bedtime is 1am: a 1:05am snack belongs to the day before, here as in every total."""
    from agent_tools import handle_manage_log
    from timefmt import local_day_bounds, day_reset_hour
    u = make_user(db, sleep_time="01:00")
    assert day_reset_hour(u) == 2
    start, _ = local_day_bounds(u)
    _meal(db, u, "lunch", start - timedelta(days=2) + timedelta(hours=10), 700, 30)
    _meal(db, u, "late pasta", start - timedelta(days=1) - timedelta(minutes=55), 600, 20)
    out = handle_manage_log(u.id, {"action": "list"})
    day = (start - timedelta(days=2)).replace(tzinfo=timezone.utc).astimezone(TZ).strftime("%a %b %-d")
    assert f"{day}: 1,300 cal / 50g" in out


# ── 3. a promise is a statement, whatever its verb ───────────────────────────

@pytest.mark.parametrize("text,quote", [
    ("I'll sort that out.", "I'll sort that out"),
    ("Makes sense. I'll dig up the hours tonight. Anything else you want me to grab?", "I'll dig up the hours tonight"),
    ("Will have the numbers for you by Friday", "Will have the numbers for you by Friday"),
])
def test_a_promise_in_any_words_can_be_written_down(text, quote):
    import lookback
    assert lookback._is_question(text, quote) is False


@pytest.mark.parametrize("text,quote", [
    ("how was the alumni house thing", "how was the alumni house thing"),
    ("Nice work. Want me to check in on Monday?", "Want me to check in on Monday"),
    ("I'll be around. Did you eat yet?", "did you eat yet"),
])
def test_a_question_is_still_not_one(text, quote):
    import lookback
    assert lookback._is_question(text, quote) is True


# ── 4. the profile takes only what they said about themselves ────────────────

MOVE_IT = "No the pasta at 1am was technically still Tuesday. Can you move it so it counts for Tuesday"


def _facts(*facts):
    import json
    return json.dumps({"facts": list(facts)}) + "\n\nI left the rest out: {nothing else was stated}."


def test_a_time_said_about_a_meal_is_not_their_bedtime(db, anthropic_stub):
    from app import extract_and_store_decisions
    from models import User
    u = make_user(db, sleep_time=None, wake_time=None)
    anthropic_stub.reply_with(lambda kw: _facts(
        {"field": "sleep_time", "value": "01:00", "said": "the pasta at 1am", "holds": "once"},
        {"field": "wake_time", "value": "09:00", "said": "i get up at 9", "holds": "usually"},           # never said
        {"field": "training_days", "value": "tue", "said": "counts for Tuesday", "holds": "usually"}))   # not a field
    extract_and_store_decisions(u.id, MOVE_IT, "Moved it.")
    db.expire_all()
    row = db.get(User, u.id)
    assert row.sleep_time is None and row.wake_time is None


def test_what_they_say_is_usual_is_kept_and_only_empty_fields_are_asked_about(db, anthropic_stub):
    from app import extract_and_store_decisions
    from models import Message, User
    u = make_user(db, sleep_time=None, wake_time="07:00", height_ft=5, height_in=0, age=20)
    db.add(Message(user_id=u.id, direction="out", body="What time do you usually go to sleep?", channel="imessage"))
    db.commit()
    db.add(Message(user_id=u.id, direction="in", body="around 1 honestly", channel="imessage"))
    db.commit()
    seen = []
    anthropic_stub.reply_with(lambda kw: (seen.append(kw["messages"][0]["content"]), _facts(
        {"field": "sleep_time", "value": "1:00", "said": "around 1", "holds": "usually"},
        {"field": "wake_time", "value": "10:00", "said": "around 1", "holds": "usually"},
        {"field": "height_in", "value": 6, "said": "around 1", "holds": "usually"}))[1])
    extract_and_store_decisions(u.id, "around 1 honestly", "Got it.")
    db.expire_all()
    row = db.get(User, u.id)
    assert (row.sleep_time, row.wake_time, row.height_in) == ("01:00", "07:00", 0)
    assert "What time do you usually go to sleep?" in seen[0]
    assert "- sleep_time:" in seen[0] and "- wake_time:" not in seen[0] and "- height_in:" not in seen[0]


# ── 5. the gym's hours, as the room shows them ───────────────────────────────

SAT, SUN, MON = date(2026, 12, 19), date(2026, 12, 20), date(2026, 12, 21)


@pytest.fixture
def meter(db, monkeypatch):
    """fill(day, from, to, used=(a, b)): one reading every 5 minutes, people in the room between a and b."""
    from integrations import rsf
    from models import GymOccupancy
    monkeypatch.setitem(rsf._state, "hours", dict(rsf.DEFAULT_HOURS))
    monkeypatch.setitem(rsf._state, "posted", {})
    monkeypatch.setitem(rsf._state, "meter", None)

    def fill(day, start, end, used=None):
        t, stop = datetime(day.year, day.month, day.day, start, 3, tzinfo=TZ), datetime(day.year, day.month, day.day, tzinfo=TZ) + timedelta(hours=end)
        while t < stop:
            h = t.hour + t.minute / 60
            db.add(GymOccupancy(facility=rsf.FACILITY, ts=t.astimezone(timezone.utc).replace(tzinfo=None),
                                pct=40 if used and used[0] <= h < used[1] else 0))
            t += timedelta(minutes=5)
        db.commit()
    return fill


def _at(day, h, m=0):
    return datetime(day.year, day.month, day.day, h, m, tzinfo=TZ)


def test_a_short_day_carries_to_the_next_ones_and_a_normal_day_ends_it(meter):
    from integrations import rsf
    meter(date(2026, 12, 18), 7, 23, used=(7, 23))
    meter(SAT, 8, 18, used=(10.05, 16))
    rsf.read_meter(_at(SUN, 7))
    assert rsf.hours_on(SUN) == (10, 16) and rsf.hours_on(MON) == (10, 16) and rsf.hours_source(SUN) == "meter"
    assert rsf.hours_on(date(2026, 12, 28)) == (7, 23)              # next week is not this week
    assert not rsf.is_open(_at(SUN, 9)) and rsf.is_open(_at(SUN, 11)) and not rsf.is_open(_at(SUN, 17))
    assert rsf.fit_session_start(_at(SUN, 18), 90) == _at(SUN, 14, 30)
    assert rsf.open_by_the_book(_at(SUN, 17))                        # still read, so a change back is seen
    # Monday the doors open at 7 again: the room fills outside the learned hours, so they are dropped that minute.
    meter(MON, 7, 8, used=(7, 23))
    rsf.read_meter(_at(MON, 8))
    assert rsf.hours_on(MON) == (7, 23) and rsf.is_open(_at(MON, 8))


def test_a_half_day_before_a_break_is_not_the_break(meter):
    """Thanksgiving week, as recorded: 7 to 4 on the Wednesday, 10 to 4 on the Friday."""
    from integrations import rsf
    meter(date(2026, 11, 25), 7, 23, used=(7, 16))
    assert rsf.read_meter(_at(date(2026, 11, 27), 7))["short"] == (7, 16)
    meter(date(2026, 11, 27), 7, 23, used=(10, 16))
    assert rsf.read_meter(_at(date(2026, 11, 28), 9))["short"] == (10, 16)


def test_regular_days_change_nothing(meter):
    """Term time, as recorded: in use within minutes of opening, empty for the last quarter of an hour."""
    from integrations import rsf
    meter(date(2026, 12, 11), 7, 23, used=(7.1, 22.6))
    meter(date(2026, 12, 12), 8, 18, used=(8.1, 17.9))
    m = rsf.read_meter(_at(date(2026, 12, 13), 9))
    assert m["short"] is None and rsf.hours_on(date(2026, 12, 13)) == (8, 23)


def test_a_day_the_meter_was_down_teaches_nothing(meter):
    from integrations import rsf
    meter(SAT, 8, 13, used=(10, 16))                                 # the readings stop at 1pm
    assert rsf.read_meter(_at(SUN, 9))["short"] is None


def test_with_the_meter_down_what_it_last_showed_runs_out(meter):
    """Sunday ran 10 to 4, then no readings at all. That is good for three days, not for the seven it is still on file."""
    import gym_beats
    from integrations import rsf
    meter(SUN, 8, 23, used=(10, 16))
    told = {}
    for d in (21, 22, 23, 26, 28):
        day = date(2026, 12, d)
        rsf.read_meter(_at(day, 12))
        told[d] = rsf.hours_on(day)
    assert told == {21: (10, 16), 22: (10, 16), 23: (10, 16), 26: (8, 18), 28: (7, 23)}
    rsf.read_meter(_at(date(2026, 12, 28), 12))
    line = gym_beats.rsf_hours_line(SimpleNamespace(id=1, which_gym="rsf"), _at(date(2026, 12, 28), 12))
    assert "not confirmed for today" in line and "looks closed" not in line


def test_the_days_the_gym_is_shut_anyway_do_not_use_up_what_was_learned(meter):
    from integrations import rsf
    wed = date(2026, 12, 23)
    meter(wed, 7, 23, used=(10, 16))
    rsf.read_meter(_at(date(2026, 12, 26), 9))                       # the 24th and 25th are never read
    assert rsf.hours_on(date(2026, 12, 26)) == (10, 16) and rsf.hours_on(date(2026, 12, 28)) == (10, 16)
    assert rsf.hours_on(date(2026, 12, 29)) == (7, 23)


def test_an_empty_room_is_said_as_what_it_looks_like_and_they_outrank_the_counter(meter):
    import gym_beats
    from integrations import rsf
    tue = date(2026, 12, 8)
    meter(tue, 7, 14, used=(7, 13))
    rsf.read_meter(_at(tue, 13, 58))
    line = gym_beats.rsf_hours_line(SimpleNamespace(id=1, which_gym="rsf"), _at(tue, 13, 58))
    assert "looks closed right now" in line and "they're right" in line and ", closed right now" not in line


def test_an_empty_room_for_most_of_an_hour_is_a_closed_gym(meter):
    from integrations import rsf
    import stat_cards
    meter(SAT, 8, 17, used=(10, 16))
    rsf.read_meter(_at(SAT, 16, 20))
    assert rsf.is_open(_at(SAT, 16, 20))                             # quiet for a moment proves nothing
    rsf.read_meter(_at(SAT, 16, 58))
    assert not rsf.is_open(_at(SAT, 16, 58))
    assert stat_cards.rsf_state(now_utc=_at(SAT, 16, 58).astimezone(timezone.utc))["available"] is False


def test_the_coach_is_told_where_the_hours_come_from(meter):
    import gym_beats
    from integrations import rsf
    meter(SAT, 8, 18, used=(10, 16))
    rsf.read_meter(_at(SUN, 11))
    u = SimpleNamespace(id=1, which_gym="rsf")
    line = gym_beats.rsf_hours_line(u, _at(SUN, 11))
    assert "today (sun): 10am–4pm, closes in 5h 00m; tomorrow (mon): 10am–4pm" in line
    assert "not posted hours" in line and "on Sat" in line and "regular-semester" not in line


# ── 6. the week counts a session once and says which way it leans ────────────

def test_a_finished_card_is_one_session(db):
    import week_review
    from models import Workout
    u = make_user(db)
    ws = _card(db, u, PRESS, status="done")
    db.add(Workout(user_id=u.id, workout_type="push", completed=True, date=_now(), user_notes=f"card session #{ws.id}"))
    db.add(Workout(user_id=u.id, workout_type="run", completed=True, date=_now()))
    db.commit()
    assert sorted(week_review.facts(u, db)["training"]) == ["push", "run"]


def _days(*cals):
    return [{"label": "x", "items": 3, "calories": c, "protein": p, "logged": c >= 300} for c, p in cals]


def test_the_lean_is_a_fact_in_both_directions():
    import week_review
    u = SimpleNamespace(id=1, calorie_target=1500, protein_target=100)
    low = week_review.against_targets(_days((1000, 98), (1050, 101), (900, 95), (1100, 104), (0, 0)), u)
    assert "over the 4 days with food logged" in low
    assert "calories averaged 1,012 of 1,500 (under on 4)" in low and "protein averaged 100g of 100g (on it every day)" in low
    high = week_review.against_targets(_days((3200, 140), (3300, 60), (1500, 100)), u)
    assert "calories averaged 2,667 of 1,500 (over on 2)" in high and "(under on 1, over on 1)" in high
    assert week_review.against_targets(_days((900, 40), (950, 41)), u) is None                      # two days is not a week
    assert week_review.against_targets(_days(*[(900, 40)] * 5), SimpleNamespace(id=1, calorie_target=None, protein_target=None)) is None


# ── 7. blank cards, and a lift under the name they gave it ───────────────────

@pytest.fixture
def cards_go_out(monkeypatch):
    import sms
    from workouts import card, start
    texts, sent = [], []
    monkeypatch.setattr(start, "_resolve_channel", lambda uid: "imessage")
    monkeypatch.setattr(start, "send_sms", lambda phone, body, **k: texts.append(body))
    monkeypatch.setattr(card, "send_workout_card", lambda sid, **k: sent.append(sid))
    monkeypatch.setattr("workouts.card_setup.send_extension_intro_if_due", lambda *a, **k: None)
    monkeypatch.setattr("workouts.card_setup.send_breakdown_if_due", lambda *a, **k: None)
    return SimpleNamespace(texts=texts, sent=sent)


LIFTER = dict(current_split="ppl", preferred_channel="imessage", weight_lbs=139, lift_anchors=TEMPLATE_ANCHORS)


def test_an_empty_list_is_a_blank_card_for_the_day_they_named(db, cards_go_out):
    from agent_tools import handle_start_workout_session
    from card_page import add_exercise, build_state
    from models import SetLog, User, WorkoutSession
    from workouts.card import card_layout
    from workouts.session_ops import active_session_brief
    u = make_user(db, **LIFTER)
    out = handle_start_workout_session(u.id, {"template_key": "upper", "exercises": []})
    assert out.startswith("ok: a BLANK upper card") and "[silent]" in out
    ws = db.query(WorkoutSession).filter_by(user_id=u.id).one()
    assert ws.template_key == "upper" and db.query(SetLog).filter_by(session_id=ws.id).count() == 0
    assert cards_go_out.sent == [ws.id] and "blank" in cards_go_out.texts[0]
    assert card_layout(build_state(db, ws))["subcaption"] == "tap to start"
    assert "The card is blank" in active_session_brief(db.get(User, u.id))
    assert add_exercise(db, ws, "bench", 3, 135, 5)["ok"]


def test_no_list_is_still_their_usual_day_and_a_first_card_can_be_blank(db, cards_go_out):
    from workouts.start import start_workout_session
    u = make_user(db, **LIFTER)
    assert start_workout_session(u.id, "push")["sets"] > 0
    new = make_user(db, **dict(LIFTER, lift_anchors=None, experience="advanced"))
    r = start_workout_session(new.id, "push", one_off=[])
    assert r["blank"] and r["sets"] == 0


# 2026-12-30 (workouts/exercise_names.py): the card always shows their words, and a name links to a library lift only
# when it IS that lift; "seated dumbbell shoulder press" and "dumbbell bench" are their own exercises now.
@pytest.mark.parametrize("name,slug,label", [
    ("seated dumbbell shoulder press", "seated_dumbbell_shoulder_press", "seated dumbbell shoulder press"),
    ("shoulder press", "shoulder_press", "shoulder press"),
    ("ohp", "overhead_press", "ohp"),
    ("dumbbell bench", "dumbbell_bench", "dumbbell bench"),
    ("incline dumbbell press", "incline_db_press", "incline dumbbell press"),
])
def test_a_lift_keeps_the_name_that_says_which_one_it_is(name, slug, label):
    from card_page import resolve_exercise_name
    from workouts.start import one_off_templates
    assert resolve_exercise_name(name, set()) == (slug, label)
    t = one_off_templates([{"name": name}])[0]
    assert (t.slug, t.label) == (slug, label)


# ── 8. which text they were answering ────────────────────────────────────────

def test_the_coach_sees_which_text_a_reply_was_to_and_their_words_stay_theirs(db):
    from agent_loop import build_loop_context
    from models import Message
    from sms import log_incoming
    u = make_user(db, name="Sam", preferred_channel="imessage")
    for i, body in enumerate(["Chicken bowl or the salmon?", "Text STOP to end these.", "How's the knee?"]):
        db.add(Message(user_id=u.id, direction="out", body=body, channel="imessage", provider_sid=f"ours-{i}"))
        db.commit()
    log_incoming(u.id, "the first", channel="imessage", provider_sid="in-1", reply_to_sid="ours-0")
    log_incoming(u.id, "better", channel="imessage", provider_sid="in-2", reply_to_sid="gone")
    db.add(Message(user_id=u.id, direction="out", body="Good.", channel="imessage", provider_sid="ours-9"))
    db.commit()
    log_incoming(u.id, "ty", channel="imessage", provider_sid="in-3", reply_to_sid="ours-9")   # the one right above
    ctx = build_loop_context(u, db)
    row = db.query(Message).filter_by(provider_sid="in-1").one()
    assert row.body == "the first"
    assert f'Sam [m{row.id}] (replying to your "Chicken bowl or the salmon?"): the first' in ctx
    assert ctx.count("(replying to") == 1


def test_the_door_passes_the_reply_target_through(db, monkeypatch):
    import app
    monkeypatch.setattr(config, "INTERNAL_SHARED_SECRET", "s")
    u = make_user(db, preferred_channel="imessage")
    got = {}
    monkeypatch.setattr(app, "_process_inbound", lambda *a, **k: got.update(k))
    r = app.app.test_client().post("/internal/inbound", headers={"X-Internal-Secret": "s"},
                                   json={"phone": u.phone, "text": "this one", "provider_message_id": "x1", "reply_to": "ours-3"})
    assert r.status_code == 200 and got["reply_to_sid"] == "ours-3"
