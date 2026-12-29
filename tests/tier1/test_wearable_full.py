"""Everything the watch sends, kept at the sync and put in front of the coach (WEARABLE_FULL_ENABLED, wearable_full.py).

Founder, 2026-12-29: "lets give it all the info that google health currently gives us". Off for everyone, on for the
trial list. The payload shapes below are the live ones read off his account that day (Fitbit Air), with made-up
numbers: a stages night with short awakenings, a nap, the daily types, the rollups and a walk the watch recorded.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

import config
import trial
from tests.factories import make_user
from tests.tier1.test_google_health_sync import _API, _cfg, _connected, _d, _rfc  # noqa: F401 (_cfg: autouse)

TZ = ZoneInfo("America/Los_Angeles")


def _off() -> str:
    return f"{int(datetime.now(TZ).utcoffset().total_seconds())}s"


def _stage(t, a, b):
    return {"type": t, "startTime": _rfc(a), "endTime": _rfc(b), "startUtcOffset": _off(), "endUtcOffset": _off()}


def _night(day_before: str, day: str) -> dict:
    """In bed 4:00am, asleep, awake 6:10–6:32 (22 min), up 9:40am. 300 asleep of 340."""
    return {
        "name": None, "type": "STAGES",
        "interval": {"startTime": _rfc(f"{day}T04:00:00"), "endTime": _rfc(f"{day}T09:40:00"),
                     "startUtcOffset": _off(), "endUtcOffset": _off()},
        "metadata": {"stagesStatus": "SUCCEEDED", "processed": True, "mainSleep": True},
        "summary": {"minutesInSleepPeriod": "340", "minutesAsleep": "300", "minutesAwake": "40",
                    "minutesToFallAsleep": "4", "minutesAfterWakeUp": "0",
                    "stagesSummary": [{"type": "AWAKE", "minutes": "40", "count": "3"},
                                      {"type": "LIGHT", "minutes": "180", "count": "9"},
                                      {"type": "DEEP", "minutes": "60", "count": "4"},
                                      {"type": "REM", "minutes": "60", "count": "4"},
                                      {"type": "REM", "minutes": "60", "count": "4"}]},   # it can come twice over
        "stages": [_stage("AWAKE", f"{day}T04:00:00", f"{day}T04:06:00"),
                   _stage("LIGHT", f"{day}T04:06:00", f"{day}T04:20:00"),
                   _stage("DEEP", f"{day}T04:20:00", f"{day}T05:00:00"),
                   _stage("REM", f"{day}T05:00:00", f"{day}T05:30:00"),
                   _stage("DEEP", f"{day}T05:30:00", f"{day}T05:50:00"),
                   _stage("AWAKE", f"{day}T06:10:00", f"{day}T06:32:00"),
                   _stage("LIGHT", f"{day}T06:32:00", f"{day}T09:40:00")],
        "shortAwakenings": [_stage("LIGHT", f"{day}T07:00:00", f"{day}T07:01:00")] * 9,
    }


def _nap(day: str) -> dict:
    return {"name": None, "type": "CLASSIC",
            "interval": {"startTime": _rfc(f"{day}T14:00:00"), "endTime": _rfc(f"{day}T14:45:00"),
                         "startUtcOffset": _off(), "endUtcOffset": _off()},
            "metadata": {"nap": True, "processed": True},
            "summary": {"minutesInSleepPeriod": "45", "minutesAsleep": "40", "minutesAwake": "5"}}


class _FullAPI(_API):
    def __init__(self):
        super().__init__()
        self.sleep = [_night(_d(-1), _d(0)), _night(_d(-2), _d(-1)), _nap(_d(-1))]
        self.calls: list[str] = []
        self.broken: set[str] = set()

    def install(self, monkeypatch):
        super().install(monkeypatch)
        from integrations import google_health as gh

        def reader(name, value):
            def fn(tok, s, e):
                self.calls.append(name)
                if name in self.broken:
                    raise gh.HealthAPIError(500, name, "boom")
                return value
            return fn
        today = _d(0)
        for name, value in {
            "get_hrv_detail_by_day": {today: {"avg": 41.0, "deep": 33.0, "non_rem_hr": 55}},
            "get_breathing_by_day": {today: 14.6},
            "get_breathing_by_stage": {today: {"deep": 13.9, "light": 14.4, "rem": 15.8, "all": 14.6}},
            "get_oxygen_by_day": {today: {"avg": 95.8, "low": 93.1, "high": 99.2}},
            "get_skin_temp_by_day": {today: {"vs_usual": -0.41, "usual_spread": 0.28}},
            "get_vo2_by_day": {},
            "get_hr_zones_by_day": {today: [["light", 35, 112], ["moderate", 113, 138], ["vigorous", 139, 170],
                                            ["peak", 171, 220]]},
            "get_day_rollups": {today: {"distance_km": 4.12, "active_min": {"light": 25, "moderate": 9},
                                        "sitting_min": 240, "hr": {"low": 52, "avg": 68, "high": 141},
                                        "hr_zone_min": {"light": 600, "moderate": 17},
                                        "azm": {"fat_burn": 14, "cardio": 0, "peak": 0}}},
            "get_workouts_by_day": {today: [{"type": "walking", "name": "Walk", "start": _rfc(f"{today}T07:10:00"),
                                             "end": _rfc(f"{today}T07:52:00"), "active_min": 42, "km": 3.05,
                                             "avg_hr": 108, "pace_min_km": 13.8, "cal": 280}]},
            "get_body_fat_by_day": {},
        }.items():
            monkeypatch.setattr(gh, name, reader(name, value))
        return self


@pytest.fixture
def on(monkeypatch):
    """The switch as production has it (off), the made-up user on the trial list."""
    monkeypatch.setattr(config, "WEARABLE_FULL_ENABLED", False)
    monkeypatch.setattr(config, "WEARABLE_FULL_BACKFILL_DAYS", 9)

    def put(user):
        monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({user.id}))
        return user
    return put


def test_the_switch_is_off_for_everyone_and_waits_on_the_list():
    assert "WEARABLE_FULL_ENABLED" in trial.SWITCHES and "WEARABLE_FULL_ENABLED" in trial.SUITE_PREDATES


def test_a_night_is_read_whole_from_the_record_the_sleep_call_already_returns():
    from integrations.google_health import sleep_detail
    det = sleep_detail(_night(_d(-1), _d(0)))
    assert det["in_bed"] == 340 and det["asleep"] == 300 and det["to_fall_asleep"] == 4
    assert det["stages"] == {"awake": {"min": 40, "count": 3}, "light": {"min": 180, "count": 9},
                             "deep": {"min": 60, "count": 4}, "rem": {"min": 60, "count": 4}}
    assert det["first_after"] == {"deep": 20, "rem": 60}              # the first of each, not the last
    assert [m for _a, _b, m in det["awake_stretches"]] == [6, 22]      # five minutes or more
    assert det["short_wakes"] == 9


def test_the_list_gets_everything_kept_and_reaches_back_the_first_time(db, monkeypatch, on):
    from integrations import google_health_sync as ghs
    from models import WearableDay
    me = on(make_user(db))
    _connected(db, me.id, meta={"first_sync_done": True})
    api = _FullAPI().install(monkeypatch)

    ghs.sync_user(me.id)
    assert api.windows[0] == (_d(-8), _d(0))                           # the full read's first look back (9 days)
    db.expire_all()
    det = db.query(WearableDay).filter_by(user_id=me.id, day=_d(0)).one().detail
    assert det["sleep"]["stages"]["deep"] == {"min": 60, "count": 4}
    assert det["spo2"]["avg"] == 95.8 and det["breathing_by_stage"]["rem"] == 15.8 and det["hrv"]["deep"] == 33.0
    assert det["skin_temp"]["vs_usual"] == -0.41 and det["distance_km"] == 4.12 and det["azm"]["fat_burn"] == 14
    assert det["workouts"][0]["name"] == "Walk"
    assert db.query(WearableDay).filter_by(user_id=me.id, day=_d(-1)).one().detail["naps"][0]["asleep"] == 40

    api.windows.clear()
    ghs.sync_user(me.id)
    assert api.windows == [(_d(-1), _d(0))]                            # then the usual two days


def test_one_type_failing_leaves_the_rest_and_the_daily_row(db, monkeypatch, on):
    from integrations import google_health_sync as ghs
    from models import WearableDay
    me = on(make_user(db))
    _connected(db, me.id)
    api = _FullAPI().install(monkeypatch)
    api.broken = {"get_oxygen_by_day", "get_day_rollups"}

    out = ghs.sync_user(me.id)
    assert "error" not in out
    db.expire_all()
    row = db.query(WearableDay).filter_by(user_id=me.id, day=_d(0)).one()
    assert row.sleep_minutes == 300 and row.steps == 4210
    assert "spo2" not in row.detail and "distance_km" not in row.detail and row.detail["breathing"] == 14.6


def test_someone_not_on_the_list_is_synced_and_shown_what_they_were_before(db, monkeypatch, on):
    from integrations import google_health_sync as ghs
    from models import WearableDay, get_session
    on(make_user(db))
    other = make_user(db)
    _connected(db, other.id)
    api = _FullAPI().install(monkeypatch)

    ghs.sync_user(other.id)
    assert api.calls == [] and api.windows[0] == (_d(-4), _d(0))      # no new calls, the usual first window
    db.expire_all()
    assert all(r.detail is None for r in db.query(WearableDay).filter_by(user_id=other.id))
    s = get_session()
    try:
        block = ghs.wearable_context(s.get(type(other), other.id), s)
    finally:
        s.close()
    assert block.startswith("## WEARABLE (fitbit)\nlast night: 5h00m") and "stages" not in block


def test_the_coach_sees_the_whole_night_the_day_the_two_weeks_and_the_pattern(db, monkeypatch, on):
    from integrations import google_health_sync as ghs
    from models import get_session, User
    me = on(make_user(db))
    _connected(db, me.id)
    _FullAPI().install(monkeypatch)
    ghs.sync_user(me.id)

    s = get_session()
    try:
        block = ghs.wearable_context(s.get(User, me.id), s)
    finally:
        s.close()
    assert block.startswith("## WEARABLE (fitbit)\nEverything their watch sends")
    assert "fell asleep 4:00am, up 9:40am. 5h00m asleep of 5h40m in bed (88%)" in block
    assert "deep 1h00m (20%), REM 1h00m (20%), awake 40m" in block
    assert "First deep 20 min after lying down" in block
    assert "6:10am–6:32am (22m)" in block and "9 brief stirs" in block and "took 4m to fall asleep" in block
    assert "breathing 14.6/min (deep 13.9, light 14.4, REM 15.8)" in block and "blood oxygen 95.8% (93.1–99.2)" in block
    assert "skin temperature 0.4°C below their usual" in block
    assert "2:00pm–2:45pm, 40m asleep" in block                        # yesterday's nap
    assert "recorded by the watch: Walk 7:10am–7:52am: 42 min, 3.05 km, 13:48 per km" in block
    assert "heart rate above their light zone: moderate 17m" in block
    assert "light 35–112, moderate 113–138, vigorous 139–170, peak 171+" in block
    assert "The last 2 nights, by the morning each ended" in block and "answer from all of it" in block


def _row(day, start, end, mins, **kw):
    return SimpleNamespace(day=day, sleep_start=start, sleep_end=end, sleep_minutes=mins, steps=kw.get("steps"),
                           calories_out=None, active_minutes=None, resting_hr=kw.get("rhr"), hrv_rmssd=kw.get("hrv"),
                           sleep_efficiency=None, detail=kw.get("detail"))


def test_the_pattern_reads_bedtimes_across_midnight_and_names_the_missing_nights():
    import wearable_full
    user = SimpleNamespace(id=1, user_timezone="America/Los_Angeles")
    ref = datetime(2026, 12, 29, 22, 0, tzinfo=timezone.utc)           # 2pm Pacific
    utc = lambda s: datetime.fromisoformat(s)                          # noqa: E731
    rows = [
        _row("2026-12-25", utc("2026-12-25T07:58:00"), utc("2026-12-25T15:58:00"), 480),   # 11:58pm–7:58am
        _row("2026-12-26", utc("2026-12-26T09:00:00"), utc("2026-12-26T17:00:00"), 480),   # 1:00am–9:00am
        _row("2026-12-28", utc("2026-12-28T13:00:00"), utc("2026-12-28T18:00:00"), 300),   # 5:00am–10:00am
        _row("2026-12-29", utc("2026-12-29T12:00:00"), utc("2026-12-29T18:00:00"), 360),   # 4:00am–10:00am
    ]
    block = wearable_full.render(user, rows, SimpleNamespace(updated_at=ref.replace(tzinfo=None) - timedelta(minutes=5)),
                                 ref=ref)
    assert "fell asleep between 11:58pm and 5:00am, usually around 2:30am" in block
    assert "asleep 6h45m a night on average; shortest 5h00m (Mon 12/28), longest 8h00m" in block
    assert "- Sun 12/27: nothing recorded" in block and "nothing recorded on 1 of the 5 nights (Sun 12/27)" in block
    assert "The last 5 nights" in block and "Thu 12/24" not in block    # the table starts where their watch does
    assert "Last night (ended Tue 12/29)" in block


def test_last_night_not_in_yet_says_so_and_shows_the_most_recent_one():
    import wearable_full
    user = SimpleNamespace(id=1, user_timezone="America/Los_Angeles")
    ref = datetime(2026, 12, 29, 18, 0, tzinfo=timezone.utc)
    rows = [_row("2026-12-28", datetime(2026, 12, 28, 8), datetime(2026, 12, 28, 16), 450)]
    block = wearable_full.render(user, rows, SimpleNamespace(updated_at=None), ref=ref)
    assert "Last night's sleep has not come in from the watch yet. The most recent night (ended Mon 12/28)" in block
    assert "- Tue 12/29" not in block                                  # today is not a missing night yet
