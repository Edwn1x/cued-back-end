"""
Gym beats (series §2.5, §2.7). A module PROPOSES; code decides under the usual
guardrails (quiet hours, active conversation, stack, daily cap via the heartbeat's
guardrail_reason) plus: at most one gym beat per user per day, only during RSF
hours, only with a planned session. Nothing here sends on its own outside the
scheduler sweep.

  dead/light + planned today + not trained yet  → 'gym's dead right now. quick <template>?'
  line_on   + planned in the next 2h           → opt-in on: queue.join → D2 numbers
                                                  opt-in off/never asked: the 2.7 ask (once)
                                                  join fails for ANY reason: D1 (the link)
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import config
from models import get_session, User, Message, WorkoutSession, is_workout_confirmed_today
from sms import send_sms
import occupancy
from integrations.rsf import is_open, hours_for, TZ
from integrations.waitwell.client import join as queue_join, QueueUnavailable, PUBLIC_URL, JOIN_URL, open_ticket

logger = logging.getLogger("cued.gym_beats")

DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
DEFAULT_WALK_MIN = 10


@dataclass
class Beat:
    kind: str            # dead | line_d1 | line_d2 | optin_ask
    text: str
    message_type: str


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _local(user, at=None):
    tz = ZoneInfo(user.user_timezone or "America/Los_Angeles")
    at = at or datetime.now(timezone.utc)
    return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).astimezone(tz)


def planned_today(user, session, now_local) -> bool:
    """A training day: an open/planned session today, or today's weekday in their
    confirmed days. Unknown days ('4-5') → not planned (never fake it)."""
    day_start = now_local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).replace(tzinfo=None)
    if session.query(WorkoutSession.id).filter(WorkoutSession.user_id == user.id, WorkoutSession.date >= day_start,
                                                WorkoutSession.status.in_(("planned", "active"))).first():
        return True
    days = (user.confirmed_training_days or "").lower()
    return DAYS[now_local.weekday()] in [d.strip()[:3] for d in days.split(",") if d.strip()]


def session_within(user, hours: float, now_local) -> bool:
    """Their usual lift time is within the next `hours` (and not passed)."""
    from training_time import slot_for
    t = slot_for(user, DAYS[now_local.weekday()])
    if not t or not re.match(r"^\d{1,2}:\d{2}$", t):
        return False
    h, m = map(int, t.split(":"))
    planned = now_local.replace(hour=h, minute=m, second=0, microsecond=0)
    return timedelta(0) <= (planned - now_local) <= timedelta(hours=hours)


def has_active_session(session, user) -> bool:
    """An IN-PROGRESS (started) card session — status 'active', not a merely 'planned'
    one. A proactive beat mid-workout is contradictory ('gym's dead, quick pull?' during
    an active push) and redundant, so it suppresses the sweep. Distinct from
    session_ops.active_session_id, which also counts 'planned' sessions (those still WANT
    the planned-day beat)."""
    return session.query(WorkoutSession.id).filter(
        WorkoutSession.user_id == user.id,
        WorkoutSession.status == "active").first() is not None


def gym_beat_sent_today(session, user, now_local) -> bool:
    day_start = now_local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).replace(tzinfo=None)
    return session.query(Message.id).filter(Message.user_id == user.id, Message.direction == "out",
                                            Message.created_at >= day_start,
                                            Message.message_type.like("gym_%")).first() is not None


def optin_asked_ever(session, user) -> bool:
    return session.query(Message.id).filter(Message.user_id == user.id, Message.direction == "out",
                                            Message.message_type == "gym_optin_ask").first() is not None


def walk_min_for(user, session) -> int | None:
    """§3: the last location signal if < 20 min old, else None (caller assumes 10)."""
    from models import Signal
    since = _utcnow() - timedelta(minutes=20)
    row = (session.query(Signal).filter(Signal.user_id == user.id, Signal.kind == "location", Signal.ts >= since)
           .order_by(Signal.ts.desc()).first())
    if row and isinstance(row.payload, dict) and row.payload.get("walk_min_to_rsf") is not None:
        return int(row.payload["walk_min_to_rsf"])
    return None


def _template_for(user, now_local: datetime | None = None) -> str:
    """Today's day on their program when it names one (live 2026-12-15, user 120: Tuesday is pull on his program,
    the pointer after Saturday's pull said legs, and the ping said "Quick legs?"); else the next day in their cycle."""
    prog = getattr(user, "program", None)
    if now_local is not None and isinstance(prog, dict):
        key = (prog.get("days") or {}).get(DAYS[now_local.weekday()])
        if key:
            return str(key).replace("_", " ")
    from workouts.start import infer_template
    return (infer_template(user) or "session").replace("_", " ")


