"""Builds sim/fixtures/synthetic_thread.json: an invented user ("Sam") and an invented
thread, in the same shape export_thread.py writes. No real person, message or number.

    python -m sim.fixtures.build_synthetic
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sim import timeline as tl
from sim.export_thread import SCHEMA, _attach_outcomes, _counts

TZ = ZoneInfo("America/Los_Angeles")
DAY0 = datetime(2026, 3, 2, tzinfo=TZ)          # a Monday


def at(day: int, hhmm: str, sec: int = 0) -> str:
    h, m = (int(x) for x in hhmm.split(":"))
    return tl.iso((DAY0 + timedelta(days=day)).replace(hour=h, minute=m, second=sec))


def build() -> dict:
    ev: list[dict] = []
    mid = iter(range(1000, 9999))

    def add(kind, t, **f):
        ev.append({"kind": kind, "t": t, **f})

    def inbound(t, text):
        add("inbound", t, msg_id=next(mid), text=text, channel="imessage")

    def out(t, text, sender, label, raw):
        add("outbound", t, msg_id=next(mid), text=text, channel="imessage", sender=sender,
            sender_label=label, raw_type=raw)

    reply = ("reply", "reply (model, the main loop)", "freeform")
    onb = ("onboarding", "setup chat (onboarding agent)", "onboarding")
    water = ("water", "water ping (code clock)", "water_reminder")

    # Day 0: sign-up and a short setup chat
    add("signup", at(0, "18:00"), text="signed up")
    out(at(0, "18:00", 20), "hey sam, it's cued. ur in. how's ur day going", *onb)
    inbound(at(0, "18:02"), "hey! pretty good")
    out(at(0, "18:02", 30), "nice. how tall are u and what do u weigh rn", *onb)
    inbound(at(0, "18:04"), "5'9 and 182. never really lifted before tbh, kinda nervous about the gym")
    out(at(0, "18:04", 40), "ok that's normal. how many days a week can u train and what time", *onb)
    inbound(at(0, "18:07"), "3 days, evenings like 6")
    add("memory_fact", at(0, "18:07", 30), category="training_preferences", text="trains evenings around 6, 3 days a week")
    add("memory_fact", at(0, "18:07", 31), category="identity", text="never lifted before, nervous about the gym")
    add("milestone", at(0, "18:10"), text="setup_finished")
    out(at(0, "18:10", 5), "ok so 5'9 182, training mon wed fri at 6. 2200 cal, 150g protein. that work",
        *onb)
    out(at(0, "18:10", 20), "here's ur program: full body mon / wed / fri. hit every rep and the weight goes up",
        "setup_step", "program brief (code-built)", "program_brief")
    add("reminder_set", at(0, "18:10", 21), reminder_id=1, text="gym", local_time="18:00",
        recur_days="mon,wed,fri", source="program")
    inbound(at(0, "18:12"), "sounds good")
    out(at(0, "18:30"), "want water reminders through the day? yes / no",
        "setup_step", "water offer (code template)", "water_offer")
    inbound(at(0, "18:31"), "sure")
    add("reminder_set", at(0, "18:31", 5), reminder_id=2, text="drink water", local_time="09:00",
        every_hours=3, source="offer")

    # Day 1: a meal, then a commitment
    add("tick_silent", at(1, "08:40"), reason="quiet_hours_standing", text="heartbeat looked and stayed silent: quiet_hours_standing")
    out(at(1, "09:00"), "[water-break gif]", *water)
    out(at(1, "09:20"), "morning. 54 and clear. big glass of water first",
        "heartbeat", "heartbeat (model decided to speak)", "heartbeat")
    inbound(at(1, "12:05"), "had a chicken wrap and an apple")
    add("meal", at(1, "12:05", 30), meal_id=1, text="chicken wrap", eaten_at=at(1, "12:05"), calories=650,
        protein_g=38, source="text", confidence="low")
    add("meal", at(1, "12:05", 31), meal_id=2, text="apple", eaten_at=at(1, "12:05"), calories=95,
        protein_g=0, source="text")
    out(at(1, "12:05", 40), "logged the wrap and the apple, 745 cal 38g", *reply)
    out(at(1, "12:00"), "[water-break gif]", *water)
    out(at(1, "15:00"), "[water-break gif]", *water)
    inbound(at(1, "15:10"), "couldn't make it monday. i'll go tomorrow at 6 for sure")
    out(at(1, "15:10", 35), "alr, tomorrow at 6", *reply)

    # Day 2: the commitment comes due; Cued sends the standing ping and nothing else
    out(at(2, "09:00"), "[water-break gif]", *water)
    add("tick_silent", at(2, "17:40"), reason="nothing new since the morning; the gym ping will cover it",
        text="heartbeat looked and stayed silent: nothing new since the morning; the gym ping will cover it")
    out(at(2, "18:00"), "gym time sam", "reminder", "program gym ping (code clock, model wording)", "reminder")
    add("tick_silent", at(2, "19:10"), reason="unanswered proactive within 180 min",
        text="heartbeat looked and stayed silent: unanswered proactive within 180 min")
    add("tick_silent", at(2, "21:05"), reason="quiet_hours_standing", text="heartbeat looked and stayed silent: quiet_hours_standing")

    # Day 3: the team types the follow-up; the session then happens
    add("tick_silent", at(3, "08:55"), reason="quiet_hours_standing", text="heartbeat looked and stayed silent: quiet_hours_standing")
    out(at(3, "09:30"), "did the workout actually happen yesterday?", "human", "typed by the Cued team", "admin")
    inbound(at(3, "09:41"), "no, got busy with a lab report")
    out(at(3, "09:41", 30), "alr, no stress. today or tomorrow, ur call", *reply)
    inbound(at(3, "19:30"), "ok heading to the gym now")
    out(at(3, "19:30", 30), "[workout card: full body · thu]", "card", "workout card", "workout_card")
    add("session_start", at(3, "19:45"), session_id=1, template="full_body", text="card session opened: full_body")
    for i, (name, wt) in enumerate([("leg press", 140), ("chest press", 70), ("lat pulldown", 80)]):
        for s in range(3):
            add("set", at(3, f"19:{50 + i * 3 + s}"), session_id=1, text=f"{name}: {wt}.0 x 10", source="card")
    add("activity", at(3, "19:46"), signal="card_open", count=2, last_at=at(3, "20:20"), text="card_open x2")
    add("session_end", at(3, "20:30"), session_id=1, template="full_body", status="done", sets_done=9,
        volume_lb=8700, pr_count=0, closed_via="finish", text="card session done: full_body, 9 sets")
    out(at(3, "20:30", 10), "full body done. 9 sets, 8,700 lb moved", "card", "session summary (code template)",
        "workout_summary")

    # Day 4: a weigh-in, then silence
    inbound(at(4, "08:15"), "weighed in at 181")
    add("weigh_in", at(4, "08:15", 20), weight_lbs=181.0, text="weigh-in: 181.0 lb")
    out(at(4, "08:15", 40), "181, logged. same time next week", *reply)
    for d in range(4, 13):
        for hh in ("12:00", "15:00"):
            out(at(d, hh), "[water-break gif]", *water)
        add("tick_silent", at(d, "10:30"), reason="skipped:backoff quiet user, last look 9.5h ago, no engagement since",
            text="heartbeat looked and stayed silent: skipped:backoff quiet user")
        if d in (4, 7, 9, 11):     # fri, mon, wed, fri
            out(at(d, "18:00"), "gym time", "reminder", "program gym ping (code clock, model wording)", "reminder")
    out(at(6, "10:45"), "haven't heard from u in a couple days, all good?",
        "heartbeat", "heartbeat (model decided to speak)", "heartbeat")
    out(at(10, "18:00", 30), "been a min. still want the water pings? 👍 and they stay, say stop and they're gone",
        "reminder_checkin", "quiet check-in (code template)", "reminder_checkin")

    ev.sort(key=lambda e: (e["t"], 0 if e["kind"] == "signup" else 1))
    for i, e in enumerate(ev):
        e["id"] = f"e{i:05d}"
    _attach_outcomes(ev)
    return {
        "schema": SCHEMA,
        "thread_id": "synthetic",
        "synthetic": True,
        "exported_at": at(13, "12:00"),
        "tz": "America/Los_Angeles",
        "user": {
            "name": "Sam", "signup_at": at(0, "18:00"), "setup_completed_at": at(0, "18:10"),
            "onboarding_step": 3, "channel": "imessage", "opted_out": False,
            "form": {"name": "Sam", "age": 19, "gender": "male", "occupation": "student",
                     "goal": "fat_loss", "biggest_obstacle": "consistency", "experience": "none",
                     "equipment": "full_gym", "diet": "omnivore"},
            "setup": {"height_ft": 5, "height_in": 9, "weight_lbs": 182, "workout_time": "18:00",
                      "workout_days": "mon,wed,fri", "wake_time": "08:30", "sleep_time": "00:30"},
            "targets": {"calories": 2200, "protein_g": 150, "source": "computed"},
            "program": {"split": "full_body", "level": "beginner", "days": ["mon", "wed", "fri"]},
            "usual_gym_time": "18:00", "wake_time": "08:30", "training_days": ["mon", "wed", "fri"],
        },
        "events": ev,
        "counts": _counts(ev),
        "limits": tl.LIMITS,
    }


if __name__ == "__main__":
    tl.save_json(tl.FIXTURE, build())
    print(f"wrote {tl.FIXTURE}")
