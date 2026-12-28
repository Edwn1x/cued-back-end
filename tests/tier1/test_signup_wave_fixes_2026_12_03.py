"""
Fixes from the 2026-12-03 LinkedIn sign-up wave (users 102–104) and user 32's poll tap.

1. A student at a NON-Berkeley school hears "canvas", not "bcourses" (user 104, Harvey Mudd:
   "I have canvas, not bcourses"). No school on file keeps the Berkeley default.
2. The program brief's "·" and "→" transliterate for SMS (629 chars went out as 10 UCS-2 segments).
3. A poll vote on an EARLIER day's poll carries when the poll was asked (user 32 tapped "done"
   at 15:39 on the previous evening's "squats + pushups happen?" and the workout was logged for today).
4. The onboarding friend has no meal / lift / night of their own to report ("hbu" → "good, just
   ate after lifting lol." was invented).
5. The sleep ask says "sleep", never "crash" (founder, 2026-12-03).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from tests.factories import make_user


# ── 1. canvas vs bcourses ─────────────────────────────────────────────────────

def _u(**kw):
    base = dict(occupation=None, school=None, year=None)
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.parametrize("occupation, school, canvas", [
    ("student at harvey mudd college", "harvey mudd college", True),   # user 104
    ("student at ucsb", "ucsb", True),                                # user 103
    ("student at ucsb", None, True),                                  # the school only in the occupation row
    ("student at uc berkeley", "uc berkeley", False),                 # user 102
    ("cs student at berkeley", None, False),
    ("student", None, False),                                         # no school named: Berkeley assumed
    ("student at cal poly", "cal poly", True),                        # "cal" alone is Berkeley; cal poly isn't
    ("nurse", None, False),                                           # not a student: no feed step at all
    ("student at sjsu, works as barista", None, True),
])
def test_uses_canvas_reads_the_school(occupation, school, canvas):
    from connect_offers import uses_canvas, bcourses_step_text, bcourses_offer_text, \
        STEP_CANVAS, STEP_BCOURSES, OFFER_CANVAS, OFFER_BCOURSES
    u = _u(occupation=occupation, school=school)
    assert uses_canvas(u) is canvas
    assert bcourses_step_text(u) == (STEP_CANVAS if canvas else STEP_BCOURSES)
    assert bcourses_offer_text(u) == (OFFER_CANVAS if canvas else OFFER_BCOURSES)


def test_canvas_copy_never_says_bcourses():
    from connect_offers import STEP_CANVAS, OFFER_CANVAS
    for t in (STEP_CANVAS, OFFER_CANVAS):
        assert "bcourses" not in t.lower() and "Canvas" in t and "calendar feed" in t


def test_directive_step_for_a_mudd_student_says_canvas():
    from connect_offers import _directive_text, STEP_CANVAS, STEP_BCOURSES, OFFER_BCOURSES
    mudd = _u(occupation="student at harvey mudd college", school="harvey mudd college")
    cal = _u(occupation="student at uc berkeley", school="uc berkeley")
    assert _directive_text("offer_text", "bcourses", OFFER_BCOURSES, "next:", user=mudd) == f"next: {STEP_CANVAS}"
    assert _directive_text("offer_text", "bcourses", OFFER_BCOURSES, "next:", user=cal) == f"next: {STEP_BCOURSES}"


def test_the_offer_action_picks_canvas_for_a_named_school(db, monkeypatch):
    import config
    import connect_offers as co
    monkeypatch.setattr(config, "CONNECT_OFFER_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "BCOURSES_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "GCAL_ENABLED", False, raising=False)
    monkeypatch.setattr(config, "GOOGLE_HEALTH_ENABLED", False, raising=False)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    mudd = make_user(db, occupation="student at harvey mudd college", school="harvey mudd college",
                     activated_at=now - timedelta(days=2), created_at=now - timedelta(days=3))
    cal = make_user(db, occupation="student", activated_at=now - timedelta(days=2), created_at=now - timedelta(days=3))
    kinds = {a[1]: a[2] for a in co.first_offer_candidates(db, mudd, offers={})}
    assert kinds["bcourses"] == co.OFFER_CANVAS
    kinds = {a[1]: a[2] for a in co.first_offer_candidates(db, cal, offers={})}
    assert kinds["bcourses"] == co.OFFER_BCOURSES


# ── 2. SMS transliteration ────────────────────────────────────────────────────

LIVE_BRIEF = ("ok sarngini, here's ur program. wed upper · fri lower · sat upper · sun lower at 8am. 4 days → "
              "upper/lower: every muscle gets hit twice a week, which is the sweet spot for 4 days\n"
              "how it moves: 3x10-12. hit every rep on every set → the weight goes up next time (the card "
              "already knows). miss reps → same weight, get the reps first.")


def test_program_brief_separators_land_in_gsm7():
    from sms_encoding import normalize_for_sms, residual_non_gsm, estimate_segments
    out = normalize_for_sms(LIVE_BRIEF)
    assert "·" not in out and "→" not in out
    assert "wed upper - fri lower" in out and "every set -> the weight" in out
    assert residual_non_gsm(out) == []
    enc, segs = estimate_segments(out)
    assert enc == "GSM-7" and segs <= 3
    enc_before, segs_before = estimate_segments(LIVE_BRIEF)
    assert enc_before == "UCS-2" and segs_before > segs


# ── 3. a vote names the poll's day when it wasn't today ───────────────────────

def _poll_row(db, u, title, *, sent_at):
    from models import Message
    m = Message(user_id=u.id, direction="out", body=f'[poll "{title}" (workout today): done / not yet / skipping it]',
                message_type="poll", channel="imessage", provider_sid=f"POLL-{title}", delivery_status="sent",
                created_at=sent_at)
    db.add(m)
    db.commit()
    return m


def _local(u, dt_utc_naive):
    from zoneinfo import ZoneInfo
    return dt_utc_naive.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(u.user_timezone))


def test_vote_on_yesterdays_poll_says_asked_yesterday(db):
    import polls
    u = make_user(db, user_timezone="America/Los_Angeles")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    sent = now - timedelta(hours=20)
    row = _poll_row(db, u, "squats + pushups happen?", sent_at=sent)
    body = polls.vote_body(db, u.id, {"poll_id": row.provider_sid, "option": "done", "selected": True})
    loc = _local(u, sent)
    today = _local(u, now).date()
    days = (today - loc.date()).days
    if days == 0:
        assert body == '[picked "done" on the poll "squats + pushups happen?"]'
    else:
        when = "yesterday" if days == 1 else loc.strftime("%a").lower()
        assert body == f'[picked "done" on the poll "squats + pushups happen?", asked {when} {loc.strftime("%-I:%M%p").lower()}]'
        assert "asked" in body
    # the open-poll gate still matches the pick to its poll
    from models import Message
    db.add(Message(user_id=u.id, direction="in", body=body, message_type="freeform", channel="imessage"))
    db.commit()
    assert polls._picked(db, u.id, row) is True


def test_vote_on_a_poll_from_today_is_unchanged(db):
    import polls
    from tests.factories import midday_tz
    u = make_user(db, user_timezone=midday_tz())
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    sent = now - timedelta(minutes=3)
    row = _poll_row(db, u, "gym time today?", sent_at=sent)
    body = polls.vote_body(db, u.id, {"poll_id": row.provider_sid, "option": "5:30", "selected": True})
    assert body == '[picked "5:30" on the poll "gym time today?"]'


def test_vote_on_a_poll_from_last_week_names_the_date(db):
    import polls
    u = make_user(db, user_timezone="America/Los_Angeles")
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    sent = now - timedelta(days=9)
    row = _poll_row(db, u, "legs happen?", sent_at=sent)
    body = polls.vote_body(db, u.id, {"poll_id": row.provider_sid, "option": "done", "selected": True})
    loc = _local(u, sent)
    assert body.endswith(f', asked {loc.strftime("%b %-d").lower()} {loc.strftime("%-I:%M%p").lower()}]')


def test_unknown_poll_id_still_falls_back_to_the_wire(db):
    import polls
    u = make_user(db)
    body = polls.vote_body(db, u.id, {"poll_id": "POLL-nope", "option": "a", "title": "q?"}, fallback="raw")
    assert body == '[picked "a" on the poll "q?"]'


# ── 4 + 5. the onboarding friend's own life, and "sleep" not "crash" ─────────

def test_sleep_ask_says_sleep_not_crash(db):
    import onboarding_agent as oa
    assert "crash" not in oa.PLAIN_ASKS["wake_sleep"] and "sleep" in oa.PLAIN_ASKS["wake_sleep"]
    u = make_user(db, wake_time=None, sleep_time=None, onboarding_step=2)
    hints = dict(oa._get_missing_fields(u))
    assert "wake_sleep" in hints
    assert "roughly when r u up and when do u sleep" in hints["wake_sleep"]
    assert "never 'crash'" in hints["wake_sleep"]
    assert "when they crash" not in hints["wake_sleep"]


def test_friend_rules_ban_an_invented_meal_or_lift(db):
    import onboarding_agent as oa
    u = make_user(db, onboarding_step=2, wake_time=None, sleep_time=None)
    prompt = oa._build_system_prompt(u)
    assert "no meal, session, night's sleep or day of your own" in prompt
    assert '"hbu"' in prompt and "never a meal you just ate, a lift you just did" in prompt