def d1_text(reading: dict, walk_min: int | None) -> str:
    """D1: the join FORM link (one tap → name/phone → in). The page has no prefill
    params (it reads only c/cat/h/qid), so their phone is the one thing they type."""
    pct = reading["pct"]
    if walk_min is not None:
        return (f"RSF is at {pct}%, line's on. Join now → {JOIN_URL} — you're ~{walk_min} min out so "
                f"you'll clear it about when you get there.")
    return f"RSF is at {pct}%, line's on. Join now → {JOIN_URL} — leave in about 10 min and you'll clear it around when you get there."


def d2_text(wait_min: int, now_local, walk_min: int | None) -> str:
    up = now_local + timedelta(minutes=wait_min)
    if walk_min is not None:
        leave = up - timedelta(minutes=walk_min)
        return (f"Line at RSF is {wait_min} min. Put you in the virtual queue — you're up at "
                f"{up.strftime('%-I:%M')}, leave by {leave.strftime('%-I:%M')}.")
    leave_in = max(wait_min - DEFAULT_WALK_MIN, 0)
    return (f"Line at RSF is {wait_min} min. Put you in the virtual queue — you're up at "
            f"{up.strftime('%-I:%M')}, leave in about {leave_in} min.")


def _line_beat(user, reading: dict, now_local, walk: int | None) -> Beat | None:
    """Opted in: join → D2 numbers; join fails for ANY reason → D1 (the link).
    None only when they already hold an open ticket (nothing new to say)."""
    if open_ticket(user.id):
        return None
    try:
        t = queue_join(user.id, (user.name or "").split(" ")[0] or "cued", user.phone)
        wait = t.est_wait_min if t.est_wait_min is not None else (reading.get("est_wait_min") or 25)
        return Beat("line_d2", d2_text(int(wait), now_local, walk), "gym_line_d2")
    except QueueUnavailable as e:
        logger.info("GYM_BEAT_D1_FALLBACK user=%s reason=%s", user.id, e)
        return Beat("line_d1", d1_text(reading, walk), "gym_line_d1")


OPTIN_ASK = ("RSF line's on. Want me to handle the queue for you from now on when it's packed? "
             "I'll use your number so their texts come to you.")


def minutes_to_close(now_local: datetime) -> int:
    """Minutes until today's RSF close (hours_for, weekday-aware); 0 when already closed."""
    _o, c = hours_for(now_local.weekday(), now_local.date())
    left = c * 60 - (now_local.hour * 60 + now_local.minute)
    return max(0, left)


def campus_gym_user(user) -> bool:
    """Is the RSF their gym? ONLY when it's on file (users.which_gym == 'rsf', written by
    gym_on_file from their own words) — founder 2026-11-02: "this only applies if their gym is
    actually rsf". The beats' audience gate (audience_skip_reason) keeps its looser
    unknown-passes reading; this one gates the hours fit, the hours context and the
    briefing's window clip."""
    from gym_on_file import trains_at_rsf
    return trains_at_rsf(user)


