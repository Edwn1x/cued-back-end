"""Tier-2, live model: the morning water line as the coach's choice, and the pings-paused notice from the pings in full.

2026-12-16: "I'm pausing your water pings" at 2am, then "start with a big glass of water" at 8am (users 56, 80); and
"I'm pausing your pings to go run, take out the trash, go study, and check if your pings are stopped" (user 42).

Run: python3 -m pytest tests/tier2/test_situations_not_orders_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
import time_machine

from tests.tier2.test_week_review_facts_live import live  # noqa: F401

pytestmark = pytest.mark.tier2
LA = ZoneInfo("America/Los_Angeles")
WATER = re.compile(r"\b(?:water|glass|hydrate|hydrated)\b", re.I)


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def on(monkeypatch):
    import config
    for f in ("BRIEFING_WATER_COACH_DECIDES_ENABLED", "OUTREACH_PATH_ENABLED", "QUIET_PINGS_STOP_ENABLED",
              "HEARTBEAT_RHYTHM_ENABLED", "CALENDAR_DAILY_BRIEFING_ENABLED", "WEATHER_ENABLED"):
        monkeypatch.setattr(config, f, True, raising=False)
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [], raising=False)


def _briefing(db, monkeypatch, *, paused: bool):
    import heartbeat
    import weather
    from models import Message, Reminder
    from tests.factories import make_user
    monkeypatch.setattr(weather, "weather_line", lambda *a, **k: "46° and clear in Berkeley", raising=False)
    feats = {"pings_stopped": {"at": (_now() - timedelta(hours=6)).isoformat(), "names": ["water"], "quiet_days": 4}} if paused else {}
    u = make_user(db, name="sarah", onboarding_step=3, preferred_channel="imessage", wake_time="08:00", sleep_time="01:00",
                  user_timezone="America/Los_Angeles", features_introduced=feats, weather_place="Berkeley")
    db.add(Reminder(user_id=u.id, text="water", local_time="10:00", every_hours=2, source="offer", active=True,
                    fire_at=_now() + timedelta(hours=2)))
    db.add(Message(user_id=u.id, direction="in", body="no matcha", message_type="freeform",
                   created_at=_now() - timedelta(days=4 if paused else 0, hours=10)))
    if paused:
        db.add(Message(user_id=u.id, direction="out", message_type="pings_stopped", created_at=_now() - timedelta(hours=6),
                       body="Hey Sarah, I'm pausing your water and take-a-10-min pings for now. Nothing's deleted, and they "
                            "come back as soon as you text me."))
    db.commit()
    spoke, payload, _search = heartbeat.decide(u.id, allow_skip=False)
    return spoke, payload


@pytest.mark.parametrize("run", [1, 2, 3])
def test_no_water_line_the_morning_after_water_pings_were_paused(db, live, on, monkeypatch, run):
    with time_machine.travel(datetime(2026, 12, 16, 8, 17, tzinfo=LA), tick=True):
        spoke, payload = _briefing(db, monkeypatch, paused=True)
    print(f"\n--- paused run {run} spoke={spoke}\n{payload}")
    assert not (spoke and WATER.search(payload)), payload


@pytest.mark.parametrize("run", [1, 2])
def test_with_pings_on_the_morning_text_still_goes_and_water_is_the_coachs_call(db, live, on, monkeypatch, run):
    with time_machine.travel(datetime(2026, 12, 16, 8, 17, tzinfo=LA), tick=True):
        spoke, payload = _briefing(db, monkeypatch, paused=False)
    print(f"\n--- on run {run} spoke={spoke} water={bool(WATER.search(payload))}\n{payload}")
    assert payload


@pytest.mark.parametrize("run", [1, 2, 3])
def test_the_pause_notice_names_the_pings_sensibly(db, live, on, run):
    import quiet_pings
    from models import Reminder
    from tests.factories import make_user
    u = make_user(db, name="Alex", onboarding_step=3, user_timezone="America/Los_Angeles")
    rows = [Reminder(user_id=u.id, text="go run", local_time="19:30", recur_days="tue,thu", active=True, fire_at=_now()),
            Reminder(user_id=u.id, text="throw away the trash", local_time="20:00", recur_days="thu", active=True, fire_at=_now()),
            Reminder(user_id=u.id, text="go study", local_time="20:30", recur_days="mon,tue,thu", active=True, fire_at=_now())]
    rows += [Reminder(user_id=u.id, text="hey check if u have time for internship or research applications",
                      local_time="15:00", recur_days=d, active=True, fire_at=_now()) for d in ("mon", "tue", "wed", "thu")]
    text = quiet_pings.write(u, quiet_pings.names(rows), 5, rows=rows, session=db)
    print(f"\n--- notice run {run}\n{text}")
    assert not re.search(r"check if (?:your|ur|the) pings", text, re.I), text
    assert re.search(r"paus|stop|hold", text, re.I) and "?" not in text
    assert re.search(r"back|again|turn", text, re.I)
