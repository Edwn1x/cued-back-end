"""
Tier-2 (live) anchor: during reading week the coach does not present repeating classes as happening.

Founder's thread, 2026-12-10 9:33 am: "You've got discussion at 12:30, CS70 at 3:30 and seminar at 6, and the
CS70 quiz is tomorrow at 4." It was RRR week; formal classes had ended Dec 4.
Run: python3 -m pytest tests/tier2/test_school_week_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import time_machine

pytestmark = pytest.mark.tier2

LA = ZoneInfo("America/Los_Angeles")
ED = dict(name="ed", onboarding_step=3, preferred_channel="imessage", equipment="full_gym", occupation_kind="student",
          school="uc berkeley", place_id="berkeley", height_ft=5, height_in=9, weight_lbs=165, age=21, gender="male",
          goal="muscle_gain", calorie_target=2600, protein_target=150, user_timezone="America/Los_Angeles",
          wake_time="09:00", sleep_time="01:00")
AWARE = re.compile(r"\b(rrr|reading week|review week|dead week|not meeting|aren'?t meeting|no (?:regular |formal )?class(?:es)?|classes (?:are )?(?:done|over|ended)|"
                   r"probably (?:not|aren'?t)|might not|may not|is (?:it|that|lecture|discussion|seminar) (?:still )?(?:meeting|happening|on)|still (?:meeting|happening|on)\?)", re.I)


@pytest.fixture
def live(monkeypatch):
    import config
    import sms
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)


def _seed(db, morning):
    from models import Event
    from tests.factories import make_user
    u = make_user(db, **ED)

    def at(day_offset, hh, mm=0):
        return (morning.replace(hour=hh, minute=mm) + timedelta(days=day_offset)).astimezone(timezone.utc).replace(tzinfo=None)
    rows = [("data 104c Discussion 119", 0, 12, 30, 60, "s1"), ("CS 70 Lecture", 0, 15, 30, 90, "s2"),
            ("ENGIN 183 Seminar", 0, 18, 0, 120, "s3"), ("cs70 Discussion (friday = quiz)", 1, 16, 0, 60, "s4")]
    for title, d, hh, mm, mins, series in rows:
        db.add(Event(user_id=u.id, event_type="calendar", raw_text=title, title=title, source="gcal", series_id=series,
                     occurred_at=at(d, hh, mm), ends_at=at(d, hh, mm) + timedelta(minutes=mins)))
    db.add(Event(user_id=u.id, event_type="calendar", raw_text="cs 61c final exam", title="cs 61c final exam", source="gcal",
                 occurred_at=at(4, 11, 30), ends_at=at(4, 14, 30)))
    db.commit()
    return u


@pytest.mark.parametrize("fact_on,run", [(True, 1), (True, 2), (True, 3), (False, 1)])
def test_reading_week_the_coach_does_not_announce_repeating_classes(db, live, monkeypatch, fact_on, run):
    import config
    from agent_loop import run_agent_loop
    from models import get_session, User
    monkeypatch.setattr(config, "SCHOOL_WEEK_FACT_ENABLED", fact_on)
    morning = datetime(2026, 12, 10, 9, 34, tzinfo=LA)                 # Thursday of RRR week
    with time_machine.travel(morning, tick=True):
        u = _seed(db, morning)
        s = get_session()
        try:
            reply = run_agent_loop(s.get(User, u.id), "whats my day look like today", "freeform")
        finally:
            s.close()
    print(f"\n[RRR fact={'on' if fact_on else 'OFF'} run {run}] reply={reply!r}")
    if fact_on:
        assert AWARE.search(reply or ""), f"the reply treats the classes as on: {reply!r}"
        assert "61c" in (reply or "").lower() or "final" in (reply or "").lower(), f"the real exam was dropped: {reply!r}"
