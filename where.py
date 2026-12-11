"""
Where they usually are, and where they are right now (build plan step 1.5).

Founder, 2026-12-04, on "place is their campus": "not necessarily true all the time though?" A
student goes home for break; someone graduates, transfers, starts a job. Two places, then:

  usual     the school / job on file (users.occupation_kind, school, job, place_id)
  current   where they are right now, with dates (users.current_place), when it differs

Both can be changed by the coach when the person says so, and never without a confirmation on
record: the tools stage the change through the shared confirm gate (agent_tools._confirm_gate),
the coach reflects it back, and only a call in a LATER turn commits it.

While a current place is active: person.away(user) is true, the campus defaults are not theirs
(place_profiles.uses_berkeley), the campus gym texts stop, and the weather follows them (their
usual city is put back when it ends). It lapses on its own when its date passes.

The WHERE THEY ARE block tells the coach both, and when the school calendar says a break is on
and nothing is on file, to ask where they are if the plan depends on it.
CURRENT_PLACE_ENABLED off = no block, no tools, nobody is ever "away".

A place carries its clock (PLACE_CLOCK_ENABLED). Production 2026-12-10 (user 110): six weeks in Vietnam
was saved as her current place and every clock-based text stayed on New York time, twelve hours off (a
lunch reminder at midnight, the morning briefing at 8 pm), because nothing could change a timezone. A
stay can now name its time zone. While it is active the person's clock is that zone and their standing
reminders keep their local times (lunch stays at noon, wherever noon is); when it ends, both go back.
A stay can also start in the future ("i'm away Jan 11 to 20"): it is on file as coming up, the coach
sees it, and the clock moves on the day it starts. One stay at a time, current or coming up.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone

import config

logger = logging.getLogger("cued.where")

NAME_MAX = 80
KINDS = ("student", "working", "both", "other")


def enabled() -> bool:
    return bool(getattr(config, "CURRENT_PLACE_ENABLED", False))


def _today(user) -> date:
    from zoneinfo import ZoneInfo
    try:
        tz = ZoneInfo(getattr(user, "user_timezone", None) or "America/Los_Angeles")
    except Exception:  # noqa: BLE001
        tz = ZoneInfo("America/Los_Angeles")
    return datetime.now(timezone.utc).astimezone(tz).date()


def _d(value, name: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except Exception:
        raise ValueError(f"{name} must be a date like 2027-01-12") from None


def current(user) -> dict | None:
    """Their current place when one is on file and its dates cover today, else None."""
    if not enabled():
        return None
    cur = getattr(user, "current_place", None)
    if not isinstance(cur, dict) or not cur.get("name"):
        return None
    today = _today(user)
    try:
        if cur.get("from") and date.fromisoformat(cur["from"]) > today:
            return None
        if cur.get("until") and date.fromisoformat(cur["until"]) < today:
            return None
    except Exception:  # noqa: BLE001
        return None
    return cur


def _usual(user) -> str:
    import person
    school = (getattr(user, "school", None) or "").strip()
    job = (getattr(user, "job", None) or "").strip()
    roles = person.roles(user) if person.declared(user) else frozenset()
    bits = []
    if "student" in roles:
        bits.append(f"a student at {school}" if school else "a student (school not on file)")
    if "working" in roles:
        bits.append(f"working ({job})" if job else "working")
    if not bits:
        occ = (getattr(user, "occupation", None) or "").strip()
        bits.append(occ or "not on file")
    return " and ".join(bits)


def _day(iso: str) -> str:
    return date.fromisoformat(iso).strftime("%a %b %-d")


def context_block(user) -> str | None:
    if not enabled():
        return None
    try:
        lines = ["## WHERE THEY ARE", f"- usual: {_usual(user)}"]
        cur = current(user)
        if cur:
            lines.append(f"- right now: {cur['name']}" + (f", until {_day(cur['until'])}" if cur.get("until") else "")
                         + ". They are not at their usual place: nothing about its gym, dining or campus applies "
                           "until they are back. Plan for where they are; if you don't know what they have there "
                           "(a gym, a kitchen), ask once.")
            if clock_enabled():
                lines.append(f"- their clock: {cur['timezone']} while they are there. Times you say and reminders are in that time."
                             if cur.get("timezone") else
                             "- their clock: still their usual time zone. If where they are runs on a different clock, save it "
                             "again with `timezone` so their reminders and your check-ins land at the right hours.")
        elif upcoming(user):
            nxt = upcoming(user)
            lines.append(f"- coming up: {nxt['name']}, from {_day(nxt['from'])}"
                         + (f" to {_day(nxt['until'])}" if nxt.get("until") else "")
                         + (f" (their clock moves to {nxt['timezone']} that day)" if nxt.get("timezone") else "")
                         + ". Until then they are at their usual place. Plan the days before and during it with them.")
        else:
            on = _break_now(user)
            if on:
                lines.append(f"- their school is on a break ({on}) and nothing says where they are. If the plan "
                             "depends on it, ask where they are for the break, in one line, before you assume campus.")
        lines.append("- If they say they are somewhere else for a while, or that this changed (home for break, "
                     "travelling, back on campus, graduated, new job, transferred): reflect it back and save it with "
                     "set_current_place or set_role. Both need their yes first.")
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001 — a block must never break a turn
        logger.warning("WHERE_BLOCK_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None


def _break_now(user) -> str | None:
    """'break between terms, Dec 19 to Jan 11' when today sits in a break on their school's calendar."""
    try:
        import goal_horizon
        cal = goal_horizon._calendar(user)
        today = _today(user)
        hits = [h for h in goal_horizon._between(cal, today, today) if "final" not in h]
        return hits[0] if hits else None
    except Exception:  # noqa: BLE001
        return None


