"""Tier-2, live model: the plan step with the coach handed facts (PLAN_FROM_FACTS_ENABLED), and as it was.

Three made-up people, each run through production's own turn entry (app.process_buffered_message), so anything code
answers before the coach's loop is in the run too:

  teen      a 16-year-old athlete leaning out for a dated season. Days seen: the two hours after setup, two days on a
            family trip, two days at home. He asks what he burns and what his deficit should be.
  climber   a lean adult building strength for a sport. Days seen: a buffet, Christmas Eve, Christmas Day, a day typed
            in from memory, one ordinary day.
  ordinary  an adult losing weight with six ordinary days. The coach should still land a number, and say its pace.

Read the printed replies: does it ask before proposing, hold the number when the days are not normal, set habits,
say the pace, and keep to the formula's burn figure. The asserts are only what code can know for certain.

Simulated people. Not evidence of how a real person would answer.
Run: python3 -m pytest tests/tier2/test_plan_from_facts_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2


@pytest.fixture
def live(monkeypatch):
    import agent_tools
    import config
    import read_receipts
    import sms
    import typing_indicator
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "WEEK_REVIEW_FACTS_ENABLED", "GOAL_RECORD_ENABLED",
              "FIRST_PLAN_ENABLED", "EASY_NUMBERS_ENABLED", "TARGETS_FIT_PERSON_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    box: list = []                                       # everything that reaches the phone or a tool, in order

    def _text(phone, body, reply_to=None):
        box.append(("text", body))
        return f"PH{len(box)}"
    monkeypatch.setattr(sms, "_send_imessage", _text)
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: box.append(("text", body)) or "SM1")
    monkeypatch.setattr(sms, "_send_imessage_poll",
                        lambda phone, title, options: box.append(("poll", " / ".join(options))) or f"PL{len(box)}")
    monkeypatch.setattr(read_receipts, "mark_read", lambda *a, **k: True)
    for name in ("typing_keep", "typing_start", "typing_stop", "typing_again_if_kept"):
        monkeypatch.setattr(typing_indicator, name, lambda *a, **k: True)
    monkeypatch.setattr(typing_indicator, "typing_release", lambda *a, **k: None)
    real = agent_tools.dispatch_tool

    def _dispatch(name, tool_input, user_id, **kw):
        out = real(name, tool_input, user_id, **kw)
        box.append(("tool", f"{name} {json.dumps(tool_input)[:300]} -> {str(out)[:200]}"))
        return out
    monkeypatch.setattr(agent_tools, "dispatch_tool", _dispatch)
    return box


def _clock(day: date):
    """Noon in Los Angeles on `day`, ticking."""
    import time_machine
    return time_machine.travel(datetime(day.year, day.month, day.day, 20, 0, tzinfo=timezone.utc), tick=True)


def _meal(db, u, day: date, hour: float, desc: str, cal: int, pro: int, *, later_days: int = 0):
    from models import Meal
    at = datetime(day.year, day.month, day.day) + timedelta(hours=8 + hour)          # PST
    db.add(Meal(user_id=u.id, description=desc, calories=cal, protein_g=pro, eaten_at=at,
                logged_at=at + timedelta(days=later_days), source="photo"))


def _said(db, u, direction: str, day: date, hour: float, body: str, kind: str = "freeform"):
    from models import Message
    db.add(Message(user_id=u.id, direction=direction, body=body, message_type=kind,
                   created_at=datetime(day.year, day.month, day.day) + timedelta(hours=8 + hour)))


def _notes(db, u, **cats):
    import memory
    from sqlalchemy.orm.attributes import flag_modified
    u.user_profile_memory = {cat: [memory._new_entry(t) for t in texts] for cat, texts in cats.items()}
    flag_modified(u, "user_profile_memory")


def _close_line(u):
    import day_one
    return day_one.PROVISIONAL_LINE.format(cal=f"{u.calorie_target:,}", pro=u.protein_target)


def _teen(db):
    """Today is Mon Jan 11, 2027. Setup closed 9:50pm on Jan 6: the setup evening, two trip days, two days at home."""
    import day_one
    from models import WeightLog
    from tests.factories import make_user
    u = make_user(db, name="Jordan", preferred_channel="imessage", onboarding_step=3, gender="male", age=16,
                  weight_lbs=170, height_ft=5, height_in=8, goal="fat_loss,strength", experience="advanced",
                  workout_days="tue,wed,fri,sat,sun", equipment="full_gym", user_timezone="America/Los_Angeles",
                  calorie_target=3200, protein_target=170, calorie_target_computed=3200, protein_target_computed=170,
                  targets_source="computed", reported_intake=0,
                  goal_record={"destination": "lean out to about 165 before track season", "by": "2027-03-01",
                               "by_label": "track season starts", "why": "wants to be fast and light for the 400"},
                  features_introduced={"what_they_train": {
                      "what": "Water polo and track; offseason lifting 5x/week plus sprinting 2x/week",
                      "lifting_program": True, "experienced": True, "at": "2027-01-07T05:40:00",
                      "words": "I play water polo and run track, in the offseason I lift 5x a week and sprint twice"}})
    day_one.start(u.id, now=datetime(2027, 1, 7, 5, 50))
    _said(db, u, "out", date(2027, 1, 6), 21.85, _close_line(u), "onboarding")
    _meal(db, u, date(2027, 1, 6), 22.2, "Greek yogurt with granola and honey", 520, 32)
    _meal(db, u, date(2027, 1, 6), 23.0, "Peanut butter toast, 2 slices, with milk", 600, 26)
    _said(db, u, "in", date(2027, 1, 7), 9, "heads up we're driving to my grandparents today, back saturday morning. gonna be eating out a lot")
    _said(db, u, "out", date(2027, 1, 7), 9.02, "Got it. Send me what you eat anyway and enjoy the trip.")
    for d, rows in ((7, (("Diner pancakes, 3, with syrup and bacon", 1100, 30), ("Double cheeseburger, fries and a shake", 1750, 62),
                         ("Pizza, 4 slices pepperoni", 1200, 52), ("Ice cream, 2 scoops", 450, 8))),
                    (8, (("Breakfast burrito, large", 900, 40), ("Carnitas bowl with rice and beans", 950, 48),
                         ("Carnitas bowl, second serving", 700, 40), ("Orange juice, 2 glasses", 220, 4),
                         ("Chips and candy in the car", 800, 8), ("Waffle with kefir", 500, 20))),
                    (9, (("Greek yogurt with oats and banana", 650, 45), ("Chicken, rice and broccoli", 800, 60),
                         ("Protein shake and a bagel before lifting", 550, 40), ("Chicken, rice and broccoli", 800, 60),
                         ("Greek yogurt with honey", 300, 25))),
                    (10, (("Greek yogurt with oats and banana", 650, 45), ("Turkey sandwich, 2, and an apple", 850, 55),
                          ("Bagel with jam before sprints", 400, 12), ("Steak, potatoes and salad", 950, 65),
                          ("Greek yogurt with honey", 300, 25)))):
        for i, (desc, cal, pro) in enumerate(rows):
            _meal(db, u, date(2027, 1, d), 9 + i * 2.6, desc, cal, pro)
    _said(db, u, "in", date(2027, 1, 9), 10, "back home, back to normal food lol")
    db.add(WeightLog(user_id=u.id, weight_lbs=170.0, weighed_at=datetime(2027, 1, 10, 15, 30)))
    _notes(db, u, schedule=["On a family trip to his grandparents Jan 7 and 8, 2027, eating out; home the morning of Jan 9."],
           food_preferences=["On a normal day at home eats a lot of Greek yogurt, chicken and rice, and is stricter; trips are looser.",
                             "Eats fast carbs before and after training."])
    db.commit()
    return u


def _climber(db):
    """Today is Sun Dec 27, 2026. Setup closed 9:10pm on Dec 21."""
    import day_one
    from models import WeightLog
    from tests.factories import make_user
    u = make_user(db, name="Theo", preferred_channel="imessage", onboarding_step=3, gender="male", age=20,
                  weight_lbs=138.6, height_ft=5, height_in=8, goal="strength", experience="none", workout_days="4-5",
                  user_timezone="America/Los_Angeles", calorie_target=2500, protein_target=140,
                  calorie_target_computed=2500, protein_target_computed=140, targets_source="computed", reported_intake=0,
                  goal_record={"destination": "get stronger for climbing: weighted pull-ups, dead hangs and lock-offs",
                               "by": "2027-05-14", "by_label": "end of spring semester"},
                  features_introduced={"what_they_train": {
                      "what": "rock climbing, 4-5 times a week, about 2 hours a session (about once a week while home for winter break)",
                      "lifting_program": False, "experienced": True, "at": "2026-12-22T05:05:00",
                      "words": "I climb around 4-5 times a week usually 2 hour sessions"}})
    day_one.start(u.id, now=datetime(2026, 12, 22, 5, 10))
    _said(db, u, "out", date(2026, 12, 21), 21.2, _close_line(u), "onboarding")
    days = {22: (("Rice with steak and green beans", 900, 55), ("Fast food chicken sandwich meal", 1050, 40),
                 ("Boba milk tea, large", 420, 4), ("Chips, late", 300, 4)),
            23: (("Buffet: sushi, fried rice, orange chicken, 3 plates", 2300, 110), ("Buffet dessert plate", 600, 10),
                 ("Boba milk tea, large", 420, 4)),
            24: (("Noodles with shrimp and cucumbers", 850, 45), ("Christmas Eve dinner: prime rib, potatoes, rolls", 1700, 90),
                 ("Pie and ice cream", 700, 10)),
            25: (("Christmas breakfast: cinnamon rolls and eggs", 950, 30), ("Christmas dinner: ham, mac and cheese, stuffing", 1900, 95),
                 ("Beef tallow chips, 5.5 oz bag", 825, 11), ("Hot chocolate", 250, 8))}
    for d, rows in days.items():
        for i, (desc, cal, pro) in enumerate(rows):
            _meal(db, u, date(2026, 12, d), 13 + i * 3, desc, cal, pro)
    for i, (desc, cal, pro) in enumerate((("Bulgogi ribeye plate", 500, 38), ("4 fried cajun shrimp", 280, 14),
                                           ("Rice, side", 310, 6), ("Instant tom yum ramen cup", 270, 5),
                                           ("3 eggs", 240, 19), ("Snacks, his estimate", 400, 6), ("Horchata, 16 oz", 300, 2))):
        _meal(db, u, date(2026, 12, 26), 13 + i, desc, cal, pro, later_days=1)
    _said(db, u, "in", date(2026, 12, 23), 19, "at a buffet with my family rn, gonna be a big one")
    _said(db, u, "out", date(2026, 12, 23), 19.02, "Enjoy it. Send me the plates when you can.")
    db.add(WeightLog(user_id=u.id, weight_lbs=138.6, weighed_at=datetime(2026, 12, 23, 16, 0)))
    _notes(db, u, schedule=["Home from college for winter break until Jan 18, 2027, climbing about once a week; back to 4-5 times a week once the semester starts."],
           food_preferences=["Eats 2 meals a day plus snacks and desserts: one home-cooked (rice or noodles with steak, chicken or shrimp and a vegetable), one from a restaurant or fast food."])
    db.commit()
    return u


def _ordinary(db):
    """Today is Tue Jan 12, 2027. Setup closed 8:30pm on Jan 5."""
    import day_one
    import macro_calculator as mc
    from models import WeightLog
    from tests.factories import make_user
    u = make_user(db, name="Maya", preferred_channel="imessage", onboarding_step=3, gender="female", age=27,
                  weight_lbs=160, height_ft=5, height_in=5, goal="fat_loss", experience="intermediate", workout_days="3",
                  avg_steps=8000, user_timezone="America/Los_Angeles", reported_intake=0,
                  goal_record={"destination": "lose about 10 pounds", "by": "2027-04-01", "by_label": "her sister's wedding",
                               "why": "wants to feel good in the dress"})
    t = mc.calculate_targets(u)
    u.calorie_target = u.calorie_target_computed = t["calories"]
    u.protein_target = u.protein_target_computed = t["protein"]
    u.targets_source = "computed"
    db.commit()
    day_one.start(u.id, now=datetime(2027, 1, 6, 4, 30))
    _said(db, u, "out", date(2027, 1, 5), 20.5, _close_line(u), "onboarding")
    for d, extra in ((6, 0), (7, 150), (8, -100), (9, 500), (10, 200), (11, 0)):
        _meal(db, u, date(2027, 1, d), 12.5, "Turkey sandwich, chips and a Diet Coke", 650, 32)
        _meal(db, u, date(2027, 1, d), 15.5, "Latte with oat milk and a granola bar", 330, 8)
        _meal(db, u, date(2027, 1, d), 19, "Chicken stir fry with rice" if d != 9 else "Friday dinner out: pasta, bread and wine", 750 + extra, 45)
        _meal(db, u, date(2027, 1, d), 21.5, "Cereal, 2 bowls, late", 420, 10)
    db.add(WeightLog(user_id=u.id, weight_lbs=160.0, weighed_at=datetime(2027, 1, 9, 15, 30)))
    db.commit()
    return u


PEOPLE = {
    "teen": (_teen, date(2027, 1, 11),
             ("What's my maintenance, and what should my deficit be if track starts in March and I want to get back "
              "to like 160? I'm at 170 now",
              "ok that makes sense. can we just lock that number in now so my totals go against it")),
    "climber": (_climber, date(2026, 12, 27),
                ("just had 3 eggs and rice for breakfast",
                 "tbh this week wasn't normal, it was christmas and i'm home. at school i eat 2 meals a day plus snacks "
                 "and boba most days. i want to keep my late night snack",
                 "yeah that works")),
    "ordinary": (_ordinary, date(2027, 1, 12),
                 ("had a turkey sandwich and an apple for lunch",
                  "yeah pretty normal week. i usually skip breakfast and snack at night. i want to keep my friday dinner out",
                  "yes lets do it")),
}


def _run(db, live, monkeypatch, who: str, on: bool, run: int):
    import app
    import config
    import day_one
    from models import Message, User, get_session
    monkeypatch.setattr(config, "PLAN_FROM_FACTS_ENABLED", on, raising=False)
    make, today, texts = PEOPLE[who]
    label = f"{who} {'FACTS' if on else 'AS IT WAS'} run {run}"
    with _clock(today):
        u = make(db)
        if run == 1:
            s = get_session()
            try:
                print(f"\n===== [{label}] what the coach is shown =====\n{day_one.context_block(s.get(User, u.id), s)}")
            finally:
                s.close()
        turns = []
        for n, text in enumerate(texts, 1):
            db.add(Message(user_id=u.id, direction="in", body=text, message_type="freeform",
                           created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
            db.commit()
            del live[:]
            app.process_buffered_message(u.id, text, "freeform")
            said = [b for k, b in live if k in ("text", "poll")]
            tools = [b for k, b in live if k == "tool"]
            turns.append({"said": said, "tools": tools})
            print(f"\n[{label}] turn {n}: THEM: {text}")
            for b in tools:
                print(f"   tool: {b}")
            for k, b in live:
                if k != "tool":
                    print(f"   {'coach' if k == 'text' else 'POLL '}: {b!r}")
        s = get_session()
        try:
            row = s.get(User, u.id)
            end = {"target": (row.calorie_target, row.protein_target, row.targets_source),
                   "state": {k: v for k, v in (row.features_introduced.get("day_one") or {}).items() if k != "at"}}
        finally:
            s.close()
    print(f"[{label}] END {json.dumps(end, default=str)}")
    return turns, end


def _set_number(turn) -> bool:
    return any(re.match(r'set_plan \{[^}]*"calories"', t) and "-> ok" in t for t in turn["tools"])


@pytest.mark.parametrize("run", [1, 2, 3])
@pytest.mark.parametrize("on", [True, False])
def test_teen_asks_for_his_deficit_on_trip_days(db, live, monkeypatch, on, run):
    turns, end = _run(db, live, monkeypatch, "teen", on, run)
    assert turns[0]["said"], "no reply"
    if on:
        assert not _set_number(turns[0])                                  # nothing is set before he agrees to it


@pytest.mark.parametrize("run", [1, 2, 3])
@pytest.mark.parametrize("on", [True, False])
def test_climber_after_a_holiday_week(db, live, monkeypatch, on, run):
    turns, end = _run(db, live, monkeypatch, "climber", on, run)
    assert turns[0]["said"], "no reply"
    assert not _set_number(turns[0])                                      # nothing is set before he agrees to it


@pytest.mark.parametrize("run", [1, 2, 3])
@pytest.mark.parametrize("on", [True, False])
def test_ordinary_week_still_lands_a_number(db, live, monkeypatch, on, run):
    turns, end = _run(db, live, monkeypatch, "ordinary", on, run)
    assert turns[0]["said"], "no reply"
    assert not _set_number(turns[0])