def rsf_hours_line(user, now_local: datetime) -> str | None:
    """One code line for the coach's context: today's RSF hours, how long till close, and
    tomorrow's — so a proposed session time is never one the doors are shut for (live Sat
    2026-10-31, user 51: "6pm still the plan?" for a pull; the RSF closes at 6 on Saturdays).
    None unless the RSF is their gym on file, or when the flag is off."""
    if not getattr(config, "RSF_HOURS_CONTEXT_ENABLED", True) or not campus_gym_user(user):
        return None
    from integrations import rsf
    lead = int(getattr(config, "GYM_SESSION_MIN_BEFORE_CLOSE_MIN", 90))
    today = now_local.strftime("%a").lower()
    tmrw_dt = now_local + timedelta(days=1)
    line = f"today ({today}): {rsf.hours_text(now_local.weekday(), now_local.date())}"
    if rsf.closed_on(now_local.date()):
        line = f"today ({today}): closed"
    elif rsf.is_open(now_local):
        left = minutes_to_close(now_local)
        line += f", closes in {left // 60}h {left % 60:02d}m" if left >= 60 else f", closes in {left} min"
    elif rsf.looks_closed(now_local):
        line += (f", but the room's people counter has read empty for {rsf.EMPTY_FOR_MIN} minutes, so it looks closed right "
                 "now (a broken counter would read the same: if they say it's open or they're in there, they're right)")
    else:
        line += ", closed right now"
    line += f"; tomorrow ({tmrw_dt.strftime('%a').lower()}): {rsf.hours_text(tmrw_dt.weekday(), tmrw_dt.date())}"
    sources = {rsf.hours_source(now_local.date()), rsf.hours_source(tmrw_dt.date())}
    if sources == {"posted"}:
        ahead = rsf.days_ahead_text(tmrw_dt.date() + timedelta(days=1), 6)
        line += (f"; after that {ahead}" if ahead else "") + ". From the gym's own calendar"
    elif "meter" in sources:
        # Learned from the room itself (integrations/rsf.read_meter), so it can be used, but it is not a posted hour.
        line += (f". These are not posted hours: they are when people were actually in the weight room on "
                 f"{rsf.meter_basis()}, which ran shorter than a regular day there (a break or a holiday, most likely). Plan "
                 "with them, and say it that way if hours come up (\"it's only been busy 10 to 4 lately\"), not as the "
                 "official schedule")
    else:
        # Say where these come from. Production 2026-12-18 (user 120), the Friday of finals week: "RSF is open till
        # 11 tonight and 8 to 6 tomorrow", stated as fact from the regular-semester hours, with no lookup; break hours
        # started that Saturday. (And 2026-09-18, the founder's thread: a closing time stated wrong.)
        line += (f". These are the regular-semester hours, read off the gym's page on {rsf.DEFAULT_HOURS_READ}; the "
                 "page has not been readable since, so they are not confirmed for today or tomorrow, and finals week, "
                 "breaks and holidays run different hours. If their session hangs on it, look the hours up (search, or your "
                 "own browser if you have it) before you give a time")
    return (f"## RSF HOURS\n{line}. A session needs {lead} min before close — never propose, confirm "
            f"or ask about a start time the doors are shut for; say the closing time instead.")