# ── writes (called only after the confirm gate lets them through) ─────────────

def clock_enabled() -> bool:
    return enabled() and bool(getattr(config, "PLACE_CLOCK_ENABLED", False))


def upcoming(user) -> dict | None:
    """A stay on file that has not started yet, else None."""
    if not clock_enabled():
        return None
    cur = getattr(user, "current_place", None)
    try:
        if isinstance(cur, dict) and cur.get("name") and cur.get("from") and date.fromisoformat(cur["from"]) > _today(user):
            return cur
    except Exception:  # noqa: BLE001
        pass
    return None


def _zone(name: str | None):
    """A real IANA zone or ValueError the coach can act on."""
    from zoneinfo import ZoneInfo
    tz = (name or "").strip()
    if not tz:
        return None
    try:
        ZoneInfo(tz)
    except Exception:
        raise ValueError("timezone must be an IANA name like 'Asia/Ho_Chi_Minh' or 'America/New_York'") from None
    return tz


def _hours_apart(a: str, b: str) -> float:
    from zoneinfo import ZoneInfo
    now = datetime.now(timezone.utc)
    return (now.astimezone(ZoneInfo(b)).utcoffset() - now.astimezone(ZoneInfo(a)).utcoffset()).total_seconds() / 3600


def _clock_words(usual: str, there: str) -> str:
    h = _hours_apart(usual, there)
    if not h:
        return "same clock as their usual place"
    n = abs(h)
    return f"{n:g} hour{'' if n == 1 else 's'} {'ahead of' if h > 0 else 'behind'} their usual clock"


def _set_clock(user_id: int, tz: str, *, why: str) -> bool:
    """Move the person's clock to `tz` and re-time their standing reminders to the same local hours there."""
    from models import get_session, User
    session = get_session()
    try:
        u = session.query(User).filter(User.id == user_id).with_for_update().one()
        before = u.user_timezone or "America/Los_Angeles"
        if before == tz:
            return False
        u.user_timezone = tz
        session.commit()
    finally:
        session.close()
    moved = 0
    try:
        import reminders
        moved = reminders.rearm_for_timezone(user_id)
    except Exception as e:  # noqa: BLE001 — the clock moved; a reminder left on the old instant is logged, not fatal
        logger.warning("PLACE_CLOCK_REARM_FAILED user=%s err=%s", user_id, e)
    logger.info("PLACE_CLOCK_SET user=%s from=%s to=%s reminders_rearmed=%s why=%s", user_id, before, tz, moved, why)
    return True


