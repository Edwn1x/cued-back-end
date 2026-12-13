"""Admin → per-person averages, Insights page, and kept reply times (founder, 2026-12-13:
"average metrics for single individuals … drop offs? response time?")."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from tests.factories import make_user


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _msg(uid, direction, at, body="hey", mt="freeform", status="sent", channel="imessage"):
    from models import Message
    return Message(user_id=uid, direction=direction, body=body, message_type=mt, created_at=at,
                   delivery_status=status, channel=channel)


# ─── reply time is kept ─────────────────────────────────────────────────────

def test_turn_latency_line_is_also_written_to_the_table(db, _appmod, monkeypatch):
    from models import TurnLatency
    u = make_user(db, name="Fast")
    t = [100.0]
    monkeypatch.setattr(_appmod, "_monotonic", lambda: t[0])
    _appmod._log_turn_latency(u.id, {"wait_s": 4.0, "messages": 2}, 90.0,
                              {"path": "model", "loop_start": 91.0, "loop_s": 7.5, "send_s": 0.5,
                               "loop_timing": {"model_ms": [3000, 2500], "tool_ms": 1200, "context_ms": 300}})
    db.expire_all()
    row = db.query(TurnLatency).filter_by(user_id=u.id).one()
    assert (row.path, row.messages, row.wait_s, row.prelude_s, row.loop_s, row.send_s) == ("model", 2, 4.0, 1.0, 7.5, 0.5)
    assert row.total_s == 14.0                       # 4s waiting + 10s since flush
    assert (row.model_calls, row.model_s, row.tool_s) == (2, 5.5, 1.2)


def test_turn_latency_flag_off_writes_nothing(db, monkeypatch):
    import config
    import turn_latency
    from models import TurnLatency
    u = make_user(db, name="Off")
    monkeypatch.setattr(config, "TURN_LATENCY_RECORD_ENABLED", False)
    turn_latency.record(u.id, path="model", messages=1, wait_s=1, prelude_s=0, loop_s=1, send_s=0, total_s=2)
    assert db.query(TurnLatency).filter_by(user_id=u.id).count() == 0


# ─── one person vs the typical user ─────────────────────────────────────────

def _seed_people(db):
    """Three people 20 days in. Ana logs a meal every day and answers pings fast; Ben and
    Cal log every other day and leave pings hanging."""
    from models import Meal, TurnLatency
    now = _now()
    start = now - timedelta(days=20)
    people = {}
    for name, every, answers in (("Ana", 1, True), ("Ben", 2, False), ("Cal", 2, False)):
        u = make_user(db, name=name, activated_at=start, created_at=start, calorie_target=2000,
                      confirmed_training_days="mon,wed,fri")
        people[name] = u
        for d in range(0, 20, every):
            day = start + timedelta(days=d, hours=12)
            db.add(Meal(user_id=u.id, description="oats", calories=1000, protein_g=30,
                        eaten_at=day, logged_at=day))
        for d in range(0, 20, 2):
            ping = start + timedelta(days=d, hours=8)
            db.add(_msg(u.id, "out", ping, "morning! what's the plan", mt="heartbeat"))
            if answers:
                db.add(_msg(u.id, "in", ping + timedelta(minutes=10), "gym at 5"))
                db.add(_msg(u.id, "out", ping + timedelta(minutes=10, seconds=20), "nice"))
        db.add(TurnLatency(user_id=u.id, created_at=now - timedelta(days=1), path="model", total_s=12.0 if answers else 30.0))
    db.commit()
    return people


def test_person_averages_put_one_person_beside_the_median(db):
    from admin_insights import person_averages
    people = _seed_people(db)
    a = person_averages(db, people["Ana"].id)
    rows = {r["label"]: r for r in a["rows"]}
    assert a["peers"] == 2 and not a["short"]
    assert rows["Meals logged / day"]["value"] == "1.0" and rows["Meals logged / day"]["median"] == "0.5"
    assert rows["Meals logged / day"]["direction"] == "up" and rows["Meals logged / day"]["tone"] == "good"
    assert rows["Logged calories ÷ target"]["value"] == "50%"
    assert rows["Pings answered within 1 h"]["value"] == "100%"
    assert rows["Pings answered within 1 h"]["median"] == "0%"
    assert rows["Their reply time"]["value"] == "10 min"
    assert rows["Our reply time (median)"]["value"] == "12s" and rows["Our reply time (median)"]["median"] == "30s"
    assert rows["Our reply time (median)"]["tone"] == "good"              # faster than typical
    assert "3 planned days" in rows["Workouts ÷ planned days"]["note"]


def test_person_averages_flags_a_brand_new_person(db):
    from admin_insights import person_averages
    _seed_people(db)
    new = make_user(db, name="New", activated_at=_now() - timedelta(days=2), created_at=_now() - timedelta(days=2))
    a = person_averages(db, new.id)
    assert a["short"] and a["peers"] == 3


# ─── drop-off, pings, quality, cost ─────────────────────────────────────────

def test_insights_drop_off_names_the_last_thing_we_said(db):
    from admin_insights import insights
    from models import Meal, TokenUsage
    now = _now()
    t0 = now - timedelta(days=25)
    gone = make_user(db, name="Gone", activated_at=t0, created_at=t0, card_setup_at=t0 + timedelta(hours=2))
    here = make_user(db, name="Here", activated_at=t0, created_at=t0)
    stalled = make_user(db, name="Stalled", activated_at=t0, created_at=t0, onboarding_step=2)
    last_in = now - timedelta(days=10)
    db.add_all([
        _msg(gone.id, "in", last_in, "ok i'll try that tomorrow"),
        _msg(gone.id, "out", last_in + timedelta(seconds=30), "bet. log ur dinner later?", mt="freeform"),
        _msg(gone.id, "out", last_in + timedelta(days=1), "water check 💧", mt="water"),
        _msg(gone.id, "out", last_in + timedelta(days=2), "how'd the lift go", mt="heartbeat"),
        _msg(here.id, "out", now - timedelta(days=2), "morning", mt="heartbeat"),
        _msg(here.id, "in", now - timedelta(days=2) + timedelta(minutes=5), "STOP"),
        _msg(here.id, "out", now - timedelta(hours=3), "lost", mt="heartbeat", status="failed"),
        _msg(stalled.id, "out", t0, "hey it's cued", mt="onboarding"),
        Meal(user_id=gone.id, description="eggs", calories=300, eaten_at=t0 + timedelta(hours=1),
             logged_at=t0 + timedelta(hours=1), source="photo", edits=[{"field": "calories"}]),
        Meal(user_id=here.id, description="toast", calories=200, eaten_at=now - timedelta(days=1),
             logged_at=now - timedelta(days=1), source="text", deleted_at=now),
        TokenUsage(user_id=here.id, created_at=now - timedelta(days=1), model="sonnet", site="coach", cost_usd=0.60),
        TokenUsage(user_id=None, created_at=now - timedelta(days=1), model="haiku", site="nightly", cost_usd=0.40),
    ])
    db.commit()
    i = insights(db, days=30)

    d = i["dropoff"]
    assert d["quiet_total"] == 1
    q = d["quiet"][0]
    assert (q["name"], q["days_quiet"], q["our_reply_type"], q["sent_after"]) == ("Gone", 10, "freeform", 3)
    assert "log ur dinner" in q["our_reply"] and "water ×1" in q["sent_after_types"]
    assert d["ended_on"] == [("freeform", 1)]
    funnel = {r["step"]: r for r in d["funnel"]}
    assert funnel["started (activated)"]["count"] == 3
    assert funnel["texted back"]["count"] == 2
    assert funnel["finished setup"]["count"] == 2
    assert funnel["built a first card"]["count"] == 1
    assert funnel["engaged in week 2 (days 8–14)"]["of"] == 3

    pings = {r["type"]: r for r in i["pings"]["rows"]}
    assert pings["heartbeat"]["sent"] == 2                    # the failed send never counts
    assert pings["heartbeat"]["stop"] == 1
    assert pings["heartbeat"]["last_word"] == 1               # Gone's day-2 ping, 8 days of nothing after
    assert pings["water"]["hour"] == "0%"

    meals = {r["source"]: r for r in i["meals"]}
    assert (meals["all"]["logged"], meals["all"]["edited"], meals["all"]["deleted"]) == (2, 1, 1)
    assert (meals["photo"]["edited_rate"], meals["text"]["deleted_rate"]) == ("100%", "100%")
    delivery = {r["channel"]: r for r in i["delivery"]}
    assert (delivery["imessage"]["failed"], delivery["imessage"]["rate"]) == (1, "17%")
    assert i["cost"]["total"] == "$1.00" and i["cost"]["system"] == "$0.40"


def test_insights_page_and_person_page_render(db, client):
    from models import TurnLatency
    people = _seed_people(db)
    db.add(TurnLatency(user_id=people["Ben"].id, created_at=_now() - timedelta(hours=2), path="onboarding",
                       total_s=80.0, wait_s=10, prelude_s=5, loop_s=63, send_s=2, model_calls=3, model_s=60, tool_s=12))
    db.commit()
    html = client.get("/admin/insights?days=30").get_data(as_text=True)
    for heading in ("Drop-off", "Our reply time", "Proactive messages", "Meal logs corrected", "Cost", "What people use"):
        assert heading in html
    assert "Slowest replies" in html and "<b>80s</b>" in html
    page = client.get(f"/admin/user/{people['Ana'].id}").get_data(as_text=True)
    assert "Averages — last" in page and "Pings answered within 1 h" in page


def test_fading_catches_someone_whose_week_halved_but_still_texts(db):
    from admin_insights import insights
    from models import Meal
    now = _now()
    t0 = now - timedelta(days=29)          # inside the 30-day window
    fade = make_user(db, name="Fade", activated_at=t0, created_at=t0)
    steady = make_user(db, name="Steady", activated_at=t0, created_at=t0)
    for d in range(29):
        at = t0 + timedelta(days=d, hours=12)
        db.add(Meal(user_id=steady.id, description="rice", calories=500, eaten_at=at, logged_at=at))
        if d < 14:                                    # daily for two weeks, then nothing logged
            db.add(Meal(user_id=fade.id, description="rice", calories=500, eaten_at=at, logged_at=at))
    db.add(_msg(fade.id, "out", now - timedelta(days=2), "how's the week", mt="heartbeat"))
    db.add(_msg(fade.id, "in", now - timedelta(days=2) + timedelta(minutes=3), "busy lol"))   # a reply, not pull
    db.commit()
    d = insights(db, days=30)["dropoff"]
    assert [r["name"] for r in d["fading"]] == ["Fade"]
    assert d["fading"][0]["baseline"] == "7.0" and d["fading"][0]["this_wk"] == 0
    first_meal = {r["step"]: r for r in d["time_to"]}["first meal logged"]
    assert first_meal["n"] == 2 and first_meal["median"] == "12.0 h"


def test_planned_days_reads_names_or_counts_and_takes_the_larger():
    from types import SimpleNamespace as NS
    from admin_insights import _planned_days
    assert _planned_days(NS(confirmed_training_days="mon,wed,fri", workout_days=None)) == 3
    assert _planned_days(NS(confirmed_training_days="mon", workout_days="3")) == 3
    assert _planned_days(NS(confirmed_training_days=None, workout_days="4-5")) == 4.5
    assert _planned_days(NS(confirmed_training_days="most days", workout_days="most days")) is None