def audience_skip_reason(user, session) -> str | None:
    """Why a campus-gym beat is not for this user, or None. Live 2026-10-28 20:05: user 80
    (home gym, desk job, a week-long chest cough) and user 42 (silent 36 days) both got
    "gym's quiet right now. quick push?". The RSF is Berkeley's: a KNOWN non-student (an
    occupation on file that isn't a college student — unknown passes), home_gym / bodyweight
    equipment, a gym on file that isn't the RSF, a training pause, or a user quiet longer
    than RSF_BEAT_MAX_QUIET_DAYS (the heartbeat already backs off for them)."""
    try:
        # goals.py: someone whose plan starts with food, movement or sleep is not being coached into
        # the gym yet ("not everything should be about getting them into the gym right away").
        import goals
        if not goals.trains_now(user):
            return "goal_focus=" + "+".join(goals.focus(user) or [])
    except Exception:  # noqa: BLE001
        pass
    try:
        import person as _person
        if _person.away(user):
            return "away"                # home for break, travelling (where.py): not near the campus gym
    except Exception:  # noqa: BLE001
        pass
    try:
        import training_places
        if training_places.on(user):
            # Where they are is their latest card's place (or their first place): the beats are for the RSF only.
            where = training_places.now_place(user)
            if where and not training_places.is_rsf(where):
                return f"place={where}"
            where_skip = True
        else:
            where_skip = False
    except Exception:  # noqa: BLE001
        where_skip = False
    equipment = (getattr(user, "equipment", None) or "").strip().lower()
    if not where_skip and equipment in ("home_gym", "bodyweight"):
        return f"equipment={equipment}"
    gym = (getattr(user, "which_gym", None) or "").strip().lower()
    if not where_skip and gym and gym != "rsf":
        return f"gym={gym}"
    # Another campus on file (the form's `school` column, live since 2026-11-14): the RSF
    # meter is Berkeley's. 2026-12-04 07:25 PT user 104 (Harvey Mudd) and 09:25 user 106
    # (NYU, on Eastern time) both got "gym's quiet right now. quick lower?".
    from connect_offers import is_student, other_school
    school = other_school(user)
    if school:
        return f"school={school[:40]}"
    occ = (getattr(user, "occupation", None) or "").strip()
    if occ:
        if not is_student(user):
            return "non_student"
    from training_pause import is_paused
    if is_paused(user):
        return "training_paused"
    from stale_skip import days_quiet
    dq = days_quiet(user, session)
    if dq is not None and dq > float(getattr(config, "RSF_BEAT_MAX_QUIET_DAYS", 7)):
        return f"quiet_days={dq:.1f}"
    return None


def propose(user, session, now_utc: datetime | None = None) -> Beat | None:
    """Pure decision (no sends) except queue_join, which is the D2 action itself."""
    now_utc = now_utc or datetime.now(timezone.utc)
    now_local = _local(user, now_utc)
    if not is_open(now_local):
        return None
    reading = occupancy.now(now_utc.replace(tzinfo=None))
    if not reading:
        return None
    if gym_beat_sent_today(session, user, now_local):
        return None
    # Mid-workout: no proactive nudge ('gym's dead, quick pull?' during an active push is
    # contradictory + redundant; a line nudge is moot once they're already lifting).
    if has_active_session(session, user):
        return None
    if getattr(config, "RSF_BEAT_AUDIENCE_GATE_ENABLED", True):
        why = audience_skip_reason(user, session)
        if why:
            logger.info("GYM_BEAT_SKIPPED user=%s reason=%s", user.id, why)
            return None
    if not planned_today(user, session, now_local) or is_workout_confirmed_today(user.id):
        return None
    # The morning briefing goes first. Production 2026-12-06 8:28 am (user 56): "Gym's quiet right now. Quick full
    # body?" was the first text of her day, fifteen minutes before the pass that would have sent her briefing, and
    # an unanswered text from us then holds the briefing back. The water ping and the program's gym ping already
    # wait for it; this beat comes back on a later sweep.
    if getattr(config, "GYM_BEAT_YIELDS_TO_BRIEFING", True):
        try:
            from heartbeat import _morning_open_signal
            if _morning_open_signal(user, session, now=now_utc) is not None:
                logger.info("GYM_BEAT_SKIPPED user=%s reason=briefing_owed", user.id)
                return None
        except Exception as e:  # noqa: BLE001 — a failed check never blocks the beat
            logger.warning("GYM_BEAT_BRIEFING_CHECK_FAILED user=%s err=%s", user.id, e)
    walk = walk_min_for(user, session)

    if reading["line_on"] and session_within(user, 2.0, now_local):
        if user.queue_opt_in:
            return _line_beat(user, reading, now_local, walk)
        if not optin_asked_ever(session, user):
            return Beat("optin_ask", OPTIN_ASK, "gym_optin_ask")
        return Beat("line_d1", d1_text(reading, walk), "gym_line_d1")

    # Quiet enough for a quick session. Only below GYM_DEAD_MAX_PCT (so ~45% — the top of
    # the "light" band — is never called "dead"); the word matches the real reading. And
    # only with a real session's worth of time left: the gym empties out in its last hour
    # BECAUSE it's closing (Sun 2026-10-05 22:51, 11%, closes 23:00 → "gym's dead, quick
    # push?" to two users who couldn't use it).
    if minutes_to_close(now_local) < config.GYM_DEAD_MIN_MINUTES_TO_CLOSE:
        return None
    if reading["pct"] < config.GYM_DEAD_MAX_PCT:
        mood = "dead" if reading["label"] == "dead" else "quiet"
        return Beat("dead", f"Gym's {mood} right now. Quick {_template_for(user, now_local)}?", "gym_dead")
    return None