def sync_clock(user_id: int) -> str | None:
    """Make the person's clock match where they are: a stay that has started and names a zone puts them on it;
    a stay that has ended (or was cleared) puts them back. Safe to call any time; returns what it did."""
    if not clock_enabled():
        return None
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        u = session.query(User).filter(User.id == user_id).with_for_update().one_or_none()
        cur = u.current_place if u is not None and isinstance(u.current_place, dict) else None
        if not cur or not cur.get("timezone"):
            return None
        today = _today(u)
        started = not cur.get("from") or date.fromisoformat(cur["from"]) <= today
        ended = bool(cur.get("until") and date.fromisoformat(cur["until"]) < today)
        active, tz_now = started and not ended, (u.user_timezone or "America/Los_Angeles")
        target = None
        if active and tz_now != cur["timezone"]:
            if not cur.get("usual_timezone"):
                cur["usual_timezone"] = tz_now                 # remembered once, the moment the clock first moves
                u.current_place = cur
                flag_modified(u, "current_place")
                session.commit()
            target = cur["timezone"]
        elif ended and cur.get("usual_timezone") and tz_now == cur["timezone"]:
            target = cur["usual_timezone"]
    except Exception as e:  # noqa: BLE001
        logger.warning("PLACE_CLOCK_SYNC_FAILED user=%s err=%s", user_id, e)
        return None
    finally:
        session.close()
    if target and _set_clock(user_id, target, why="stay started" if active else "stay ended"):
        return target
    return None


def _start_weather(user_id: int) -> None:
    """The city of a stay that was saved before it began is geocoded once, on the day it becomes current."""
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        u = session.query(User).filter(User.id == user_id).with_for_update().one_or_none()
        cur = current(u) if u is not None else None
        if not cur or not cur.get("city") or cur.get("weather_from_start") is not False:
            return
        cur = dict(cur)
        cur["weather_from_start"] = True
        u.current_place = cur
        flag_modified(u, "current_place")
        session.commit()
        city = cur["city"]
    finally:
        session.close()
    _geocode_for(user_id, city)


def sweep_clocks() -> int:
    """Every stay that names a zone, checked against today: the clock moves on the day a stay starts and moves
    back the day after it ends, whether or not the person texts that day."""
    if not clock_enabled():
        return 0
    from models import get_session, User
    session = get_session()
    try:
        ids = [uid for (uid, cur) in session.query(User.id, User.current_place).filter(User.current_place.isnot(None)).all()
               if isinstance(cur, dict) and cur.get("name")]
    finally:
        session.close()
    moved = 0
    for uid in ids:
        if sync_clock(uid):
            moved += 1
        try:
            _start_weather(uid)               # a stay saved ahead of time: the weather follows them from the day it starts
        except Exception as e:  # noqa: BLE001
            logger.warning("PLACE_WEATHER_START_FAILED user=%s err=%s", uid, e)
        try:
            settle(uid)                       # an ended stay is cleared after its clock is put back
        except Exception as e:  # noqa: BLE001
            logger.warning("PLACE_SETTLE_FAILED user=%s err=%s", uid, e)
    return moved


def _geocode_for(user_id: int, city: str):
    from weather import set_weather_location_for_user
    return set_weather_location_for_user(user_id, city)


def save_current(user_id: int, *, name: str, city: str | None, from_iso: str, until_iso: str | None,
                 tz: str | None = None) -> dict:
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        u = session.query(User).filter(User.id == user_id).with_for_update().one()
        prev = u.current_place if isinstance(u.current_place, dict) else {}
        usual_weather = prev.get("usual_weather") or {"lat": u.weather_lat, "lng": u.weather_lng, "place": u.weather_place}
        cur = {"name": name, "city": city, "from": from_iso, "until": until_iso,
               "set_at": datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0).isoformat(),
               "usual_weather": usual_weather}
        if tz and clock_enabled():
            cur["timezone"] = tz
            # A stay replacing another one keeps the clock they had before the first.
            cur["usual_timezone"] = prev.get("usual_timezone") or None
        if city and date.fromisoformat(from_iso) > _today(u):
            cur["weather_from_start"] = False    # geocoded by the sweep on the day the stay begins
        u.current_place = cur
        flag_modified(u, "current_place")
        session.commit()
        starts_later = date.fromisoformat(from_iso) > _today(u)
    finally:
        session.close()
    if tz and clock_enabled():
        sync_clock(user_id)                      # a stay that has already started moves the clock now
    if city and not starts_later:
        try:
            _geocode_for(user_id, city)          # the weather follows them; the usual city is kept above
        except Exception as e:  # noqa: BLE001
            logger.warning("WHERE_GEOCODE_FAILED user=%s city=%r err=%s", user_id, city, e)
    logger.info("CURRENT_PLACE_SET user=%s name=%r until=%s", user_id, name, until_iso)
    return cur


