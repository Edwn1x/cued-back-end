"""
Tier-2 (live) anchors: the coach saves a stay with its time zone, and a trip coming up as a stay with dates.

User 110, 2026-12-10: six weeks in Vietnam saved with no clock. User 128, same day: "I have a trip jan 11 - jan 20th"
saved as a one-day calendar entry.
Run: python3 -m pytest tests/tier2/test_place_clock_live.py --run-tier2 -q -p no:cacheprovider -s
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.tier2


@pytest.fixture
def live(monkeypatch):
    import agent_tools
    import config
    import sms
    import where
    saved = Path(os.getenv("CUED_PROD_FLAGS_JSON", "~/.cache/cued/prod_flags.json")).expanduser()
    if saved.exists():
        for k, v in json.loads(saved.read_text()).items():
            if hasattr(config, k) and isinstance(getattr(config, k), bool):
                monkeypatch.setattr(config, k, str(v).lower() == "true")
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "IMESSAGE_CHANNEL_ENABLED", "CURRENT_PLACE_ENABLED", "PLACE_CLOCK_ENABLED", "REMINDERS_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "SIDECAR_URL", "http://sidecar.test:8080")
    monkeypatch.setattr(where, "_geocode_for", lambda user_id, city: None)
    seen = {"tools": []}
    for name, handler in list(agent_tools._HANDLERS.items()):
        def spy(user_id, tool_input, *, message_id=None, _h=handler, _n=name):
            out = _h(user_id, tool_input, message_id=message_id)
            seen["tools"].append((_n, dict(tool_input or {}), str(out)[:110]))
            return out
        monkeypatch.setitem(agent_tools._HANDLERS, name, spy)
    monkeypatch.setattr(sms, "_send_single", lambda phone, body: "SM1")
    monkeypatch.setattr(sms, "_send_imessage", lambda phone, body, reply_to=None: "PH1")
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    return seen


def _turns(db, user_kw, texts):
    from agent_loop import run_agent_loop
    from models import get_session, User
    from tests.factories import make_user
    from datetime import datetime, timedelta, timezone
    from models import Message
    u = make_user(db, **user_kw)
    s = get_session()
    out = []
    try:
        for i, t in enumerate(texts):
            # the thread as production writes it: their text, then the reply (the confirm gate reads these rows)
            # stamped at the real moment: the gate looks for a reply written AFTER it asked
            db.add(Message(user_id=u.id, direction="in", body=t, message_type="freeform",
                           created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
            db.commit()
            reply = run_agent_loop(s.get(User, u.id), t, "freeform", message_id=f"turn-{i}")
            out.append(reply)
            db.add(Message(user_id=u.id, direction="out", body=reply or "", message_type="freeform",
                           created_at=datetime.now(timezone.utc).replace(tzinfo=None)))
            db.commit()
            s.expire_all()
    finally:
        s.close()
    return u, out


SUE = dict(name="sue", onboarding_step=3, preferred_channel="imessage", equipment="full_gym", occupation_kind="student",
           school="brown university", place_id="other", height_ft=5, height_in=0, weight_lbs=118, age=25, gender="female",
           goal="fat_loss", calorie_target=1700, protein_target=118, user_timezone="America/New_York")


@pytest.mark.parametrize("run", [1, 2])
def test_a_long_stay_abroad_is_saved_with_its_clock(db, live, run):
    from models import User
    u, replies = _turns(db, SUE, ["im on the plane to vietnam rn, ill be there until jan 26", "yup"])
    db.expire_all()
    row = db.get(User, u.id)
    print(f"\n[CLOCK run {run}] tz={row.user_timezone} place={row.current_place}\n  tools={[t for t in live['tools'] if t[0] in ('set_current_place', 'log_event')]}\n  replies={replies}")
    calls = [t for t in live["tools"] if t[0] == "set_current_place"]
    assert calls and all((c[1].get("timezone") or "").startswith("Asia/") for c in calls), "the stay was saved without its time zone"
    assert row.user_timezone == "Asia/Ho_Chi_Minh" and (row.current_place or {}).get("until") == "2027-01-26"


KATE = dict(name="kate", onboarding_step=3, preferred_channel="imessage", equipment="limited_gym", occupation_kind="student",
            school="berkeley city college", place_id="other", height_ft=5, height_in=5, weight_lbs=125, age=18, gender="female",
            goal="muscle_building", calorie_target=1900, protein_target=115, user_timezone="America/Los_Angeles")


@pytest.mark.parametrize("run", [1, 2])
def test_a_trip_coming_up_is_saved_as_a_stay_with_both_dates(db, live, run):
    from datetime import date
    from models import User
    year = date.today().year + (1 if date.today() > date(date.today().year, 1, 11) else 0)
    u, replies = _turns(db, KATE, [f"also know that I have a trip to tokyo jan 11 - jan 20th", "yes"])
    db.expire_all()
    row = db.get(User, u.id)
    print(f"\n[TRIP run {run}] tz={row.user_timezone} place={row.current_place}\n  tools={[t for t in live['tools'] if t[0] in ('set_current_place', 'log_event')]}\n  replies={replies}")
    cur = row.current_place or {}
    assert cur.get("from") == f"{year}-01-11" and cur.get("until") == f"{year}-01-20", "the trip is not on file as a stay with both dates"
    assert cur.get("timezone") == "Asia/Tokyo" and row.user_timezone == "America/Los_Angeles"       # nothing moves until it starts