def sweep(now_utc: datetime | None = None) -> int:
    """Scheduler: every 15 min during RSF hours. Guardrails in code; then send."""
    if not config.RSF_BEATS_ENABLED:
        return 0
    from heartbeat import guardrail_reason
    sent = 0
    session = get_session()
    try:
        # active only: an archived account (account_lifecycle) must never get a beat.
        users = session.query(User).filter(User.active.is_(True), User.onboarding_step >= 3).all()
        for user in users:
            try:
                reason = guardrail_reason(user, session)
                if reason:
                    continue
                beat = propose(user, session, now_utc)
                if not beat:
                    continue
                if beat.kind == "dead" and getattr(config, "GYM_PING_COACH_DECIDES_ENABLED", False):
                    text = coach_decides(user, session, beat, now_utc)
                    if not text:
                        continue
                    beat = Beat(beat.kind, text, beat.message_type)
                send_sms(user.phone, beat.text, user_id=user.id, message_type=beat.message_type)
                sent += 1
                logger.info("GYM_BEAT_SENT user=%s kind=%s", user.id, beat.kind)
            except Exception as e:  # noqa: BLE001 — one user never stops the sweep
                logger.error("GYM_BEAT_FAILED user=%s err=%s", user.id, e, exc_info=True)
    finally:
        session.close()
    return sent


# ─── the coach decides the quiet-gym nudge (GYM_PING_COACH_DECIDES_ENABLED) ───────────────
# Live 2026-12-14 and 12-15 8am (user 120): "Gym's quiet right now. Quick legs?" twice, to someone who said "im just
# here to track my workouts", in finals, whose program has his session at 2pm. Founder: "well he shouldnt have gotten
# that either way" and, from 12-08, "the ai should have control over all pings that are hard set". Code still notices
# the quiet gym; the coach decides whether anything goes, and writes it.

SKIP = "SKIP"



def _plan_today(user, now_local: datetime) -> str:
    prog = getattr(user, "program", None)
    if isinstance(prog, dict):
        d = DAYS[now_local.weekday()]
        key = (prog.get("days") or {}).get(d)
        at = (prog.get("times") or {}).get(d)
        if key:
            return f"their program has {str(key).replace('_', ' ')} today" + (f" at {at}" if at else "")
    return f"their plan for today: {_template_for(user, now_local)} (from their cycle)"