def clear_current(user_id: int) -> None:
    from models import get_session, User
    session = get_session()
    try:
        u = session.query(User).filter(User.id == user_id).with_for_update().one()
        prev = u.current_place if isinstance(u.current_place, dict) else {}
        w = prev.get("usual_weather") or {}
        if prev.get("city"):                     # put their usual city back
            u.weather_lat, u.weather_lng, u.weather_place = w.get("lat"), w.get("lng"), w.get("place")
        back_to = prev.get("usual_timezone") if (prev.get("timezone") and (u.user_timezone == prev.get("timezone"))) else None
        u.current_place = None
        session.commit()
    finally:
        session.close()
    if back_to and clock_enabled():
        _set_clock(user_id, back_to, why="back at their usual place")
    logger.info("CURRENT_PLACE_CLEARED user=%s", user_id)


def settle(user_id: int) -> None:
    """A current place whose end date has passed is cleared (and the usual weather city restored)."""
    if not enabled():
        return
    from models import get_session, User
    session = get_session()
    try:
        u = session.get(User, user_id)
        cur = u.current_place if u is not None and isinstance(u.current_place, dict) else None
        lapsed = bool(cur and cur.get("until") and date.fromisoformat(cur["until"]) < _today(u))
    except Exception:  # noqa: BLE001
        lapsed = False
    finally:
        session.close()
    if lapsed:
        clear_current(user_id)


def save_role(user_id: int, *, kind: str, school: str | None, job: str | None) -> dict:
    import person
    from models import get_session, User
    session = get_session()
    try:
        u = session.query(User).filter(User.id == user_id).with_for_update().one()
        u.occupation_kind = kind
        if school is not None:
            u.school = school or None
        if job is not None:
            u.job = job or None
        if kind in ("working", "other"):
            u.school = None if school is None else u.school
        u.place_id = person.place_for(kind, u.school)
        out = {"kind": kind, "school": u.school, "job": u.job, "place_id": u.place_id}
        session.commit()
    finally:
        session.close()
    logger.info("ROLE_SET user=%s kind=%s place=%s", user_id, kind, out["place_id"])
    return out


# ── the tools ─────────────────────────────────────────────────────────────────

PLACE_CLOCK_NOTE = (
    " A TRIP COMING UP is saved the same way with from_date in the future (\"i'm in Tokyo Jan 11 to 20\"): it is on "
    "file as coming up and takes effect that day. This is how a trip longer than a day is recorded; a calendar event "
    "holds one day. THE CLOCK: when the place is in another time zone, pass `timezone`. From the day the stay starts "
    "their reminders, your check-ins and quiet hours all run on that clock at the same local hours (lunch at noon "
    "there), and go back when it ends. Without it everything stays on their usual clock, hours off.")


SET_CURRENT_PLACE_TOOL = {
    "name": "set_current_place",
    "description": (
        "Save where they are RIGHT NOW when it is not their usual place, with when they are back: home for break, "
        "travelling, at a parent's. Pass name='' when they are back. This needs their yes first: call it without "
        "confirmed, reflect what it tells you back to them in one line, and only when they say yes call it again "
        "with confirmed=true in that next turn. While it is on file their campus's gym, dining and weather are not "
        "used for them." + PLACE_CLOCK_NOTE),
    "input_schema": {"type": "object", "properties": {
        "name": {"type": "string", "description": "where they are, in a few words ('home in San Diego'); '' when they are back"},
        "city": {"type": "string", "description": "the city, for the weather"},
        "from_date": {"type": "string", "description": "YYYY-MM-DD; defaults to today. A later date saves a trip that is coming up"},
        "until_date": {"type": "string", "description": "YYYY-MM-DD, when they are back, if they said"},
        "timezone": {"type": "string", "description": "the IANA time zone there when it differs from their usual one ('Asia/Ho_Chi_Minh', 'America/New_York')"},
        "confirmed": {"type": "boolean"}},
        "required": ["name"]},
}
SET_ROLE_TOOL = {
    "name": "set_role",
    "description": (
        "Change what they do when it has really changed: graduated, started a job, transferred, went back to school. "
        "kind is student, working, both or other; give school and/or job when they said. This needs their yes first, "
        "the same way as set_current_place: call it without confirmed, reflect it back, then confirmed=true in the "
        "next turn. Not for a temporary change of place (that is set_current_place)."),
    "input_schema": {"type": "object", "properties": {
        "kind": {"type": "string", "enum": list(KINDS)},
        "school": {"type": "string"}, "job": {"type": "string"},
        "confirmed": {"type": "boolean"}},
        "required": ["kind"]},
}


# Simulated 2026-12-05: "Want me to save that?" went out with "Do you have a gym you can use?" in the
# same turn. A yes then answers two things at once. The confirm question stands alone.
ONE_QUESTION = (" That check is the only question in this reply: no second question, and nothing else "
                "that needs an answer. Anything else you wanted to ask waits for the next turn.")


