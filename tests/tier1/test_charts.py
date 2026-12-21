"""send_chart (charts.py): the coach picks what to show and over how long, code reads every number from the log.

Production 2026-12-20: someone asked for a chart of their days against their targets and got every number in one dense
paragraph, because the coach had nothing to draw with."""

import io
import re
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

import charts
from models import Meal, Message, SetLog, WearableDay, WeightLog, WorkoutSession
from tests._fake_anthropic import ToolUse
from tests.factories import make_user

NOW = datetime(2026, 12, 20, 22, 0)              # Sunday 2pm Pacific


def _meal(db, user, days_ago, calories, protein=30, hours=0):
    db.add(Meal(user_id=user.id, description="food", calories=calories, protein_g=protein, carbs_g=10, fat_g=5,
                eaten_at=NOW - timedelta(days=days_ago, hours=hours)))


@pytest.fixture
def person(db):
    u = make_user(db, calorie_target=2000, protein_target=130)
    for ago, cal, pro in ((6, 1500, 80), (5, 1990, 125), (3, 2600, 200), (0, 400, 20)):
        _meal(db, u, ago, cal, pro)
    _meal(db, u, 5, 10, 5, hours=1)
    db.commit()
    return u


@pytest.fixture
def turn(monkeypatch):
    import sms
    from agent_tools import begin_turn, pop_turn_state
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: "imessage")
    started = []

    def _start(uid):
        begin_turn(uid)
        started.append(uid)
    yield _start
    for uid in started:
        pop_turn_state(uid)


def test_every_number_is_the_logs_and_an_empty_day_is_empty_not_zero(person):
    c = charts.build(person.id, ["calories", "protein"], days=14, now=NOW)
    cal, pro = c["series"]
    assert [d.day for d in c["days"]] == [14, 15, 16, 17, 18, 19, 20]            # from the first day with food
    assert cal["values"] == [1500, 2000, None, 2600, None, None, 400]
    assert pro["values"] == [80, 130, None, 200, None, None, 20]
    said = charts.describe(c)
    assert "Tue 12/15 2,000" in said and "Sun 12/20 400 so far" in said
    assert "3 days with nothing logged" in said and " 0," not in said


def test_a_late_night_meal_belongs_to_the_day_before(db):
    u = make_user(db)
    db.add(Meal(user_id=u.id, description="late", calories=600, protein_g=1, eaten_at=datetime(2026, 12, 19, 7, 30)))   # 11:30pm Fri
    db.add(Meal(user_id=u.id, description="noon", calories=500, protein_g=1, eaten_at=datetime(2026, 12, 19, 20, 0)))   # noon Sat
    db.commit()
    c = charts.build(u.id, "calories", now=NOW)
    assert dict(zip([d.day for d in c["days"]], c["series"][0]["values"])) == {18: 600, 19: 500, 20: None}


def test_over_is_off_target_for_calories_and_fine_for_protein(person):
    cal, pro = charts.build(person.id, ["calories", "protein"], now=NOW)["series"]
    assert [charts.standing(v, cal) for v in (1500, 1850, 2600, None)] == ["under", "on", "over", None]
    assert [charts.standing(v, pro) for v in (80, 125, 200)] == ["under", "on", "on"]


def test_the_view_follows_the_question_and_the_shape_of_the_numbers(db, person):
    assert charts.build(person.id, ["calories"], now=NOW)["view"] == "bars"                 # days against a target
    assert charts.build(person.id, ["carbs"], now=NOW)["view"] == "line"                    # nothing to be against
    assert charts.build(person.id, ["calories"], view="line", now=NOW)["view"] == "line"    # they said which they like
    _meal(db, person, 25, 1800)
    db.commit()
    assert charts.build(person.id, ["calories"], days=30, view="bars", now=NOW)["view"] == "line"   # 26 rows is no chart


def test_targets_not_shared_with_them_yet_stay_off_the_picture(person, monkeypatch):
    import day_one
    monkeypatch.setattr(day_one, "is_open", lambda user: True)
    c = charts.build(person.id, ["calories"], now=NOW)
    assert c["series"][0]["target"] is None and "target" not in charts.describe(c)