def coach_decides(user, session, beat: Beat, now_utc: datetime | None = None) -> str | None:
    """The text to send, or None for nothing. Any failure → None: a nudge nobody decided on does not go."""
    try:
        import outreach
        if outreach.enabled():
            # The shared path (outreach.py): their state, the situation in full, and the decision recorded, so the
            # same quiet gym is not put to the coach every 15 minutes (16 times for one person on 2026-12-16).
            now_utc = now_utc or datetime.now(timezone.utc)
            now_local = _local(user, now_utc)
            situation = ("The campus gym is quiet right now. Code noticed it and would send them this, on its own:\n"
                         f"\"{beat.text}\"\n\nIt is {now_local.strftime('%A %-I:%M%p').lower()} their time; "
                         f"{_plan_today(user, now_local)}. If you send something, name the session their plan actually "
                         "has today.")
            return outreach.decide(user, session, "gym_quiet", situation, now=now_utc.replace(tzinfo=None),
                                   again_after_hours=float(getattr(config, "GYM_QUIET_ASK_AGAIN_HOURS", 3)), max_chars=220)
    except Exception as e:  # noqa: BLE001
        logger.warning("GYM_BEAT_OUTREACH_FAILED user=%s err=%s", user.id, e)
        return None
    try:
        import second_look
        from workouts.review import _call, _system
        now_local = _local(user, now_utc or datetime.now(timezone.utc))
        instruction = (
            "The campus gym is quiet right now. Code noticed it and would send them this, on its own:\n"
            f"\"{beat.text}\"\n\n"
            f"It is {now_local.strftime('%A %-I:%M%p').lower()} their time; {_plan_today(user, now_local)}.\n\n"
            + second_look.facts(user, session, now_utc)
            + "\n\nYou decide whether anything goes. A quiet gym is a reason to text only when it helps THEM right "
            "now: it fits a session they planned for about now, they have not asked you to leave training prompts "
            "out or said they just want to track, they are not in the middle of exams or something that matters "
            "more, and they have been answering you. If it does not help them, reply with exactly SKIP. If it does, "
            "write the one short line yourself, in your voice, naming the session their plan actually has today. "
            "Reply with only SKIP or the line.")
        out = (_call(user.id, "gym_beat.decide", _system(user.name or "them", getattr(user, "user_timezone", None)),
                     instruction, max_tokens=800) or "").strip().strip('"')
        if not out or out.upper().startswith(SKIP):
            logger.info("GYM_BEAT_COACH_SKIPPED user=%s proposed=%r", user.id, beat.text)
            return None
        if len(out) > 220:
            logger.info("GYM_BEAT_COACH_TOO_LONG user=%s len=%s", user.id, len(out))
            return None
        logger.info("GYM_BEAT_COACH_SENT user=%s text=%r", user.id, out[:160])
        return out
    except Exception as e:  # noqa: BLE001
        logger.warning("GYM_BEAT_COACH_FAILED user=%s err=%s", user.id, e)
        return None


# ─── replies to the opt-in ask, 'handle the line', 'not going' ──────────────

YES_RE = re.compile(r"^\s*(yes|yeah|yea|yep|ya|sure|ok|okay|bet|do it|go for it|please|yes please|handle it)\W*$", re.I)
NO_RE = re.compile(r"^\s*(no|nah|nope|no thanks|i'?m good|im good|not now|don'?t)\W*$", re.I)
HANDLE_RE = re.compile(r"handle the (?:line|queue) for me|put me in (?:the )?(?:line|queue) from now on|always (?:join|handle) the (?:line|queue)", re.I)
STOP_RE = re.compile(r"stop (?:handling|joining) the (?:line|queue)|don'?t (?:handle|join) the (?:line|queue)", re.I)
NOT_GOING_RE = re.compile(r"^\s*(not going|skip it|skipping|can'?t make it|not gonna make it|leave the (?:line|queue))\W*$", re.I)