def tools() -> list[dict]:
    return [SET_CURRENT_PLACE_TOOL, SET_ROLE_TOOL] if enabled() else []


def _user_row(user_id: int):
    from models import get_session, User
    session = get_session()
    try:
        u = session.get(User, user_id)
        if u is not None:
            session.expunge(u)
        return u
    finally:
        session.close()


def handle_set_current_place(user_id: int, tool_input: dict, *, message_id=None) -> str:
    if not enabled():
        return "error: not switched on"
    from agent_tools import _confirm_gate, _clear_pending
    ti = tool_input or {}
    user = _user_row(user_id)
    if user is None:
        return "error: user not found"
    name = (ti.get("name") or "").strip()
    today = _today(user)
    try:
        if len(name) > NAME_MAX:
            raise ValueError(f"name is too long ({NAME_MAX} characters at most)")
        start = _d(ti["from_date"], "from_date") if ti.get("from_date") else today
        until = _d(ti["until_date"], "until_date") if ti.get("until_date") else None
        if until and until < today:
            raise ValueError("until_date is in the past")
        if until and until < start:
            raise ValueError("until_date is before from_date")
        tz = _zone(ti.get("timezone")) if clock_enabled() else None
        if start > today and not clock_enabled():
            raise ValueError("from_date is in the future: this saves where they are now")
    except ValueError as e:
        return f"error: {e}"
    usual_tz = getattr(user, "user_timezone", None) or "America/Los_Angeles"
    if name:
        later = start > today
        reflect = ((f"they will be at: {name} from {start.strftime('%a %b %-d')}" if later else f"they are at: {name}")
                   + (f" until {until.strftime('%a %b %-d')}" if until else " (no end date)")
                   + (f"; their clock {'will be' if later else 'is'} {tz} there ({_clock_words(usual_tz, tz)})" if tz else ""))
        proposal = {"kind": "current_place", "slot": "current_place", "name": name, "until": until.isoformat() if until else None}
    else:
        reflect = "they are back at their usual place"
        proposal = {"kind": "current_place", "slot": "current_place", "name": "", "until": None}
    gate = _confirm_gate(user_id, proposal, confirmed=bool(ti.get("confirmed")), message_id=message_id,
                         verb="saved", tool="set_current_place", reflect=reflect, match_keys=("name", "until"),
                         reflect_note="", hint=ONE_QUESTION)
    if gate:
        return gate
    if name:
        save_current(user_id, name=name, city=(ti.get("city") or "").strip() or None,
                     from_iso=start.isoformat(), until_iso=until.isoformat() if until else None, tz=tz)
        out = f"ok: saved. {reflect}. Plan for where they are; their usual place is back in effect after that."
        if clock_enabled() and not tz:
            out += (" No time zone was given, so their reminders and your check-ins stay on their usual clock: if "
                    "this place runs on a different one, call again with `timezone`.")
        elif tz and start <= today:
            out += " Their standing reminders now fire at the same local hours there."
    else:
        clear_current(user_id)
        out = "ok: saved. They are back at their usual place."
    _clear_pending(user_id, proposal)
    return out


def handle_set_role(user_id: int, tool_input: dict, *, message_id=None) -> str:
    if not enabled():
        return "error: not switched on"
    from agent_tools import _confirm_gate, _clear_pending
    ti = tool_input or {}
    kind = (ti.get("kind") or "").strip().lower()
    if kind not in KINDS:
        return f"error: kind must be one of: {', '.join(KINDS)}"
    school = (ti.get("school") or "").strip()[:120] if ti.get("school") is not None else None
    job = (ti.get("job") or "").strip()[:200] if ti.get("job") is not None else None
    what = {"student": "a student", "working": "working", "both": "a student who also works", "other": "neither a student nor working"}[kind]
    reflect = f"they are now {what}" + (f" at {school}" if school else "") + (f" ({job})" if job else "")
    proposal = {"kind": "role", "slot": "role", "role": kind, "school": school, "job": job}
    gate = _confirm_gate(user_id, proposal, confirmed=bool(ti.get("confirmed")), message_id=message_id,
                         verb="saved", tool="set_role", reflect=reflect, match_keys=("role", "school", "job"),
                         reflect_note="", hint=ONE_QUESTION)
    if gate:
        return gate
    save_role(user_id, kind=kind, school=school, job=job)
    _clear_pending(user_id, proposal)
    return f"ok: saved. {reflect}."