def test_weight_sleep_and_a_lift_come_from_their_own_places(db):
    u = make_user(db)
    for ago, lbs in ((9, 181.0), (9, 180.6), (2, 179.2)):
        db.add(WeightLog(user_id=u.id, weight_lbs=lbs, weighed_at=NOW - timedelta(days=ago) + timedelta(minutes=int(181 - lbs))))
    for day, mins in (("2026-12-18", 450), ("2026-12-19", 390)):
        db.add(WearableDay(user_id=u.id, provider="google_health", day=day, sleep_minutes=mins))
    for ago, sets in ((8, ((135, True), (145, True), (185, False))), (1, ((150, True),))):
        s = WorkoutSession(user_id=u.id, date=NOW - timedelta(days=ago), status="completed")
        db.add(s)
        db.flush()
        for i, (w, done) in enumerate(sets):
            db.add(SetLog(session_id=s.id, exercise="bench_press", exercise_label="Bench press", set_index=i,
                          planned_weight=w, actual_weight=w if done else None, actual_reps=5, done=done))
    db.commit()
    got = lambda *a, **k: [v for v in charts.build(u.id, *a, now=NOW, **k)["series"][0]["values"] if v is not None]   # noqa: E731
    assert got("sleep") == [7.5, 6.5]
    assert "so far" not in charts.describe(charts.build(u.id, "sleep", now=NOW))
    assert got("lift", exercise="bench press") == [145, 150]        # the planned 185 was never lifted
    assert len(got("weight")) == 2 and got("weight")[-1] == 179.2
    assert charts.build(u.id, "weight", view="bars", now=NOW)["view"] == "line"


@pytest.mark.parametrize("spec, why", [
    ({"show": ["mood"]}, "`show` takes calories"),
    ({"show": []}, "`show` takes calories"),
    ({"show": ["calories", "protein", "fat"]}, "2 things at most"),
    ({"show": ["weight"]}, "no days with body weight in the last 14"),
    ({"show": ["lift"]}, "say which lift"),
    ({"show": ["calories"], "days": "soon"}, None),
])
def test_a_chart_that_cannot_be_drawn_says_why(person, spec, why):
    if why is None:
        assert charts.build(person.id, now=NOW, **spec)["days"]
        return
    with pytest.raises(charts.ChartUnavailable, match=re.escape(why)):
        charts.build(person.id, now=NOW, **spec)


@pytest.mark.parametrize("spec", [
    {"show": ["calories", "protein"]}, {"show": ["calories", "protein"], "view": "line"},
    {"show": ["carbs"]}, {"show": ["fat"], "view": "bars"}])
def test_it_draws(person, spec):
    im = Image.open(io.BytesIO(charts.render(charts.build(person.id, now=NOW, **spec))))
    assert im.format == "PNG" and im.width == charts.W and im.height > 300


def test_the_same_number_every_day_still_draws(db):
    u = make_user(db)
    for ago in (4, 2, 0):
        db.add(WeightLog(user_id=u.id, weight_lbs=150, weighed_at=NOW - timedelta(days=ago)))
    db.commit()
    assert charts.render(charts.build(u.id, "weight", now=NOW))[:4] == b"\x89PNG"


def test_a_long_chart_leaves_its_landmarks_in_the_thread_not_ninety_numbers(db):
    u = make_user(db, calorie_target=2000)
    for ago in range(60):
        _meal(db, u, ago, 1500 + ago * 10)
    db.commit()
    c = charts.build(u.id, "calories", days=60, now=NOW)
    assert len(charts.marker(c)) < 300 and "high 2,090 cal" in charts.marker(c) and "60 days" in charts.marker(c)
    assert charts.describe(c).count(",") > 60                      # the coach, this turn, sees them all


# ── the tool ─────────────────────────────────────────────────────────────────

@pytest.fixture
def recent(db):
    u = make_user(db, calorie_target=2000, protein_target=130)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for ago in range(5):
        db.add(Meal(user_id=u.id, description="food", calories=1500 + ago, protein_g=90, eaten_at=now - timedelta(days=ago)))
    db.commit()
    return u