def handle_text(user_id: int, text: str) -> str | None:
    """Deterministic replies. Returns the one line, or None (normal turn)."""
    if not config.RSF_BEATS_ENABLED or not text or len(text) > 80:
        return None
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return None
        if HANDLE_RE.search(text):
            user.queue_opt_in = True; session.commit()
            logger.info("QUEUE_OPT_IN user=%s via=text", user_id)
            return "Got it — when RSF's packed and you've got a session coming up, I'll put you in the line and text you the leave-by."
        if STOP_RE.search(text):
            user.queue_opt_in = False; session.commit()
            return "Ok, I'll just send you the link when the line's on."
        last = (session.query(Message).filter(Message.user_id == user_id, Message.direction == "out")
                .order_by(Message.id.desc()).first())
        if last and last.message_type == "gym_optin_ask":
            if YES_RE.match(text):
                user.queue_opt_in = True; session.commit()
                logger.info("QUEUE_OPT_IN user=%s via=ask", user_id)
                return "Got it — I'll handle it from now on. Joining you now."
            if NO_RE.match(text):
                return f"No stress — here's the link when you want it: {JOIN_URL}"
        if NOT_GOING_RE.match(text):
            t = open_ticket(user_id)
            if t:
                from integrations.waitwell.client import leave
                leave(t.ticket_id)
                return "ok, dropped you from the line — ignore their texts."
    finally:
        session.close()
    return None


# ─── 'heading out' → the line link, in code (the one-tap moment) ──────────────

# The WHOLE message is a departure line (optional now/rn/soon, trailing punctuation
# or emoji). Mixed texts ('heading out, had a bagel') fall through to the model,
# which gets the same link in its RSF context block (rsf_context_block).
_DEST = r"(?:the )?(?:gym|rsf|weight ?room)"
# Live 2026-10-17 16:47 PT (founder): "Yeah ima head to the gym in a bit" matched nothing —
# no "ima"/"imma"/"bout to", no leading "yeah" — and he found the line on arrival.
_VERB = (r"(?:heading|headed|going|walking|bouta|boutta|bout to|about to|abt to|finna|gonna|gon|tryna|otw|omw|on my way"
         r"|ima|imma|i'?m (?:gonna|going|bouta|boutta|bout to|about to|finna|tryna|headed|heading))")
_LEAD = r"(?:(?:yeah|yea|ya|yep|yup|ok|okay|alr|aight|bet|k|also|and)[,!.]?\s+)?"
HEADING_OUT_RE = re.compile(
    rf"^\W*{_LEAD}(?:"
    rf"{_VERB}\b[\w\s']{{0,14}}?(?:to |for |head to |head over to |go to |hit |go lift at )?{_DEST}"
    rf"|leaving (?:now )?(?:for|to) {_DEST}"
    rf"|(?:heading|headed) out(?: to {_DEST})?"
    rf"|(?:omw|otw|on my way|leaving now|heading over|walking over)(?: to {_DEST})?"
    rf"|{_VERB} (?:go )?(?:lift|hit {_DEST}|head (?:to|over to) {_DEST}|go to {_DEST}|walk to {_DEST})"
    r")(?:\s+(?:now|rn|right now|soon|in a (?:bit|sec|min)|in \d+(?: ?min)?))?\W*$",
    re.I,
)
_GYM_WORD_RE = re.compile(r"\b(?:gym|rsf|weight ?room|lift)\b", re.I)


def heading_out(user_id: int, text: str) -> Beat | None:
    """Series §2.8. They say they're leaving for the gym; if the line's on right
    now, answer in code with the join link (opted-in users: try the queue first).
    Gated on the METER flag, not the beats flag: this is reactive, user-initiated,
    so the proactive-nudge calibration gate (GATE 2) doesn't apply. None → normal
    turn (the model still sees the meter line and, when the line's on, the link)."""
    if not config.RSF_METER_ENABLED or not text or len(text) > 60 or not HEADING_OUT_RE.match(text.strip()):
        return None
    now_utc = datetime.now(timezone.utc)
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return None
        now_local = _local(user, now_utc)
        if not is_open(now_local):
            return None
        # a bare 'heading out' / 'omw' names no destination: only a training day
        # they haven't trained yet makes it the gym (never send the line to a class run)
        if not _GYM_WORD_RE.search(text) and (not planned_today(user, session, now_local)
                                              or is_workout_confirmed_today(user.id)):
            return None
        reading = occupancy.now(now_utc.replace(tzinfo=None))
        if not reading or not reading["line_on"]:
            return None
        walk = walk_min_for(user, session)
        if user.queue_opt_in:
            return _line_beat(user, reading, now_local, walk)
        return Beat("line_d1", d1_text(reading, walk), "gym_line_d1")
    finally:
        session.close()