def test_the_tool_tells_the_coach_what_is_on_it_and_queues_one(recent, turn):
    from agent_tools import dispatch_tool, peek_turn_state
    turn(recent.id)
    out = dispatch_tool("send_chart", {"show": ["calories"]}, recent.id)
    assert out.startswith("ok: a bars chart goes out right after your reply") and "1,503" in out
    assert dispatch_tool("send_chart", {"show": ["protein"]}, recent.id).startswith("error: a chart is already going out")
    assert [t for _b, t in peek_turn_state(recent.id)["after_reply"]] == ["chart"]


def test_no_chart_is_promised_when_there_is_nothing_to_draw_or_nowhere_to_put_it(db, recent, turn, monkeypatch):
    import sms
    from agent_tools import dispatch_tool, peek_turn_state
    turn(recent.id)
    assert dispatch_tool("send_chart", {"show": ["weight"]}, recent.id).startswith("error: no chart: no days with body weight")
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: "sms")
    assert dispatch_tool("send_chart", {"show": ["calories"]}, recent.id).startswith("error: they're on SMS")
    assert not peek_turn_state(recent.id).get("after_reply")


def test_it_goes_out_as_a_picture_and_the_thread_keeps_what_it_said(db, recent, turn, monkeypatch):
    import sms
    from agent_tools import dispatch_tool, flush_after_reply, peek_turn_state
    sent = []
    monkeypatch.setattr(sms, "_send_imessage_attachment", lambda *a: sent.append(a) or "sid-1")
    turn(recent.id)
    dispatch_tool("send_chart", {"show": ["calories"]}, recent.id)
    assert flush_after_reply(recent.id, peek_turn_state(recent.id)) == 1
    assert sent[0][1][:4] == b"\x89PNG" and sent[0][3] == "image/png"
    db.expire_all()
    row = db.query(Message).filter(Message.user_id == recent.id, Message.message_type == "chart").one()
    assert "bars chart. Calories (target 2,000 cal)" in row.body and "1,503" in row.body
    turn(recent.id)
    assert "in the thread from a few minutes ago" in dispatch_tool("send_chart", {"show": ["calories"]}, recent.id)
    assert dispatch_tool("send_chart", {"show": ["protein"]}, recent.id).startswith("ok")      # a different one is fine


@pytest.mark.parametrize("error, texts", [("connection refused", 1), ("timeout: dispatch may have completed", 0)])
def test_a_picture_that_will_not_send_becomes_words_but_never_twice(db, recent, monkeypatch, error, texts):
    import sms
    said = []

    def fail(*a):
        raise RuntimeError(error)
    monkeypatch.setattr(sms, "_send_imessage_attachment", fail)
    monkeypatch.setattr(sms, "send_sms", lambda phone, body, **k: said.append(body))
    charts.send(recent.id, {"show": ["calories"]})
    assert len(said) == texts and all("1,503" in s for s in said)


def test_a_turn_ends_with_the_chart_after_the_words(driver, db, recent, anthropic_stub, monkeypatch):
    import config
    import sms
    order = []
    monkeypatch.setattr(config, "SINGLE_AGENT_LOOP_ENABLED", True)
    monkeypatch.setattr(sms, "_resolve_channel", lambda uid: "imessage")
    monkeypatch.setattr(charts, "send", lambda uid, spec: order.append(spec))
    calls = []

    def handler(kw):
        if not any(t.get("name") == "send_chart" for t in kw.get("tools") or []):
            return "freeform"
        calls.append(1)
        return ToolUse("send_chart", {"show": ["calories"]}) if len(calls) == 1 else "you've been steady all week."
    anthropic_stub.reply_with(handler)
    driver.send(recent, "can you chart my calories this week")
    assert len(calls) >= 2 and order and order[0]["show"] == ["calories"]


def test_everyone_is_offered_the_same_tool_list(monkeypatch):
    import config
    assert [t["name"] for t in charts.tools()] == ["send_chart"]
    monkeypatch.setattr(config, "CHARTS_ENABLED", False)
    assert charts.tools() == []