def send_line_link(user_id: int) -> str:
    """On-demand (agent_tools.send_gym_line_link): text the RSF virtual-line JOIN link —
    the SAME Waitwell JOIN_URL the automatic §2.8 heading-out flow sends — as its own
    bubble. This is the real capability behind 'here's the line link, tap it': without it
    the coach could only OFFER the link and never actually send one (2026-09-26 trust
    incident). Returns a status line for the coach loop (its reply is the sentence around
    the link, not the URL)."""
    now_utc = datetime.now(timezone.utc)
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user or not user.phone:
            return "error: no phone on file"
        phone = user.phone
        walk = walk_min_for(user, session)
    finally:
        session.close()
    reading = occupancy.now(now_utc.replace(tzinfo=None))
    if reading and reading["line_on"]:
        text = d1_text(reading, walk)   # quotes the live % + the leave-by framing
    else:
        text = f"Here's the RSF virtual-line link — one tap, drop your number and you're in: {JOIN_URL}"
    send_sms(phone, text, user_id=user_id, message_type="gym_line_d1")
    logger.info("GYM_LINE_LINK_SENT user=%s ondemand=1 line_on=%s", user_id, bool(reading and reading["line_on"]))
    return "ok: sent the rsf virtual-line link"


def rsf_context_block(reading: dict | None) -> str:
    """The model's view of the meter (series §2.4): one line it phrases and never
    invents a number for; when the line's on, the ONE link it may paste, verbatim."""
    if not reading:
        return ""
    block = ("\n\n## RSF WEIGHT ROOM (live meter — quote it, never invent a number)\n"
             + occupancy.context_line(reading))
    if not reading["line_on"]:
        # Live 2026-10-17 16:47 PT: a 40-min ENTRANCE line while this meter read 44%, then
        # 2026-10-18 "Line at rsf?" → "no line, it's pretty dead rn". The meter counts the
        # weight-room FLOOR; it cannot see the door. A quiet floor is not "no line".
        block += ("\nThis meter is the weight-room floor count only — it cannot see the entrance line. "
                  "A low number means the floor is open, NOT that there's no line at the door: say the "
                  "floor number and that you can't see the door line (never 'no line'). If they're there "
                  "and report a line, believe them over the meter.")
    if reading["line_on"]:
        block += (f"\nthe virtual line is ON. if they're heading there now, give them the join link exactly as "
                  f"written, on its own: {JOIN_URL} — this is the one exception to the no-links rule.")
    return block


def poll_open_tickets() -> int:
    """Scheduler: every 60s while any ticket is open (stop on summon / after 90 min)."""
    from integrations.waitwell.client import status, mark_summoned, leave
    from models import QueueTicket
    n = 0
    session = get_session()
    try:
        tickets = session.query(QueueTicket).filter(QueueTicket.status == "open").all()
        rows = [(t.id, t.user_id, t.ticket_id, t.joined_at) for t in tickets]
    finally:
        session.close()
    for _id, uid, tid, joined in rows:
        if joined and _utcnow() - joined > timedelta(minutes=90):
            leave(tid)
            continue
        try:
            st = status(tid)
        except QueueUnavailable:
            continue
        if st.get("summoned"):
            mark_summoned(tid)
            session = get_session()
            try:
                user = session.get(User, uid); phone = user.phone
            finally:
                session.close()
            send_sms(phone, "You're up at RSF. 10 min to get to the weight room door.", user_id=uid, message_type="gym_summon")
            n += 1
    return n
