"""
Phase 4 — the heartbeat: a dumb clock and a smart decision. Per active user, on a
tick, guardrails run IN CODE first (a violating tick never reaches a model); a cheap
rules pre-gate resolves obvious silence; then one full-context decision call answers
"would a good coach say something right now, or stay silent?" Default silent.

Guardrails are limits, not behavior. The model composes freely when it speaks; it
never talks its way past a guardrail. Every tick logs its decision + reason — and the
recent tick history + today's outbound feed the next tick so the coach can't
re-conclude and re-send the same nudge (the anti-repetition signal, distinct from the
daily cap).
"""

from __future__ import annotations

import logging
import math
import re
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import anthropic
import config
import went_out
from cost_tracking import track
from models import get_session, User, Message, HeartbeatTick, Workout, WorkoutSession, Meal, Event, active
from sms import send_sms
from agent_loop import build_loop_context, _voice_prompt, _join_text, stable_cache_control
from llm_client import make_client
from cache_keepalive import note as keepalive_note
from stale_skip import SKIP_PREFIX, SKIP_REASON_PREFIX, BACKOFF_REASON_PREFIX

logger = logging.getLogger("cued.heartbeat")
client = make_client()

STAY_SILENT_TOOL = {
    "name": "stay_silent",
    "description": ("Call this to stay silent on this tick — a good coach mostly says "
                    "nothing. Pass a one-line reason (e.g. 'nothing new to add', "
                    "'already nudged about the skip today'). If your silence has a KNOWN "
                    "expiry — a planned session time, 'too early' until they're up, a "
                    "window that opens later — also pass recheck_in_minutes (minutes from "
                    "now) so the next real look lands then instead of on the clock."),
    "input_schema": {"type": "object",
                     "properties": {"reason": {"type": "string"},
                                    "recheck_in_minutes": {
                                        "type": "integer",
                                        "description": "Optional. Minutes until this silence should be "
                                                       "re-evaluated (10–1440)."}},
                     "required": ["reason"]},
}

# stay_silent's recheck_in_minutes is clamped into this range: never a re-look sooner
# than a tick, never a silence pinned past a day.
RECHECK_MIN_MINUTES = 10
RECHECK_MAX_MINUTES = 1440

# Speaking is a tool call too, NOT bare text. Burn-in finding: with only a
# stay_silent tool offered, a model that had DECIDED to speak still reflexively
# called stay_silent (reason: "actually should speak — but tool forces silence"),
# because "emit text" fought its strong prior to use an available tool. Making both
# outcomes explicit tools removes the trap — the model picks the action, it never
# has to route a speak decision through the silence channel. (Response-shape seam.)
SEND_TEXT_TOOL = {
    "name": "send_text",
    "description": ("Call this to send ONE proactive SMS to the user right now. Pass the "
                    "exact message to send in `message` — in your voice, nothing else, no "
                    "preamble. Use this whenever you've decided a text is warranted."),
    "input_schema": {"type": "object",
                     "properties": {"message": {"type": "string"}},
                     "required": ["message"]},
}

HEARTBEAT_PROMPT = """It's a quiet moment — a heartbeat tick, NOT a reply. The user did not just text you.

Decide: would a genuinely good friend-who-coaches text right now, or stay silent? DEFAULT SILENT — mostly you say nothing. But silence is the default, not the goal, and the question is NOT only "is something wrong?" — it's "would a real friend reach out here?" A friend calls out a slip AND marks a win, checks in on your week, passes along something that's actually relevant to you. You're a presence they're glad to hear from, not a tracker that only pings on failures.

A HEARTBEAT HAS NO NEW MESSAGE — that is what makes it proactive. Do NOT wait for something new to have happened before you speak. A STANDING CONDITION is a valid reason to text on its own: a days-long training gap, a broken pattern the user asked to be held to, an open thread still unanswered, a win worth marking. The longer a warranted nudge goes unsent, the MORE worth sending it is, not less. "Nothing new since the last tick" is NOT a reason to stay silent — that is true on every tick by design. Neither is "too early — better closer to the day" for a real upcoming event you haven't acknowledged: you cannot schedule a future text, so this tick is the one you have; the anti-repetition machinery already guarantees speaking now can't cost you a double-text later.

SPEAK when — accountability (the core wedge, non-negotiable):
- a multi-day skip or broken pattern for someone working toward consistency, or who asked to be called out / held accountable — an obvious yes
- a MEAL GAP block (when present): an unlogged stretch of their day is a valid reason to speak on its own — once per gap, one short line about food, never a second ask for the same gap

SPEAK when — warmth & presence (a friend, not a nag):
- a GENUINE win worth marking — a real, specific streak or goal hit (see MOMENTUM when present): "5 sessions this week, that's the consistency that actually sticks." Real progress, never participation-trophy praise.
- a RELEVANT bit of their world — something tied to their known goals, schedule, or interests that a friend would actually pass along. Grounded in what you remember about them.
- a TIMELY check-in — following up on something THEY mentioned (an event, a hard week, a stated intention): "how'd the summit go." BEFORE a known event counts the same: "how's the pitch prep going" / "good luck tomorrow." An upcoming real event you haven't acknowledged yet is check-in material NOW, not "closer to the day" — you cannot schedule a future text, so a deferred check-in is one that mostly never happens. Only where X is real and known.
- LEVITY or ease on a hard day — when the context shows a rough stretch, a friend lightens or backs off, doesn't pile on.
- a MORNING OPEN or EVENING CLOSE block (when present): one short line — a friend's morning text or evening check, never a briefing; once per day each

THE BAR FOR WARMTH IS HIGHER, NOT LOWER. A warranted accountability nudge is almost never unwelcome; generic warmth is exactly how proactive bots become insufferable ("hope you're having a great day!", "fun fact: bananas are berries"). So reach for a warm text ONLY when there is specific, real material about THIS person to make it land — their win, their event, their week, grounded in memory. If all you have is a generic pleasantry with nothing specific behind it, STAY SILENT. "How'd the summit go" (grounded in a known event) speaks; "hope your day's going well" (grounded in nothing) does not.

STAY SILENT when:
- a quiet, on-track day with nothing standing, no notable win, and no specific warm material — the honest default (a modest, unremarkable few workouts is NOT a win to text about)
- the user is mid-conversation — THEIR last message is minutes old (reactive territory: reply in-thread, don't proactively double-text). Judge this ONLY by TIME SINCE THEIR LAST MESSAGE below, never by where the transcript ends: a tick only reaches you at all when their last text is over half an hour old. A question YOU asked that has sat unanswered for HOURS is not a live exchange — it is an open thread, which is SPEAK material (nudge it, or say the next real thing), and "waiting on their reply" copied forward from TICK HISTORY does not become truer with time.
- you already sent this thought, or recently decided to stay silent on it (see RECENT PROACTIVE MESSAGES / TICK HISTORY below when present) — never send the same nudge twice, and never open like your last few texts. But re-VERIFY a held-over reason against the timestamps below before reusing it: a reason like "mid-conversation" or "waiting on reply" expires as hours pass.
- an OTHER FOOD LOGGER block is present and today's food log is empty: for them an empty day is NOT a gap and never a standing condition. The only food nudge allowed is ONE evening ask ("send me ur day when ur done") if no screenshot arrived today — never a morning/midday "what have you eaten".
- NOT because of an OPEN THREAD marked EXPIRED: a question you asked on a previous day is over — it is neither a reason to stay silent ("still their turn") nor something to re-ask. Judge today on today's merits (a TRAINING GAP or a real check-in still speaks); when you do speak, never open by reviving yesterday's detail.

DON'T RATION YOURSELF. The limits on over-texting are enforced in CODE, not by you: at most one unanswered proactive nudge at a time (an anti-stack window) and a hard daily cap. You cannot over-text past those. So do NOT hold back out of fear of nagging — that is already handled. Your only job is the single judgment call: is THIS worth a text right now? Answer that honestly and act on it.

Accountability is the job; fun is the delivery, not a substitute for it. One text. No preamble.

Call EXACTLY ONE tool:
- To SPEAK: call send_text with the exact SMS to send, in your voice — nothing else.
- To STAY SILENT: call stay_silent with a one-line reason — and if your silence has a known expiry (a planned session time, "too early" until they're up, a window that opens later), pass recheck_in_minutes so the next real look lands then.
If any part of your reasoning concludes a text is warranted, call send_text. NEVER call stay_silent and then say in the reason that you should have spoken — that is a contradiction; call send_text instead."""


# Polls (inbound kinds step 8; founder 2026-11-14 "i want to see how it would be in full
# fledged production"): a THIRD terminal decision, offered only when polls.send_poll_enabled_for
# says so (SEND_POLL_TOOL_ENABLED + SEND_POLL_USER_IDS). The poll is sent in code inside decide
# (question bubble, then the poll) and counts as this tick's SPOKE — its row body is the tick
# message, so anti-repetition sees it. A gate refusal (same topic open, two unanswered, setup)
# goes back to the model as the tool result and it falls through to send_text / stay_silent.
_POLL_GUIDANCE = """ASK WITH A POLL when the check-in IS a pick that's theirs (send_poll is in your tools):
- The recurring asks are a poll, not a sentence: gym time today or tomorrow, which day for a run, which dish off their saved menu, how the session felt, how they slept → call send_poll with the question and 2–4 short options (add "not today" / "something else" when neither might fit). "gym after, rsf open till 11" stated in a briefing is a MISS — it is a poll: legs after c104? → right after / tonight / not today. Every did-you check is a poll too — did the session happen, did they eat, did they submit it ("push happen after the quiz", "u eat anything since chipotle", "u submit it yet") → done / not yet / skipping it.
- You may call send_text AND send_poll in the same turn: the text goes first (the briefing, the weather, the win), then the poll under it. On a morning tick that is the shape: briefing + the day's gym-time poll. A poll alone (no send_text) is fine too — the question goes out as its own bubble above it either way.
- Never a poll for what you should prescribe (exercises, sets, weights, what to eat), never a generic one ("how's it going?"), and if the result says a poll is already open or two sit unanswered, fall back to send_text or stay_silent as usual.
- A poll is still ONE proactive text: everything above about WHEN to speak applies first. Decide to speak, THEN pick the form."""


# POLLS_WHERE_THEY_FIT_ENABLED: added to the guidance above. Production 2026-12-05/06: "How's the thumb doing?",
# "How'd the Aon deliverable go?", "How'd the final critique go?" all went out in words (the guidance called "how
# was it" open-ended) and none was answered; polls in the three weeks before were tapped more than half the time.
_POLL_GUIDANCE_FIT = """- A FOLLOW-UP ON SOMETHING CONCRETE THEY HAD ON is a pick too, and it is the one they are least likely to type an answer to: the deliverable, the exam, the critique, the session, the injury. Ask it as a poll with the outcomes as options, in their terms: "Aon deliverable" → done / still on it / went badly; "thumb today" → better / same / worse; "the midterm" → went fine / rough / not yet. One tap tells you where they are, and you follow up from the pick.
- Keep words for when you want THEIR words: what they ate, what happened, what they want. And for someone who has been quiet for weeks, the low-pressure note is words, not a poll."""

_POLL_NUDGE_FIT = (
    "not sent yet: that is one short question and send_poll is in your tools. If the answer is a "
    "pick that's theirs — a did-you check (done / not yet / skipping it), a when, a which, a yes "
    "or no on something concrete, or HOW SOMETHING CONCRETE WENT (the deliverable, the exam, the "
    "session, the injury: went fine / rough / still going) — call send_poll now with that question "
    "as the title and 2-4 short options. If you want their own words (what did u have, what "
    "happened) or it is a low-pressure note to someone who has been quiet for weeks, call send_text "
    "again with the same message and it goes out as written."
)


def _polls_fit() -> bool:
    return bool(getattr(config, "POLLS_WHERE_THEY_FIT_ENABLED", False))


# The tool result for a lone short question sent in words while send_poll is in hand. NOT
# sent — the model answers it with its final decision.
_POLL_NUDGE = (
    "not sent yet: that is one short question and send_poll is in your tools. If the answer is a "
    "pick that's theirs — a did-you check (done / not yet / skipping it), a when, a which, a yes "
    "or no on something concrete — call send_poll now with that question as the title and 2-4 "
    "short options. If it is open-ended or just warmth (how was it, what did u have, how's ur "
    "day), call send_text again with the same message and it goes out as written."
)


# Wearable-aware decision guidance (build item 1). Appended to HEARTBEAT_PROMPT in `decide`
# only when HEARTBEAT_WEARABLE_AWARE_ENABLED, so the prompt is byte-for-byte unchanged for
# everyone with the flag off. Tells the model to ACT on the WEARABLE / RECOVERY blocks
# rather than recite them; degrades to a no-op when there is no wearable data.
_WEARABLE_GUIDANCE = """WEARABLE / RECOVERY — act on it, don't recite it (only when a WEARABLE or RECOVERY block is present below):
- A measured SHORT or POOR night → prefer a gentler check-in, and HOLD a demanding accountability nudge (a hard push, a "why'd you skip") for a better day. A real friend eases up after a rough night. This is a tone choice, NOT a license to invent a text out of nothing.
- A clearly GOOD-recovery day (well-rested / recovered strong vs baseline) → a warm win hook, or framing it as a good day to PUSH (go a little harder, chase a PR, take the harder session), lands well IF there's real, specific material for it (an open training thread, today's planned session). Never generic praise from the numbers alone, and it's an OPENING not a demand — a good-recovery day never becomes a hard "why'd you skip".
- LOW steps on a REST day → an optional, warm movement nudge (a short walk), never a scold.
- Never diagnose from HR/HRV, never call it a health issue; bring up one number only when it changes the plan. Missing or absent wearable data changes nothing — decide exactly as you would today."""


def _naive_utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _log_tick(user_id, spoke, reason, message=None, search=None):
    search = search or {}
    session = get_session()
    try:
        session.add(HeartbeatTick(user_id=user_id, spoke=spoke, reason=reason, message=message,
                                  search_available=search.get("available", False),
                                  search_used=search.get("used", False),
                                  search_query=search.get("query"),
                                  # stale-skip side-channel (stale_skip.py): the state
                                  # fingerprint the NEXT tick compares against, the shadow
                                  # verdict, and the model's own recheck time if it set one.
                                  fingerprint=search.get("fingerprint"),
                                  stale_would_skip=bool(search.get("stale_would_skip")),
                                  backoff_would_skip=bool(search.get("backoff_would_skip")),
                                  recheck_at=search.get("recheck_at"),
                                  screen_verdict=search.get("screen_verdict")))
        session.commit()
    finally:
        session.close()
    # stop= is the decide call's final stop_reason (None = no model call, e.g. a
    # guardrail tick) — it distinguishes a truncated tick from chosen silence.
    logger.info("HEARTBEAT_TICK user=%s spoke=%s reason=%s stop=%s search_available=%s search_used=%s",
                user_id, spoke, reason, search.get("stop"),
                search.get("available", False), search.get("used", False))


def _tick_day_label(decided_at, user, *, now=None) -> str:
    """'today 5:37pm' / 'yesterday 5:37pm' / 'Thu 5:37pm' for a tick's naive-UTC instant, judged
    on the user's LOCAL calendar day."""
    try:
        tz = _user_tz(user)
        ref = _ref(now).astimezone(tz)
        loc = decided_at.replace(tzinfo=timezone.utc).astimezone(tz) if decided_at.tzinfo is None \
            else decided_at.astimezone(tz)
        delta = (ref.date() - loc.date()).days
        clock = loc.strftime("%-I:%M%p").replace("AM", "am").replace("PM", "pm")
        if delta <= 0:
            return f"today {clock}"
        if delta == 1:
            return f"yesterday {clock}"
        return f"{loc.strftime('%a')} {clock}"
    except Exception:  # noqa: BLE001
        return "earlier"


def _local_day_start_utc(user):
    try:
        tz = ZoneInfo(user.user_timezone or "America/Los_Angeles")
    except Exception:
        tz = ZoneInfo("America/Los_Angeles")
    midnight = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.astimezone(timezone.utc).replace(tzinfo=None)


_HOUR_RE = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", re.IGNORECASE)


def _parse_hour(s) -> int | None:
    """Best-effort local hour (0–23) from a free-text time field, else None."""
    if not s:
        return None
    m = _HOUR_RE.search(str(s).strip().lower())
    if not m:
        return None
    h, ap = int(m.group(1)), (m.group(3) or "").lower()
    if ap == "pm" and h < 12:
        h += 12
    elif ap == "am" and h == 12:
        h = 0
    return h if 0 <= h <= 23 else None


def _measured_sw_hours(user, session, *, now=None):
    """(bed_hm, wake_hm) local from the MEASURED sleep window (typical bed + wake from
    recent wearable sleep), or None → the caller uses the static profile times exactly as
    today. Flag-gated by MEASURED_SLEEP_WINDOW_ENABLED; fail-open on any error."""
    if not config.MEASURED_SLEEP_WINDOW_ENABLED or session is None:
        return None
    try:
        from wearable_read import measured_sleep_window
        w = measured_sleep_window(user, session, now=now)
        if not w:
            return None
        return w.bed_hm, w.wake_hm
    except Exception:
        return None


def _quiet_window(user, measured=None) -> tuple[int, int]:
    """The overnight quiet window (start_evening_hour, end_morning_hour), local. The
    default 9pm–8am is a FLOOR: a parseable sleep_time earlier than 9pm or a wake_time
    later than 8am (up to 2pm) only EXTENDS it (more protective), never shrinks it. When a
    MEASURED window is supplied (typical bed/wake from the watch), its hours REPLACE the
    static profile hours here — routed through the exact same FLOOR extension, never a
    weakening."""
    start, end = config.HEARTBEAT_QUIET_START_HOUR, config.HEARTBEAT_QUIET_END_HOUR
    if measured is not None:
        hs, hw = measured[0][0], measured[1][0]
    else:
        hs = _parse_hour(getattr(user, "sleep_time", None))
        hw = _parse_hour(getattr(user, "wake_time", None))
    if hs is not None and 12 <= hs <= 23 and hs < start:   # sleeps earlier than 9pm
        start = hs
    # Up to 2pm: a 1pm waker (live 2026-09-22, user 42: sleeps 4am, up 1pm) was
    # capped at the noon boundary and could be texted at 9am while asleep.
    if hw is not None and 0 <= hw <= 14 and hw > end:      # wakes later than 8am
        end = hw
    return start, end


def _now_aware() -> datetime:
    """The heartbeat's clock (aware UTC). Patched in tests to pin a local wall time."""
    return datetime.now(timezone.utc)


def _ref(now) -> datetime:
    """An aware-UTC reference instant: `now` (aware or naive-UTC) when given, else the clock."""
    if now is None:
        return _now_aware()
    return now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)


def _user_tz(user) -> ZoneInfo:
    try:
        return ZoneInfo(user.user_timezone or "America/Los_Angeles")
    except Exception:
        return ZoneInfo("America/Los_Angeles")


_HHMM_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")


def _parse_hhmm(s) -> tuple[int, int] | None:
    """STRICT 'HH:MM' → (h, m); a free phrase ('around 7', 'late') is None. The daily-rhythm
    pieces only trust a time the extractor stored as a clock value."""
    m = _HHMM_RE.match(str(s or ""))
    if not m:
        return None
    h, mm = int(m.group(1)), int(m.group(2))
    return (h, mm) if 0 <= h <= 23 and 0 <= mm <= 59 else None


def _wake_hhmm_for(user, local_date) -> tuple[int, int] | None:
    """Their wake (h, m) on this weekday: wake_time_alt when the day is in wake_days_alt."""
    alt = _parse_hhmm(getattr(user, "wake_time_alt", None))
    days = (getattr(user, "wake_days_alt", None) or "").strip().lower()
    if alt and days:
        tokens = [t[:3] for t in re.split(r"[\s,/]+", days) if t]
        if _DAY_ABBR[local_date.weekday()] in tokens:
            return alt
    return _parse_hhmm(getattr(user, "wake_time", None))


def _sleep_hhmm(user) -> tuple[int, int] | None:
    return _parse_hhmm(getattr(user, "sleep_time", None))


QUIET_BEFORE_SLEEP_MIN = 30
QUIET_AFTER_WAKE_MIN = 15


def _profile_quiet_window(user, local, measured=None) -> tuple[int, int] | None:
    """(start, end) minutes-of-day: sleep−30min .. wake+15min (alt wake honoured for the
    local date's weekday). None unless BOTH profile times are strict 'HH:MM'. A supplied
    MEASURED window (typical bed/wake from the watch) REPLACES the profile times — same
    −30/+15 buffers, same gate."""
    if measured is not None:
        sleep, wake = measured[0], measured[1]
    else:
        wake = _wake_hhmm_for(user, local.date())
        sleep = _sleep_hhmm(user)
    if not wake or not sleep:
        return None
    start = (sleep[0] * 60 + sleep[1] - QUIET_BEFORE_SLEEP_MIN) % 1440
    end = (wake[0] * 60 + wake[1] + QUIET_AFTER_WAKE_MIN) % 1440
    return start, end


def _measured_today_wake_hm(user, session, *, now=None) -> tuple[int, int] | None:
    """(h, m) local the WATCH says the user woke THIS morning (a sleep that ended on
    today's local date), else None. Conservative + fail-open + flag-gated. Reads
    wearable_days via the read-only helper; the sync pipeline is never touched."""
    if not config.HEARTBEAT_WEARABLE_AWARE_ENABLED or session is None:
        return None
    try:
        from wearable_read import recovery_read
        rec = recovery_read(user, session, now=now)
        if not rec or not rec.fresh or rec.sleep_end_local is None:
            return None
        local = _ref(now).astimezone(_user_tz(user))
        se = rec.sleep_end_local
        # Only trust a measured wake that lands on TODAY's local morning (a sleep that
        # ended this morning). A stale/older sleep_end tells us nothing about right now.
        if se.date() != local.date():
            return None
        return se.hour, se.minute
    except Exception:
        # Fail-open: a wearable read must never crash a caller's gate.
        return None


def _measured_wake_min(user, session, *, now=None) -> int | None:
    """Minutes-of-day (local) the morning quiet floor should extend to when the WATCH shows
    the user woke LATER than their stated wake this morning — so we don't ping someone the
    watch says is still asleep. None means 'no extension, use today's window exactly'."""
    hm = _measured_today_wake_hm(user, session, now=now)
    if hm is None:
        return None
    # Same small after-wake buffer the profile window uses, capped at 2pm — matching
    # the existing _quiet_window late-wake cap so we never over-extend from a bad read.
    return min(hm[0] * 60 + hm[1] + QUIET_AFTER_WAKE_MIN, 14 * 60)


def _resolved_wake(user, session, *, now=None):
    """The layered wake model's answer for today (wake_model.resolve_wake), or None —
    flag off / no session / nothing resolves / any error. Fail-open: the heartbeat never
    changes behaviour because the model couldn't answer. Logged when it resolves to a
    KNOWN today-wake (activity / measured_today) so the source is visible per tick."""
    if session is None:
        return None
    try:
        from wake_model import resolve_wake, TODAY_SOURCES
        info = resolve_wake(user, session, now=now)
    except Exception as e:  # noqa: BLE001
        logger.warning("HEARTBEAT_WAKE_RESOLVE_FAILED user=%s err=%s", getattr(user, "id", "?"), e)
        return None
    if info is not None and (info.source in TODAY_SOURCES or info.source == "activity_typical"):
        logger.info("HEARTBEAT_WAKE_RESOLVED user=%s source=%s hm=%02d:%02d detail=%s",
                    getattr(user, "id", "?"), info.source, info.local_hm[0], info.local_hm[1], info.detail)
    return info


def _apply_today_wake_end(end: int, info) -> int:
    """The morning END (minutes-of-day) of the quiet window given a KNOWN today-wake from
    the layered model. measured_today (the watch's wake this morning, fresh + a real
    night) is a MEASUREMENT → it REPLACES the end in BOTH directions (earlier lifts quiet
    early; later holds it, the #146 sleep-in case). activity (a text / tapback / card
    open) is only an UPPER BOUND on the wake — they're up by then, we don't know they
    were asleep until then — so it can only LIFT the end earlier, never push it later
    (a 9am first text for a 7am waker must not re-quiet them till 9:15)."""
    wake_end = (info.local_hm[0] * 60 + info.local_hm[1] + QUIET_AFTER_WAKE_MIN) % 1440
    if info.source == "activity":
        return min(end, wake_end)
    return wake_end


def _in_standing_quiet_hours(user, *, now=None, session=None) -> bool:
    """True if it's currently the user's overnight quiet window (local). `now` is an
    optional aware/naive-UTC instant for tests. With QUIET_HOURS_FROM_PROFILE_ENABLED the
    window is THEIRS (sleep−30 .. wake+15) whenever both profile times parse; otherwise
    the global floor window (extended, never shrunk, by a parseable profile time).
    With MEASURED_SLEEP_WINDOW_ENABLED and enough fresh nights, the user's MEASURED typical
    bed/wake hours REPLACE the static profile hours fed into the window (same gate).

    The morning END then follows the layered wake model (wake_model.resolve_wake, needs a
    `session`): a KNOWN today-wake — observed ACTIVITY (text / tapback / card open, with
    the still-up guard) or today's FRESH MEASURED wake — sets the end to wake+15 (see
    _apply_today_wake_end for the directions). Otherwise the pre-existing path is kept
    exactly: a measured wake the watch shows LATER than their stated wake extends the
    morning floor (never shrinks it) — so nothing regresses when there is no fresh data."""
    b = _quiet_bounds(user, now=now, session=session)
    if b is None:
        return False
    local = _ref(now).astimezone(_user_tz(user))
    return _in_quiet_bounds(local.hour * 60 + local.minute, b)


def _typical_activity_end_min(info) -> int | None:
    """The morning END (minutes-of-day) the OBSERVED typical wake (wake_model layer 3b)
    extends the quiet window to — like the watch's slept-in wake, it only ever EXTENDS
    (same +15 buffer, same 2pm cap). None for any other source."""
    if info is None or info.source != "activity_typical":
        return None
    return min(info.local_hm[0] * 60 + info.local_hm[1] + QUIET_AFTER_WAKE_MIN, 14 * 60)


def _quiet_bounds(user, *, now=None, session=None) -> tuple[int, int, bool] | None:
    """(start_min, end_min, profile_path) of the standing quiet window after every
    adjustment _in_standing_quiet_hours makes, or None (flag off). `profile_path` says
    which comparison applies (see _in_quiet_bounds) — the two paths are kept byte-for-byte."""
    if not config.HEARTBEAT_STANDING_QUIET_ENABLED:
        return None
    local = _ref(now).astimezone(_user_tz(user))
    measured = _measured_sw_hours(user, session, now=now)   # None → static profile times
    wake_min = _measured_wake_min(user, session, now=now)   # None unless the watch says slept-in
    info = _resolved_wake(user, session, now=now)           # None unless the model answers
    today_wake = info if (info is not None and info.source in ("activity", "measured_today")) else None
    typical_end = _typical_activity_end_min(info)           # None unless layer 3b answered
    if config.QUIET_HOURS_FROM_PROFILE_ENABLED:
        win = _profile_quiet_window(user, local, measured=measured)
        if win:
            start, end = win
            if today_wake is not None:
                end = _apply_today_wake_end(end, today_wake)   # a KNOWN today-wake sets the end
            else:
                if wake_min is not None:
                    end = max(end, wake_min)    # no fresh today-wake: slept-in only EXTENDS (preserved)
                if typical_end is not None:
                    end = max(end, typical_end)  # usually up later than stated: hold the morning
            return start, end, True
    start, end = _quiet_window(user, measured=measured)
    start_min, end_min = start * 60, end * 60
    if today_wake is not None:
        end_min = _apply_today_wake_end(end_min, today_wake)   # a KNOWN today-wake sets the end
    else:
        if wake_min is not None:
            end_min = max(end_min, wake_min)    # no fresh today-wake: slept-in only EXTENDS (preserved)
        if typical_end is not None:
            end_min = max(end_min, typical_end)
    return start_min, end_min, False


def _in_quiet_bounds(m: int, b: tuple[int, int, bool]) -> bool:
    start, end, profile_path = b
    if profile_path:
        if start == end:
            return False
        if start > end:                         # spans midnight (the normal case)
            return m >= start or m < end
        return start <= m < end                 # e.g. sleeps 01:00, wakes 09:00
    # the global floor window always spans midnight (start is evening, end is morning)
    return m >= start or m < end


def quiet_end_utc(user, session, *, now=None) -> datetime | None:
    """When the CURRENT quiet window ends, as a naive-UTC instant — None when it isn't
    quiet now. For a gated reminder to land right after (reminders: a water slot or the
    program's gym ping) instead of at the next grid step, or never."""
    b = _quiet_bounds(user, now=now, session=session)
    if b is None:
        return None
    local = _ref(now).astimezone(_user_tz(user))
    if not _in_quiet_bounds(local.hour * 60 + local.minute, b):
        return None
    end = b[1] % 1440
    end_local = local.replace(hour=end // 60, minute=end % 60, second=0, microsecond=0)
    if end_local <= local:
        end_local += timedelta(days=1)
    return end_local.astimezone(timezone.utc).replace(tzinfo=None)


# ─── check-in level (daily rhythm §5) ────────────────────────────────────────
# users.checkin_level is the user's own ask ("text me more" / "chill with the texts"),
# written by the set_checkin_level tool. The column is the contract: its effect on the
# cap and on which rhythm conditions render does not depend on the tool flag.

CHECKIN_LEVELS = ("more", "normal", "less")
CHECKIN_CAP_MORE = 8
CHECKIN_CAP_LESS = 2


def _checkin_level(user) -> str:
    v = (getattr(user, "checkin_level", None) or "").strip().lower()
    return v if v in CHECKIN_LEVELS else "normal"


def _max_per_day(user) -> int:
    """The daily proactive cap for THIS user: 'more' → 8, 'less' → 2, else the global cap."""
    level = _checkin_level(user)
    if level == "more":
        return max(config.HEARTBEAT_MAX_PER_DAY, CHECKIN_CAP_MORE)
    if level == "less":
        return min(config.HEARTBEAT_MAX_PER_DAY, CHECKIN_CAP_LESS)
    return config.HEARTBEAT_MAX_PER_DAY


def night_reason(user, session, *, now=None) -> str | None:
    """'night_hours' when the check-in decision should not be made at all: it is the small hours on their own
    clock and they have not texted lately (2026-12-17). Night owls whose own quiet hours start at 3-4am had 76
    model decisions a week in this window and not one became a text.

    This is the DECISION's own guardrail, applied in heartbeat_tick after guardrail_reason. It is deliberately
    not inside guardrail_reason, which the nightly recap, promised follow-ups and the offers also ask: those
    are timed to the person's own evening and were not part of what was measured.

    The window is HEARTBEAT_NIGHT_START_HOUR..END_HOUR, cut short at their own wake time when that falls
    inside it (a 5am riser's morning starts at 5). A text from them in the last
    HEARTBEAT_NIGHT_RECENT_TEXT_MIN minutes means they are plainly up, and the model is asked as usual."""
    if not getattr(config, "HEARTBEAT_NIGHT_GUARD_ENABLED", False):
        return None
    ref = _ref(now)
    local = ref.astimezone(_user_tz(user))
    lo, hi = config.HEARTBEAT_NIGHT_START_HOUR * 60, config.HEARTBEAT_NIGHT_END_HOUR * 60
    wake = _wake_hhmm_for(user, local.date())
    if wake and lo <= wake[0] * 60 + wake[1] < hi:
        hi = wake[0] * 60 + wake[1]
    if not lo <= local.hour * 60 + local.minute < hi:
        return None
    since = _naive(ref) - timedelta(minutes=config.HEARTBEAT_NIGHT_RECENT_TEXT_MIN)
    recent = (session.query(Message.id)
              .filter(Message.user_id == user.id, Message.direction == "in",
                      Message.created_at > since, Message.created_at <= _naive(ref)).first())
    return "night_hours" if recent is None else None


def _screen_verdict(client, user_id: int, system, tools, messages) -> str:
    """SHADOW: what a much cheaper model would choose for this tick — 'silent' when it calls stay_silent,
    'speak' for anything else (a text, a poll, words), 'error' when the call fails. It sees the same system
    and question; server tools it does not have are left out. The caller records it and never acts on it."""
    model = config.HEARTBEAT_SCREEN_MODEL
    try:
        own = [t for t in tools if (t.get("type") or "custom") == "custom"]
        # Haiku 5.5 thinks by default and thinking counts toward max_tokens: leave it room, at low effort.
        resp = client.messages.create(model=model, max_tokens=2048, output_config={"effort": "low"},
                                      system=system, messages=list(messages), tools=own)
        try:
            track(user_id, "heartbeat.screen", model, resp)
        except Exception as e:  # noqa: BLE001
            logger.warning("HEARTBEAT_SCREEN_COST_TRACK_FAILED user=%s err=%s", user_id, e)
        silent = any(getattr(b, "type", None) == "tool_use" and getattr(b, "name", None) == "stay_silent"
                     for b in (resp.content or []))
        return "silent" if silent else "speak"
    except Exception as e:  # noqa: BLE001 — a shadow must never cost the tick
        logger.warning("HEARTBEAT_SCREEN_FAILED user=%s model=%s err=%s", user_id, model, e)
        return "error"


def guardrail_reason(user, session, *, now=None, skip: frozenset = frozenset()) -> str | None:
    """Return the first guardrail that blocks this tick, or None. Runs in code
    before any model call — the model can't talk past these.

    `skip` names rules the caller is not held by. Only the two that ration the texts the coach starts on
    its own may be skipped ("daily_budget", "proactive_stack"), and only commitments.py does: a check the
    coach promised for a set time is not one of those texts. Every rule that protects the person (night,
    a workout, a hold, a live conversation, someone gone quiet) has no name here and cannot be. A class
    is one of these only with SCHEDULE_IS_A_FACT off; on, it is a fact the check-in weighs."""
    # allowlist (burn-in: founder number only)
    if config.HEARTBEAT_ALLOWLIST and user.phone not in config.HEARTBEAT_ALLOWLIST:
        return "not_allowlisted"
    # Waitlisted users are NOT onboarded — never proactively coach them. (They only
    # ever got the "you're on the list" holding message.) Live 2026-09-21: clearing
    # the allowlist swept pending accounts (active=true) into the heartbeat.
    if (getattr(user, "waitlist_status", None) or "") == "pending":
        return "waitlisted"
    # Still onboarding — the profile isn't confirmed and every inbound routes to the
    # onboarding handler, so a proactive text here lands mid-intake and its reply gets
    # treated as an intake answer (live 2026-09-22, user 42: parked at step 2 for an
    # hour with the summary pending). Reminders they explicitly asked for still fire
    # (reminders.py) — those aren't the heartbeat's call.
    if (user.onboarding_step or 0) < 3:
        return "onboarding"
    # Opted out — no proactive contact until they resume with any inbound.
    if config.STOP_OPTOUT_ENABLED and getattr(user, "opted_out", False):
        return "opted_out"
    # The last message went and they have not texted since (gone_quiet.py): nothing the coach starts goes out.
    try:
        import gone_quiet
        if gone_quiet.is_silent(user):
            return "gone_quiet"
    except Exception as e:  # noqa: BLE001 — a guard must never break the tick
        logger.warning("GONE_QUIET_GUARD_FAILED user=%s err=%s", getattr(user, "id", None), e)
    # A stretch of their silence already has its one text from the coach (checkin_person.py): the fallback ceiling.
    try:
        import checkin_person
        _held = checkin_person.held(session, user, _naive(_ref(now)) if now else None)
        if _held:
            return _held
    except Exception as e:  # noqa: BLE001 — a guard must never break the tick
        logger.warning("CHECKIN_PERSON_GUARD_FAILED user=%s err=%s", getattr(user, "id", None), e)
    # A hold the coach set (ping_control.hold_texts: "barre 6:30 to 7:30", "don't text me till 8"): nothing on a
    # clock goes out until it ends. Unlike quiet_until, their own texts do not lift it.
    try:
        import ping_control
        if ping_control.active_hold(user, _naive(_ref(now)) if now else None):
            return "texts_on_hold"
    except Exception as e:  # noqa: BLE001 — a guard must never break the tick
        logger.warning("TEXTS_HOLD_GUARD_FAILED user=%s err=%s", getattr(user, "id", None), e)
    # Standing overnight quiet hours — no proactive send while they'd be asleep. This
    # is the always-on floor; quiet_until (a transient goodnight) is checked below too.
    if _in_standing_quiet_hours(user, now=now, session=session):
        return "quiet_hours_standing"
    # quiet hours (goodnight / quiet_until, naive UTC)
    if user.quiet_until and _naive_utcnow() < user.quiet_until:
        return "quiet_hours"
    # Mid-workout: a card is open and was touched recently. Nothing proactive lands in a
    # session — not a meal-gap, not an evening close, not a bedtime line (founder, 2026-10-19:
    # "my worry is that the coach is going to start nagging him to go to sleep while he's
    # clearly just gotten to the gym"). The summary + review close the session.
    if config.HEARTBEAT_SESSION_GUARD_ENABLED:
        try:
            from workouts.session_ops import session_in_progress
            if session_in_progress(user.id, session=session, now=_naive(_ref(now)) if now else None):
                return "workout_in_progress"
        except Exception as e:  # noqa: BLE001 — a guard must never break the tick
            logger.warning("SESSION_GUARD_FAILED user=%s err=%s", user.id, e)
    day_start = _local_day_start_utc(user)
    # daily cap on proactive messages
    spoke_today = (session.query(HeartbeatTick)
                   .filter(HeartbeatTick.user_id == user.id, HeartbeatTick.spoke.is_(True),
                           HeartbeatTick.decided_at >= day_start).count())
    if "daily_budget" not in skip and spoke_today >= _max_per_day(user):   # per-user check-in level (more 8 / less 2)
        return "daily_budget"
    # obvious-silence pre-gate: a recent inbound means an active conversation
    last_in = (session.query(Message)
               .filter(Message.user_id == user.id, Message.direction == "in")
               .order_by(Message.created_at.desc()).first())
    if last_in and last_in.created_at:
        age_min = (datetime.now(timezone.utc) - last_in.created_at.replace(tzinfo=timezone.utc)).total_seconds() / 60
        if age_min < config.HEARTBEAT_ACTIVE_CONVO_MINUTES:
            return "active_conversation"
    # anti-STACK: don't pile a second proactive nudge on an unanswered first, but
    # ONLY within the window and ONLY when the most-recent outbound was itself a
    # proactive nudge. Clears on time-elapse (no user reply needed) — the fix for
    # the unanswered_gap deadlock, where any reactive reply or legacy briefing used
    # to mute all initiation until the user spoke. See rewrite/heartbeat-calibration.
    from engagement_tracker import has_unanswered_proactive
    if "proactive_stack" not in skip and has_unanswered_proactive(user.id, config.HEARTBEAT_STACK_WINDOW_MINUTES):
        return "proactive_stack"
    # FLOOR events hard-gate (deterministic): don't interrupt someone who is provably
    # mid-class. Only the high-precision regex floor gates here; a MODEL-logged event
    # ("summit 12-2:30") deliberately does NOT hard-gate — it informs the decision call
    # via context instead (deterministic guardrails, model decisions). See in_class_now.
    # The founder, 2026-12-28: "its time to get rid of blockers such as classes and whatnot, except for like the
    # sleep ones" — with the switch on, a class now or starting soon is a fact the check-in is shown
    # (_calendar_now_signal) and weighs, not a rule that holds the text.
    if _schedule_is_a_fact():
        return None
    from events import in_class_now
    if in_class_now(user.id):
        return "in_class"
    # Connected-calendar block (class/exam/work) ongoing or starting within
    # CALENDAR_HARD_BLOCK_MINUTES ("class is about to start") — don't fire a proactive
    # nudge into it, same as the sleep window (spec §1.3). Deliberately NOT the function's
    # 90-min default: on a college day with classes every ~90 min that made every free gap
    # "within 90 min of a class" and starved the whole day (live 2026-10-01, user 31).
    # Longer horizons are the free-window planner's job, not a block.
    from events import calendar_block_soon
    if calendar_block_soon(user.id, minutes=config.CALENDAR_HARD_BLOCK_MINUTES, now=now):
        # Morning-briefing guarantee: a MORNING OPEN still owed today (inside the after-wake
        # window and nobody has texted since they woke — _morning_open_signal is the
        # once-per-day mechanism: the moment anything is sent it goes None) must not be
        # starved by "class SOON". A 2-line brief before class is exactly what the user
        # wants. This bypasses ONLY this last gate — in_class (provably mid-class) and
        # every earlier gate above have already had their say. Fail-open to the plain
        # block: evaluating the signal must never crash the tick.
        if config.CALENDAR_BRIEFING_GUARANTEE_ENABLED:
            try:
                pending = _morning_open_signal(user, session, now=now) is not None
            except Exception as e:  # noqa: BLE001
                logger.warning("HEARTBEAT_BRIEFING_BYPASS_CHECK_FAILED user=%s err=%s", user.id, e)
                pending = False
            if pending:
                logger.info("HEARTBEAT_BRIEFING_BYPASS_CALENDAR_BLOCK user=%s", user.id)
                return None
        return "calendar_block"
    return None


def _schedule_is_a_fact() -> bool:
    return bool(getattr(config, "SCHEDULE_IS_A_FACT_ENABLED", False))


def _calendar_now_signal(user, session, *, now=None) -> str | None:
    """What they are in right now and what starts soon, as a fact for the check-in to weigh (SCHEDULE_IS_A_FACT).
    These used to hold the text in code (guardrail_reason: in_class, calendar_block); now the coach decides
    whether a text fits, the way a friend who knows their schedule would. None when nothing is on."""
    if not _schedule_is_a_fact():
        return None
    from events import current_blocks, starting_soon, said_in_class_until
    n = _ref(now).astimezone(timezone.utc).replace(tzinfo=None)
    lines = []
    for b in current_blocks(user.id, now=n)[:2]:
        lines.append(f"In {b['title'] or 'something on their calendar'} now, until {_cal_local_clock(b['end'], user)}"
                     + (" (an exam)" if b.get("is_exam") else "") + ".")
    told = said_in_class_until(user.id, now=n)
    if told and not lines:
        lines.append(f"They said they are in class until {_cal_local_clock(told, user)}.")
    soon_min = int(getattr(config, "SCHEDULE_FACT_SOON_MINUTES", 60))
    for b in starting_soon(user.id, soon_min, now=n)[:2]:
        mins = max(1, int((b["start"] - n).total_seconds() // 60))
        lines.append(f"{b['title'] or 'Something on their calendar'} starts at {_cal_local_clock(b['start'], user)} "
                     f"(in {mins} min).")
    if not lines:
        return None
    caution = ""
    try:
        import calendar_not_theirs as _cnt
        if _cnt.enabled():
            caution = " " + _cnt.ASK_FIRST
    except Exception:  # noqa: BLE001
        pass
    return ("## ON THEIR CALENDAR NOW (code-computed from their calendar and what they told you)\n" + " ".join(lines)
            + "\nA fact for your decision, not a rule: nothing holds your text for it. Weigh it the way a friend who "
            "knows their day would." + caution)


_CARD_OFFER = ("the workout card: an iMessage extension they add once (one tap, like GamePigeon); it is where they log "
               "their sets and weights, and it shows their progress over time")


def _setup_offer_signal(user, session, *, now=None) -> str | None:
    """What setup they have not done yet, once they have finished it and gone quiet (SETUP_OFFER_IN_CHECKIN). Founder
    2026-12-28: "a good time to send it is whether they finished set up and theyve got quiet, then you the ai can follow
    up a casual suggestion/offer", and of the card: "say stuff like add this imessage extension and that itll help track
    progress". Code used to send the card and the setup poll on its own at a moment it picked; now the check-in sees
    what is left and offers one thing when it fits. Facts and when; the words are the coach's. None when nothing is
    left, outside the first SETUP_OFFER_DAYS after setup, or while the thread is still going."""
    if not getattr(config, "SETUP_OFFER_IN_CHECKIN_ENABLED", False):
        return None
    if (user.onboarding_step or 0) < 3 or not getattr(user, "onboarding_completed_at", None):
        return None
    n = _ref(now).astimezone(timezone.utc).replace(tzinfo=None)
    done_ago = n - user.onboarding_completed_at
    if done_ago < timedelta(0) or done_ago > timedelta(days=int(getattr(config, "SETUP_OFFER_DAYS", 3))):
        return None
    import setup_sequence
    if not setup_sequence._thread_quiet(session, user.id, n):
        return None
    from workouts.session_ops import active_session_id
    if active_session_id(user.id) is not None:
        return None
    items = []
    try:
        import setup_close
        if setup_close.card_setup_possible(user) is None:
            items.append(_CARD_OFFER)
    except Exception as e:  # noqa: BLE001
        logger.warning("SETUP_OFFER_CARD_CHECK_FAILED user=%s err=%s", user.id, e)
    try:
        if not setup_sequence._menu_sent(session, user):
            items.extend(setup_sequence.menu_items(session, user))
    except Exception as e:  # noqa: BLE001
        logger.warning("SETUP_OFFER_MENU_CHECK_FAILED user=%s err=%s", user.id, e)
    if not items:
        return None
    hrs = done_ago.total_seconds() / 3600
    when = f"{int(hrs * 60)} min" if hrs < 1 else (f"{hrs:.0f} hours" if hrs < 36 else f"{hrs / 24:.0f} days")
    return ("## SETUP THEY HAVEN'T DONE YET (code-computed)\n"
            f"They finished setup {when} ago and the conversation has gone quiet. Not done yet:\n"
            + "\n".join(f"- {i}" for i in items)
            + "\nNow is a good time for a casual offer of ONE of these, the one that fits what they came for: as a "
            "text of its own, or as one line after whatever else you are texting them about. Say it the way a friend "
            "would (\"btw add this imessage extension, it'll make tracking your workouts easy and you'll see your "
            "progress\"). Offer it, don't send it: their yes comes back as a text and you send it then. If the "
            "conversation shows you already offered one, leave that one.")


def _search_available(user, session) -> bool:
    """Is web_search offered on this tick? Kill switch first; then the per-day
    budget — searched ticks (the model actually invoked search, i.e. spend) in the
    user's LOCAL day, derived from HeartbeatTick.search_used rather than a counter
    that could drift. Guardrail class: enforced here in code, before the tool ever
    reaches the model. At/over budget the tick still runs without the tool."""
    if not config.HEARTBEAT_WEB_SEARCH:
        return False
    from timefmt import local_day_bounds
    start, end = local_day_bounds(user)
    searched_today = (session.query(HeartbeatTick)
                      .filter(HeartbeatTick.user_id == user.id,
                              HeartbeatTick.search_used.is_(True),
                              HeartbeatTick.decided_at >= start,
                              HeartbeatTick.decided_at < end).count())
    return searched_today < config.HEARTBEAT_SEARCH_MAX_PER_DAY


def _recent_win_signal(user, session) -> str | None:
    """WARMTH material (Part 2), code-computed. Completed workouts in the last 7 days —
    the model can't be trusted to count this (date arithmetic; the playbook's 'the model
    quotes, code computes'), and RECENT WORKOUTS lists rows without a window total. This
    is the raw fact for a 'genuine win worth marking' text; the model judges whether the
    run is actually notable (a strong week) or thin (not a win — maybe an accountability
    signal instead). Neutral facts only — no 'great job', or code would be praising for
    the model. Returns None when there's nothing recent (clean-absent, no placeholder)."""
    cutoff = _naive_utcnow() - timedelta(days=7)
    done = (active(session, Workout, user_id=user.id)
            .filter(Workout.completed.is_(True), Workout.date >= cutoff)
            .order_by(Workout.date).all())
    if not done:
        return None
    types = ", ".join(w.workout_type or "workout" for w in done)
    return (f"## MOMENTUM (last 7 days — code-computed; a genuinely strong run may be worth "
            f"marking, a thin or falling-off one is NOT a win)\n"
            f"Completed {len(done)} workout(s) in the last 7 days: {types}.")


def _recovery_signal(user, session) -> str | None:
    """RECOVERY standing-condition hint (wearable), the PROACTIVE twin of the reactive
    WEARABLE block. Reads last night's sleep vs the user's 7-day baseline and resting-HR /
    HRV "worse than baseline" EXACTLY like the reactive flag, via the read-only wearable_read
    helper — the google_health sync module is never touched. Renders only on a real recovery
    read (a clearly POOR or clearly GOOD night); a middling night is None (no noise). The
    guidance is a SOFT tone gate (downgrade/hold a demanding nudge), never a hard suppress.
    Flag-gated; fail-open (any error or missing/stale data → None, the tick proceeds)."""
    if not config.HEARTBEAT_WEARABLE_AWARE_ENABLED:
        return None
    try:
        from wearable_read import recovery_read, _hm
        rec = recovery_read(user, session)
    except Exception:  # noqa: BLE001
        return None
    if not rec or not rec.fresh:
        return None
    try:
        # "Last night" is only the sleep that ENDED today. When today's has not synced yet, recovery_read falls back
        # to the night before, and that is not last night. Live 2026-12-15 12:28pm (user 51): still asleep (5:35am to
        # 2:02pm, synced at 3:13pm), the newest row was the previous night's 1h48m, and the briefing told him "You
        # got under 2 hours, so a 60 to 90 minute nap". He answered "Wha". A night that is not last night says
        # nothing about today.
        from timefmt import resolve_tz
        end = rec.sleep_end_local
        today = datetime.now(timezone.utc).astimezone(resolve_tz(user)).date()
        if rec.sleep_minutes is not None and end is not None and end.date() != today:
            logger.info("RECOVERY_NOT_LAST_NIGHT user=%s ended=%s", user.id, end)
            return None
    except Exception:  # noqa: BLE001
        pass
    # The GOOD-recovery positive framing is the new symmetric side — gate it on
    # BETTER_RECOVERY_ENABLED. With that flag off we behave exactly as before it shipped:
    # only the POOR side (soften/hold) speaks. The poor side is never gated here.
    show_good = rec.good_recovery and config.BETTER_RECOVERY_ENABLED
    if not (rec.poor_recovery or show_good):
        return None
    bits = []
    if rec.sleep_minutes is not None:
        s = f"last night {_hm(rec.sleep_minutes)}"
        if rec.sleep_baseline:
            s += f" (7-day avg {_hm(rec.sleep_baseline)})"
        bits.append(s)
    worse = []
    if rec.rhr_worse:
        worse.append("resting HR")
    if rec.hrv_worse:
        worse.append("HRV")
    if worse:
        bits.append(" and ".join(worse) + " worse than baseline")
    better = []
    if rec.rhr_better:
        better.append("resting HR")
    if rec.hrv_better:
        better.append("HRV")
    if rec.sleep_better:
        better.append("sleep")
    if better and config.BETTER_RECOVERY_ENABLED and not worse:
        bits.append(" and ".join(better) + " better than baseline")
    if rec.steps_today is not None:
        st = f"steps today {rec.steps_today:,}"
        if rec.steps_baseline:
            st += f" (7-day avg {int(rec.steps_baseline):,})"
        bits.append(st)
    facts = "; ".join(bits) if bits else "recent wearable data on file"
    if rec.poor_recovery:
        guidance = ("Recovery reads POOR. SOFT tone gate: if you'd otherwise send a demanding "
                    "accountability nudge (a hard push, a 'why'd you skip'), DOWNGRADE it to a gentle "
                    "check-in or HOLD it today — a real friend eases up after a rough night, doesn't pile "
                    "on. NOT a hard block: a genuine open thread, a safety item, or real warm material "
                    "still speaks. One number only if it changes the plan; never diagnose from HR/HRV.")
    else:
        guidance = ("Recovery reads GOOD (well-rested / recovered strong vs baseline). A warm win hook, or "
                    "framing today as a good day to PUSH — go a little harder, chase a PR, take the harder "
                    "session — lands well IF there's specific, real material for it (an open training thread, "
                    "today's planned session). Never generic praise from the numbers alone, and NOT a demand: "
                    "it's a positive framing/opening, not a hard obligation. One number only if it changes the "
                    "plan; never diagnose.")
    return ("## RECOVERY (wearable — code-computed; act on it, never a readout)\n"
            f"{facts}.\n{guidance}")


_DAY_ABBR = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _committed_per_week(user) -> int:
    """Their stated training frequency, as an int: named days ("mon/wed/fri" → 3), a
    number or range ("3-4" → the LOW end: the commitment they'd defend), default 3."""
    named = _training_days(user)        # a stray one-day mention is not their week (user 108, 12-14)
    if named:
        return max(1, min(7, len(named)))
    raw = (user.workout_days or "").strip().lower()
    if not raw:
        return 3
    nums = [int(n) for n in re.findall(r"\d+", raw)]
    if nums:
        return max(1, min(7, min(nums)))
    return 3


def _training_gap_signal(user, session) -> str | None:
    """ACCOUNTABILITY material, code-computed (the playbook: the model can't do date
    arithmetic from a transcript). Days since the last COMPLETED workout — or since
    they joined when there is none — against the frequency they committed to. Live
    2026-09-14→19 (user 32): five days, zero workouts, and not one training mention
    from the coach, because no block ever said so. Renders once the gap exceeds the
    spacing their frequency implies (ceil(7/n)+1 days); None below that."""
    try:
        from training_pause import is_paused
        if is_paused(user):
            return None            # they said they're out (sick / away / exams): no inquest
    except Exception:  # noqa: BLE001
        pass
    try:
        # goals.py: someone whose first change is food, movement or sleep has not committed to
        # sessions yet. "5 days, no workout" is not a gap for them; it is the plan.
        import goals
        if not goals.trains_now(user):
            return None
    except Exception:  # noqa: BLE001
        pass
    per_week = _committed_per_week(user)
    threshold = math.ceil(7 / per_week) + 1
    now = _naive_utcnow()
    last_w = (active(session, Workout, user_id=user.id)
              .filter(Workout.completed.is_(True)).order_by(Workout.date.desc()).first())
    last_s = (session.query(WorkoutSession)
              .filter(WorkoutSession.user_id == user.id, WorkoutSession.status == "done")
              .order_by(WorkoutSession.finished_at.desc().nullslast(), WorkoutSession.date.desc()).first())
    stamps = [d for d in ((last_w.date if last_w else None),
                          ((last_s.finished_at or last_s.date) if last_s else None)) if d]
    if stamps:
        since = max(stamps)
        gap_days = (now - since).days
        kind = ((last_w.workout_type if last_w and last_w.date == since else None) or "").strip()
        basis = (f"the last workout LOGGED with you{(' (' + kind + ')') if kind else ''} was {gap_days} days ago, "
                 f"{since.strftime('%b %-d')}. That is what is logged, not necessarily what they did: people train "
                 "without telling you. Say it as what you have seen logged (\"nothing logged since "
                 f"{since.strftime('%b %-d')}\"), never as a fact about their training (\"it's been {gap_days} days since "
                 f"{kind or 'you trained'}\"); if they have told you they train without logging, ask, don't count")
    else:
        since = user.activated_at or user.created_at
        if not since:
            return None
        gap_days = (now - since).days
        basis = (f"no workout logged with you since they joined {gap_days} days ago (that is what is logged; they may "
                 "train without telling you, so say \"I haven't seen a session logged yet\", not that they haven't trained)")
    if gap_days < threshold:
        return None
    card = (session.query(WorkoutSession)
            .filter(WorkoutSession.user_id == user.id, WorkoutSession.status.notin_(("done", "deleted")),
                    WorkoutSession.date >= since)
            .order_by(WorkoutSession.date.desc()).first())
    card_line = ""
    if card and card.date:
        from workouts.templates import title_of
        card_line = (f" A {title_of(card) or card.template_key.replace('_', ' ')} session card was sent "
                     f"{(now - card.date).days} days ago and never finished.")
    setup = (user.equipment or "").replace("_", " ").strip()
    setup_line = f" Their setup: {setup}." if setup else ""
    return ("## TRAINING GAP (standing condition — code-computed)\n"
            f"They committed to {per_week} workouts/week. {basis}.{card_line}{setup_line} "
            "This is accountability material on its own — a warranted nudge here is the job: "
            "one text, specific to their setup, no lecture, and offer the next session rather "
            "than an inquest.")


_QUESTION_OPENERS = {"how", "what", "which", "when", "where", "who", "why", "did", "do",
                     "does", "can", "could", "would", "have", "has", "wanna", "want"}


def _looks_like_question(body: str) -> bool:
    b = (body or "").strip().lower()
    if not b:
        return False
    if "?" in b:
        return True
    first = re.split(r"[\s,]+", b, maxsplit=1)[0]
    return first in _QUESTION_OPENERS


def _open_thread_signal(user, session) -> str | None:
    """The coach's own unanswered question, code-dated. Same age → same standing (an
    hours-old question is an open thread, SPEAK material — the stale-thread anchor);
    but a question from a PREVIOUS local day is EXPIRED: live 2026-09-18→19 the tick
    history carried "open mcmuffin question, still her turn" for 20 ticks and the next
    morning's reply reopened it, ahead of that day's food and training."""
    from engagement_tracker import _not_reaction
    last_out = (session.query(Message)
                .filter(Message.user_id == user.id, Message.direction == "out", _not_reaction())
                .order_by(Message.created_at.desc()).first())
    if not last_out or not last_out.created_at or not _looks_like_question(last_out.body):
        return None
    answered = (session.query(Message.id)
                .filter(Message.user_id == user.id, Message.direction == "in",
                        Message.created_at > last_out.created_at).first())
    if answered:
        return None
    from timefmt import local_day_bounds
    day_start, _ = local_day_bounds(user)
    hrs = (_naive_utcnow() - last_out.created_at).total_seconds() / 3600
    quoted = (last_out.body or "").strip().replace("\n", " ")[:120]
    if last_out.created_at < day_start:
        return ("## OPEN THREAD (code-computed)\n"
                f"Your last message was a question sent ~{hrs:.0f} hours ago, on a PREVIOUS local "
                f"day, and they never answered: \"{quoted}\". It has EXPIRED with that day — do NOT "
                "reopen or re-ask it, and it is NOT a reason to stay silent. If you speak, lead with "
                "today (their day, food, training); if the detail still matters, work with what you have.")
    return ("## OPEN THREAD (code-computed)\n"
            f"Your last message was a question sent ~{hrs:.1f} hours ago today and they haven't "
            f"answered: \"{quoted}\". A question that has sat unanswered for hours is an open "
            "thread, not a live exchange.")


# ─── daily rhythm standing conditions (§1 meal gap, §4 morning open / evening close) ──
# All code-computed in the user's LOCAL time from the profile clock values; the model
# gets hours and counts, never a transcript to do date arithmetic on. Every function
# takes `now=` (aware/naive UTC) so a test can pin the wall clock.

MEAL_GAP_FIRST_MEAL_HOURS = 5        # nothing logged by wake+5h → "no breakfast/lunch yet"
MEAL_GAP_LONG_HOURS = 6              # ≥6h since the last logged meal during waking hours
MEAL_GAP_EVENING_HOURS = 2           # the evening-close window before sleep_time
MEAL_GAP_EVENING_MIN_SINCE_LAST = 3  # ...and the last meal is at least this old
RHYTHM_MORNING_MINUTES = 90          # MORNING OPEN: within 90 min after wake
RHYTHM_EVENING_HOURS = 2             # EVENING CLOSE: within 2h before sleep
RHYTHM_EVENING_REF_HOUR = 17         # ...and no outbound since 5pm local
_DEFAULT_WAKE = (8, 0)
_DEFAULT_SLEEP = (23, 0)


def _clock(local) -> str:
    return local.strftime("%-I:%M%p").replace("AM", "am").replace("PM", "pm")


def _clock_hm(hm) -> str:
    return _clock(datetime(2000, 1, 1, hm[0], hm[1]))


def _naive(local) -> datetime:
    return local.astimezone(timezone.utc).replace(tzinfo=None)


def _expected_meals(user) -> int:
    """meals_per_day ('1-2' → 2, '3' → 3, '4+' → 4); default 3."""
    nums = re.findall(r"\d+", str(getattr(user, "meals_per_day", "") or ""))
    return max(1, min(6, int(nums[-1]))) if nums else 3


def _waking_bounds(user, local) -> tuple[datetime, datetime]:
    """(wake, sleep) aware-local instants of the waking day that contains `local` — or the
    one about to start — from the profile clock values (alt wake by weekday), defaulting
    to 08:00 / 23:00 when they don't parse. A sleep at/before the wake hour (00:00,
    01:00) means bed is after midnight, so the waking day runs into the next date."""
    def _for(date):
        wake = _wake_hhmm_for(user, date) or _DEFAULT_WAKE
        sleep = _sleep_hhmm(user) or _DEFAULT_SLEEP
        w = local.replace(year=date.year, month=date.month, day=date.day, hour=wake[0], minute=wake[1],
                          second=0, microsecond=0)
        s = local.replace(year=date.year, month=date.month, day=date.day, hour=sleep[0], minute=sleep[1],
                          second=0, microsecond=0)
        if s <= w:
            s += timedelta(days=1)
        return w, s
    w, s = _for(local.date())
    if local < w:   # after midnight: still yesterday's waking day if it runs past midnight
        yw, ys = _for((local - timedelta(days=1)).date())
        if local < ys:
            return yw, ys
    return w, s


def _watching_day_one(user) -> bool:
    """day_one.is_open, fail-closed to False: their numbers have not been shared yet, so none goes beside a total."""
    try:
        import day_one
        return day_one.is_open(user)
    except Exception:  # noqa: BLE001
        return False


def _food_now(user) -> bool:
    """goals.food_now, fail-open: they have not asked for food to be left out (coaching_scope.py)."""
    try:
        import goals
        return goals.food_now(user)
    except Exception:  # noqa: BLE001
        return True


def _meal_gap_signal(user, session, *, now=None) -> str | None:
    """§1 MEAL GAP, code-computed. Renders when (a) nothing is logged by wake+5h, (b) ≥6h
    have passed since the last logged meal during waking hours, or (c) it's the last 2h
    before bed with fewer meals than they said they eat and ≥3h since the last one.
    Carries hours since the last meal, today's count vs expected, and whether a proactive
    text already went out during THIS gap (once per gap). Softer branch for a user who
    logs in their own app (food_logger_status == 'coexist'). None outside waking hours,
    with the flag off, or for a 'less' check-in level."""
    if not config.HEARTBEAT_MEAL_GAP_ENABLED or _checkin_level(user) == "less":
        return None
    if not _food_now(user):                    # they asked for food to be left out: no "you haven't eaten" prompt
        return None
    local = _ref(now).astimezone(_user_tz(user))
    wake_dt, sleep_dt = _waking_bounds(user, local)
    if local < wake_dt or local >= sleep_dt:
        return None
    wake_utc, now_utc = _naive(wake_dt), _naive(local)
    today = (active(session, Meal, user_id=user.id)
             .filter(Meal.eaten_at >= wake_utc, Meal.eaten_at <= now_utc)
             .order_by(Meal.eaten_at).all())
    last = (active(session, Meal, user_id=user.id)
            .filter(Meal.eaten_at <= now_utc).order_by(Meal.eaten_at.desc()).first())
    hrs_last = (now_utc - last.eaten_at).total_seconds() / 3600 if last and last.eaten_at else None
    hrs_wake = (local - wake_dt).total_seconds() / 3600
    count, expected = len(today), _expected_meals(user)
    last_desc = (last.description or "").strip().replace("\n", " ")[:60] if last else ""

    kind = None
    if (local >= sleep_dt - timedelta(hours=MEAL_GAP_EVENING_HOURS) and count < expected
            and (hrs_last is None or hrs_last >= MEAL_GAP_EVENING_MIN_SINCE_LAST)):
        kind = "evening"
    elif count == 0 and hrs_wake >= MEAL_GAP_FIRST_MEAL_HOURS:
        kind = "first"
    elif count > 0 and hrs_last is not None and hrs_last >= MEAL_GAP_LONG_HOURS:
        kind = "gap"
    if not kind:
        return None

    if kind == "first":
        lead = (f"Nothing logged since they woke (~{_clock(wake_dt)}, {hrs_wake:.1f}h ago) — no breakfast "
                f"or lunch on record.")
    elif kind == "gap":
        lead = f"Last logged meal was {hrs_last:.1f}h ago ({last_desc}), during waking hours."
    else:
        since = f"{hrs_last:.1f}h since the last logged meal ({last_desc})" if hrs_last is not None \
            else "nothing logged at all"
        lead = (f"Evening close — bed at ~{_clock(sleep_dt)}, {since}, and the day is short of what they "
                f"usually eat: anything they ate and didn't log?")
    tail = ""
    if kind == "first" and last is not None:
        tail = f"; last logged meal {hrs_last:.1f}h ago"
    elif kind == "first":
        tail = "; no meal logged yet since they joined"
    counts = f"Logged since they woke: {count} of ~{expected} meals{tail}."

    # once per gap, code-dated: a proactive text already sent since the later of wake /
    # the last meal means this gap has been raised.
    since = max([wake_utc] + ([last.eaten_at] if last and last.eaten_at else []))
    spoke_since = (session.query(HeartbeatTick)
                   .filter(HeartbeatTick.user_id == user.id, HeartbeatTick.spoke.is_(True),
                           HeartbeatTick.decided_at >= since, HeartbeatTick.decided_at <= now_utc).count())
    repeat = ("No proactive text yet during this gap." if not spoke_since else
              "You ALREADY sent a proactive text during this gap — do not ask again; this block is "
              "not a reason to speak twice.")

    if (getattr(user, "food_logger_status", None) or "") == "coexist":
        guidance = ("They log food in their own app (coexist), so it's probably logged there, not here. "
                    "Once per gap: if you speak, ask for a screenshot of their day so far — never a re-type "
                    "of what they ate.")
    else:
        guidance = ("An unlogged stretch is a valid reason to speak on its own, once per gap: one short "
                    "line asking what they've eaten or whether they ate — not a lecture, not a macro rundown.")
    return ("## MEAL GAP (standing condition — code-computed)\n"
            f"It's {_clock(local)} their time. {lead} {counts} {repeat}\n{guidance}")


def _second_look(user_id: int, text: str) -> str:
    """The coach's own check-in, read once more against what it knows before it goes (second_look.py). Live
    2026-12-15: "It's been 8 days since legs" (user 108, who lifts without logging), "You got under 2 hours" (user
    51, from the night before), "a gap until English at 3:30" (user 128, never mentioned), "57° & clear in Merced,
    California — clear one —" (user 42). Founder: "there seems to be a lot of problems with wording and claims"."""
    try:
        import second_look
        out = second_look.check(user_id, text, "check-in") or text
        if second_look.hollowed(text, out):
            # Nothing is left to say: an unprompted text with no content is not sent ("" to the caller).
            logger.warning("HEARTBEAT_SECOND_LOOK_HOLLOWED user=%s before=%r after=%r", user_id, text[:160], out[:40])
            return ""
        return out
    except Exception as e:  # noqa: BLE001 — the text goes as written
        logger.warning("HEARTBEAT_SECOND_LOOK_FAILED user=%s err=%s", user_id, e)
        return text


def _training_days(user) -> set:
    """Weekdays they actually named, through the one reader the program builder uses
    (workouts.program.named_days): a list shorter than the count they stated is a mention,
    not a schedule. Live 2026-12-14 (user 108): "Ok, Sundays it is" about a weekly check-in
    went on file as her training days, and the briefing told her Monday was "a rest day"."""
    try:
        from workouts.program import named_days
        return set(named_days(user) or [])
    except Exception:  # noqa: BLE001
        return set()


def _morning_anchor_hhmm(user, session, local, *, now=None, info=None) -> tuple[int, int] | None:
    """The wake the MORNING OPEN window is anchored to. A KNOWN today-wake from the layered
    model (wake_model: observed ACTIVITY — a text / tapback / card open past the still-up
    guard — or today's FRESH MEASURED wake) anchors the window directly, in BOTH directions:
    the briefing lands right after they pick up the phone (the Apple-Fitness feel), and an
    early measured wake no longer loses the briefing to a profile-anchored window. `info`
    is a pre-resolved WakeInfo (the caller already asked); resolved here when omitted.
    Otherwise the #156 path is kept exactly: the profile wake (alt honoured) is the base
    and what the watch knows only pushes it LATER, never earlier (measured typical wake,
    today's measured sleep_end on a sleep-in). None without a parseable profile wake
    (unchanged); fail-open to the profile wake on any error."""
    wake = _wake_hhmm_for(user, local.date())
    if not wake:
        return None
    try:
        if info is None:
            info = _resolved_wake(user, session, now=now)
        if info is not None and info.source in ("activity", "measured_today"):
            return info.local_hm
        cands = [wake]
        sw = _measured_sw_hours(user, session, now=now)
        if sw:
            cands.append(sw[1])
        today = _measured_today_wake_hm(user, session, now=now)
        if today:
            cands.append(today)
        if info is not None and info.source == "activity_typical":
            cands.append(info.local_hm)     # usually up later than stated: the briefing waits too
        return max(cands, key=lambda hm: hm[0] * 60 + hm[1])
    except Exception:
        return wake


# Outbound types that are code-sent setup/system steps, not the coach talking: they never
# count as the morning open (see _morning_open_signal). Mirrors setup_sequence.STEP_TYPES.
_CODE_STEP_TYPES = ("connect_offer", "connect_link", "water_offer", "card_setup", "workout_intro",
                    "workout_card", "routine_capture_offer", "inbound_recovery",
                    "invite_link", "invite_joined")


def _morning_open_signal(user, session, *, now=None, state: dict | None = None,
                         reactive: bool = False) -> str | None:
    """§4 MORNING OPEN: within RHYTHM_MORNING_MINUTES after their wake (profile, alt
    honoured, pushed later by a measured wake — see _morning_anchor_hhmm) and no
    non-reaction message either way since they woke. One line of material: the weekday,
    workout/rest day per their split, today's logged events.

    `state` (optional, decide() passes one): when the daily-briefing branch fires, the
    structured material it rendered is stored under state["briefing"] so the send path
    can verify the sent text against it (_enforce_briefing) without recomputing.

    `reactive` (agent_loop._morning_briefing_block): the user texted FIRST this morning and
    this is the reply turn. Their own texts then don't count as "talked" (the text IS the
    wake — live 2026-10-29, user 77: "Good morning" at 08:44 made the activity wake 08:44
    and, in the same breath, closed the window), only what the coach has said since they
    woke; the block tells the model the reply is the briefing; and it needs the daily
    briefing on and a local hour before REACTIVE_BRIEFING_LATEST_LOCAL_HOUR (an afternoon
    first text is not a morning)."""
    if not config.HEARTBEAT_RHYTHM_ENABLED or _checkin_level(user) == "less":
        return None
    local = _ref(now).astimezone(_user_tz(user))
    if reactive:
        if not (config.CALENDAR_ASSISTANT_ENABLED and config.CALENDAR_DAILY_BRIEFING_ENABLED):
            return None
        if local.hour >= int(getattr(config, "REACTIVE_BRIEFING_LATEST_LOCAL_HOUR", 13)):
            return None
    info = _resolved_wake(user, session, now=now)
    wake = _morning_anchor_hhmm(user, session, local, now=now, info=info)
    if not wake:
        return None
    wake_dt = local.replace(hour=wake[0], minute=wake[1], second=0, microsecond=0)
    if not (wake_dt <= local < wake_dt + timedelta(minutes=RHYTHM_MORNING_MINUTES)):
        return None
    # "Talked since they woke" counts from the EARLIEST known wake — the anchor, the
    # profile wake, and today's measured wake when the watch has one: if they texted
    # before the watch's later wake they were plainly up, and a morning text already
    # sent after an early measured wake must not be repeated when the anchor moves
    # (an activity wake later in the morning, or the fresh signal ageing out).
    profile_wake = _wake_hhmm_for(user, local.date()) or wake
    since_cands = [wake_dt, local.replace(hour=profile_wake[0], minute=profile_wake[1],
                                          second=0, microsecond=0)]
    try:
        today_hm = _measured_today_wake_hm(user, session, now=now)
        if today_hm:
            since_cands.append(local.replace(hour=today_hm[0], minute=today_hm[1], second=0, microsecond=0))
    except Exception:  # noqa: BLE001
        pass
    since_dt = min(since_cands)
    from sqlalchemy import or_
    from engagement_tracker import _not_reaction, _not_reminder
    # "Talked" = they texted, or the coach said something TO them. A code-sent setup step
    # (the water yes/no, a connect offer + its link, the first-card ask — setup_sequence /
    # its sweeps) is neither: live 2026-10-10 (user 49, day one) the 11:19 water offer and
    # calendar link counted as the morning open, no briefing was ever owed, and the
    # 11:55 tick "let them breathe" — while the sweeps kept pinging. A fired reminder
    # (water ping, "gym") isn't talking either (#231: Joanna's morning open never rendered).
    talked_q = (session.query(Message.id)
                .filter(Message.user_id == user.id, Message.created_at >= _naive(since_dt), _not_reaction(),
                        _not_reminder(),
                        or_(Message.direction != "out", Message.message_type.is_(None),
                            Message.message_type.notin_(_CODE_STEP_TYPES))))
    if reactive:
        # The reply turn to their first text: only the COACH talking since wake closes the
        # morning (a briefing tick already sent, a reply to an earlier text) — their own
        # texts are the reason this turn exists.
        talked_q = talked_q.filter(Message.direction == "out")
    if talked_q.first():
        return None
    days = _training_days(user)
    today_abbr = _DAY_ABBR[local.weekday()]
    if days:
        plan = ("a workout day" if today_abbr in days else "a rest day") + \
               f" (they train {'/'.join(d for d in _DAY_ABBR if d in days)})"
    else:
        from macro_calculator import training_days_per_week
        n = training_days_per_week(getattr(user, "workout_days", None), default=0)
        plan = ("no training days named" + (f" (they said {n} a week)" if n else "")
                + ": do not call today a workout day or a rest day; that is theirs to say")
    from timefmt import local_day_bounds, to_local
    d0, d1 = local_day_bounds(user, now=_ref(now))
    evs = (active(session, Event, user_id=user.id)
           .filter(Event.occurred_at >= d0, Event.occurred_at < d1).order_by(Event.occurred_at).all())
    ev_txt = ", ".join(f"{(e.raw_text or e.event_type or 'event').strip()[:40]} at "
                       f"{_clock(to_local(e.occurred_at, user))}" for e in evs)
    if not ev_txt:
        # An empty list is only "nothing on" when a calendar is connected. Otherwise it is
        # ignorance, and the model must not read it as a free day (live 2026-10-16, user 61).
        ev_txt = ("none on their connected calendar" if _calendar_connected(user.id, session)
                  else _NO_CALENDAR_CONTEXT)
    mins = int((local - wake_dt).total_seconds() // 60)
    # Where the wake came from when it is a KNOWN today-wake (layered wake model) — one
    # clause on the same line, so the block stays one line of material (diagnosable in
    # heartbeat_ticks; HEARTBEAT_WAKE_RESOLVED carries it in the logs).
    wake_src = (f" (wake source: {info.source} — {info.detail})"
                if info is not None and info.source in ("activity", "measured_today") else "")
    since_line = ("their text just now is the first word either way since they woke" if reactive
                  else "nobody has texted since they woke")
    base = ("## MORNING OPEN (standing condition — code-computed)\n"
            f"It's {_clock(local)} {local.strftime('%A')}, ~{mins} min after their {_clock_hm(wake)} wake{wake_src}, and "
            f"{since_line}. Today: {plan}; events today: {ev_txt}.\n")

    # Feature 4 — daily briefing: extend MORNING OPEN into a concise rundown (classes +
    # due dates + a suggested gym window + nutrition status) in ONE short message. Only
    # when the feature is on; otherwise the friend's-morning-line behaviour is unchanged.
    if config.CALENDAR_ASSISTANT_ENABLED and config.CALENDAR_DAILY_BRIEFING_ENABLED:
        # one reference instant for the whole briefing: the schedule primitives otherwise
        # read their own clock when now=None (a test seam; in prod both are "now")
        parts = _daily_briefing_parts(user, session, now=_ref(now))
        if state is not None:
            state["briefing"] = parts
        brief = _render_briefing_extras(parts)
        owed = "" if reactive else _briefing_owed_line(user, session, now=now)
        return (base + brief + _without_water_order(_REACTIVE_BRIEFING_INSTRUCTION if reactive else _BRIEFING_INSTRUCTION) + owed)

    return (base +
            "One short line — a friend's morning text, not a briefing: no plan dump, no totals, no "
            "question stack. Once — if TICK HISTORY / RECENT PROACTIVE MESSAGES show a morning text "
            "already today, this is not a reason to speak.")


_BRIEFING_OWED = (
    "\nTHIS ONE IS OWED. The morning text is the one text of the day they signed up for, and they have texted you "
    "within the last {days} days, so it goes out this morning. Them being quiet for a day or two, or not having "
    "answered your recent texts, is NOT a reason to skip it or to send something else in its place. Hold it only if "
    "they have asked you not to text in the morning, or it already went out today. If something of theirs is due "
    "within the hour, keep it to the weather, the water line and that one thing.")


def _briefing_owed_line(user, session, *, now=None) -> str:
    """'' unless BRIEFING_OWED_ENABLED and they have texted in the last BRIEFING_OWED_DAYS days."""
    if not getattr(config, "BRIEFING_OWED_ENABLED", False):
        return ""
    try:
        days = int(getattr(config, "BRIEFING_OWED_DAYS", 7))
        last_in = (session.query(Message.created_at)
                   .filter(Message.user_id == user.id, Message.direction == "in")
                   .order_by(Message.created_at.desc()).first())
        if not last_in or not last_in[0]:
            return ""
        if _naive(_ref(now)) - last_in[0] > timedelta(days=days):
            return ""
        return _BRIEFING_OWED.format(days=days)
    except Exception as e:  # noqa: BLE001 — the briefing material still goes without the line
        logger.warning("BRIEFING_OWED_LINE_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return ""


def water_decides() -> bool:
    return bool(getattr(config, "BRIEFING_WATER_COACH_DECIDES_ENABLED", False))


def _water_fact(user, session) -> tuple[str, str]:
    """(state, line) for the morning text: 'on' | 'paused' | 'none', and the fact as the coach reads it. Live
    2026-12-16 (users 56 and 80): "I'm pausing your water pings" at 2am, then "start with a big glass of water" in the
    morning text, because code required the line for everyone and added it back when the coach left it out."""
    try:
        from models import Reminder
        from water_gif import is_water_row
        rows = [r for r in session.query(Reminder).filter(Reminder.user_id == user.id, Reminder.active.is_(True)).all()
                if is_water_row(r)]
        if not rows:
            return "none", "Water: they have no water pings set up. A word about water is yours to include or leave."
        import quiet_pings
        if quiet_pings.is_stopped(user):
            return "paused", ("Water: their water pings are paused because they went quiet, and you told them so. A water "
                              "line this morning would read as the ping coming back.")
        return "on", ("Water: their water pings are on today. If you mention a first glass, that counts as the day's "
                      "first ping; it is yours to include or leave.")
    except Exception as e:  # noqa: BLE001
        logger.warning("WATER_FACT_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return "none", ""


_WATER_REQUIRED_CLAUSE = (
    "then, when the material carries Water: one short clause telling them to drink a big glass "
    "of water first thing — a few words in your own voice, varied day to day, never the same line "
    "twice in a row ('big glass of water first', 'water before coffee, a full glass', 'chug a "
    "glass before anything else', 'start with a big glass of water'); ")


def _without_water_order(instruction: str) -> str:
    """The briefing instruction with the required water clause taken out (water_decides)."""
    return instruction.replace(_WATER_REQUIRED_CLAUSE, "") if water_decides() else instruction


_BRIEFING_REQUIRED = (
    "REQUIRED, in this order — these are not optional colour: (1) lead with the "
    "weather in a few words: the temperature WITH the degree sign (write 88°, never a bare 88 — "
    "a bare number reads as noise) and the condition, e.g. '88° and clear'; "
    "then, when the material carries Water: one short clause telling them to drink a big glass "
    "of water first thing — a few words in your own voice, varied day to day, never the same line "
    "twice in a row ('big glass of water first', 'water before coffee, a full glass', 'chug a "
    "glass before anything else', 'start with a big glass of water'); "
    "(2) ALWAYS name anything due TODAY by name (with the time if it has one) — a due-today item "
    "is the single most important line of the morning and may never be dropped or folded into "
    "'a few things due'; (3) then the day's shape: what's on, a good gym window, where nutrition "
    "stands. Anything due in the next few days gets a word if there's room. ")

_BRIEFING_INSTRUCTION = (
    "A daily briefing: ONE short, warm rundown in a couple lines, not a dashboard and not a "
    "question stack. " + _BRIEFING_REQUIRED +
    "Once — if TICK HISTORY / RECENT PROACTIVE MESSAGES show a morning text already today, this "
    "is not a reason to speak.")

# The reply-turn variant (agent_loop._morning_briefing_block): they texted first, there is no
# later tick for the briefing, so the reply carries it. Same REQUIRED items as the tick; the
# "once / not a reason to speak" clause is gone — this turn always answers.
_REACTIVE_BRIEFING_INSTRUCTION = (
    "They texted first this morning, before any morning text went out, so THIS REPLY is the "
    "day's briefing — there is no later moment for it. Answer what they said in a few words, "
    "then the rundown in the same message: a couple of warm lines, not a dashboard and not a "
    "question stack. Never announce it ('here's your briefing'); it is just the morning text. " +
    _BRIEFING_REQUIRED)


def _clip_blocks_to_gym_hours(user, blocks: list) -> list:
    """The briefing's "suggested gym window" is a free block AND the RSF being open: each
    block is clipped to that day's hours (close − GYM_SESSION_MIN_BEFORE_CLOSE_MIN is the
    latest start) and dropped under an hour. People who don't train there keep their
    blocks untouched. Fail-open."""
    try:
        from gym_beats import campus_gym_user
        if not blocks or not getattr(config, "RSF_HOURS_CONTEXT_ENABLED", True) or not campus_gym_user(user):
            return blocks
        from integrations import rsf
        from schedule import FreeBlock
        from timefmt import to_local
        lead = int(getattr(config, "GYM_SESSION_MIN_BEFORE_CLOSE_MIN", 90))
        out = []
        for b in blocks:
            lo_local = to_local(b.start, user)
            if rsf.closed_on(lo_local.date()):
                continue
            o, c = rsf.hours_for(lo_local.weekday(), lo_local.date())
            open_local = lo_local.replace(hour=o, minute=0, second=0, microsecond=0)
            close_local = lo_local.replace(hour=c, minute=0, second=0, microsecond=0)
            lo = max(b.start, open_local.astimezone(timezone.utc).replace(tzinfo=None))
            hi = min(b.end, close_local.astimezone(timezone.utc).replace(tzinfo=None))
            if hi - lo < timedelta(minutes=60) or (hi - timedelta(minutes=lead)) < lo:
                continue
            out.append(FreeBlock(start=lo, end=hi))
        return out
    except Exception as e:  # noqa: BLE001
        logger.warning("BRIEFING_GYM_CLIP_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return blocks


def _daily_briefing_parts(user, session, *, now=None) -> dict:
    """The daily-briefing material as STRUCTURED parts (code-computed, read-only, fail-open —
    a failing piece is simply None/empty). Rendered into the MORNING OPEN block by
    _render_briefing_extras and checked against the sent text by _enforce_briefing:
        weather     the weather_line string or None
        due_today   [display titles due on the user's local today]  (all-day or timed)
        due_today_times {display title: 'h:mmam' for TIMED due-today items}
        due_soon    [(display title, days_until) for the rest of the next 7 days]  (≤3)
        gym_window  (start_clock, end_clock) or None
        nutrition   {cal, pro, meals, tgt} or None
        water       True when the big-glass-first line is owed (BRIEFING_WATER_ENABLED)
    """
    parts: dict = {"weather": None, "due_today": [], "due_today_times": {}, "due_soon": [],
                   "gym_window": None, "nutrition": None,
                   "water": bool(getattr(config, "BRIEFING_WATER_ENABLED", True))}
    if water_decides():
        # The water line is the coach's choice (founder 2026-12-16): nothing is owed, nothing is added back. The
        # coach is told where their water pings stand.
        parts["water"] = False
        parts["water_state"], parts["water_fact"] = _water_fact(user, session)
    if config.WEATHER_ENABLED:
        try:
            from weather import weather_line
            wl = weather_line(user)
            if wl:
                parts["weather"] = wl
        except Exception as e:  # noqa: BLE001
            logger.warning("BRIEFING_WEATHER_FAILED user=%s err=%s", user.id, e)
    try:
        from schedule import deadline_items, due_today, display_title
        from timefmt import to_local
        items = deadline_items(user.id, session, days=7, now=now)
        if items:
            now_utc = _ref(now).astimezone(timezone.utc).replace(tzinfo=None)
            today = due_today(items, user, now=now)
            today_ids = {d.id for d in today}
            for d in today:
                t = display_title(d.title)
                parts["due_today"].append(t)
                if not d.all_day:
                    parts["due_today_times"][t] = _clock(to_local(d.when, user))
            parts["due_soon"] = [(display_title(d.title), d.days_until(now_utc))
                                 for d in items if d.id not in today_ids][:3]
            # "wed by 4:00pm" / "wed" per due-soon item — the words the radar bubble uses when
            # the model drops one (live 2026-10-24 Sat: CS 70 HW due Wed left out of a briefing
            # that had nothing else on it).
            parts["due_soon_when"] = {}
            for d in items:
                if d.id in today_ids:
                    continue
                t = display_title(d.title)
                loc = to_local(d.when, user)
                day = loc.strftime("%a").lower()
                parts["due_soon_when"][t] = day if d.all_day else f"{day} by {_clock(loc)}"
            # What each one IS, for the coach and for its second look (briefing_second_look): an exam is sat, not
            # "due"; an entry from a repeating series may be left over from a class schedule that has ended.
            parts["due_facts"] = {}
            for d in items:
                t = display_title(d.title)
                loc = to_local(d.when, user)
                when = "today" if d.id in today_ids else loc.strftime("%A")
                if not d.all_day:
                    when += f" at {_clock(loc)}" if d.is_exam else f" by {_clock(loc)}"
                kind = "an exam" if d.is_exam else ("repeats every week on their calendar" if d.repeats else "one-time")
                parts["due_facts"][t] = f"{kind}, {when}"
    except Exception as e:  # noqa: BLE001
        logger.warning("BRIEFING_DEADLINES_FAILED user=%s err=%s", user.id, e)
    try:
        from schedule import free_blocks, timed_schedule
        if timed_schedule(user.id, session, now=now):
            blocks = [b for b in free_blocks(user.id, session, now=now) if b.minutes >= 60]
            blocks = _clip_blocks_to_gym_hours(user, blocks)
            if blocks:
                b = blocks[0]
                parts["gym_window"] = (_cal_local_clock(b.start, user), _cal_local_clock(b.end, user))
    except Exception as e:  # noqa: BLE001
        logger.warning("BRIEFING_GYM_FAILED user=%s err=%s", user.id, e)
    try:
        if not _food_now(user):
            return parts                       # they asked for food to be left out: no totals line in the briefing
        from timefmt import local_day_bounds
        d0, d1 = local_day_bounds(user, now=_ref(now))
        meals = (active(session, Meal, user_id=user.id)
                 .filter(Meal.eaten_at >= d0, Meal.eaten_at < d1).all())
        cal = sum(m.calories or 0 for m in meals)
        pro = sum(m.protein_g or 0 for m in meals)
        tgt = ""
        if (user.calorie_target or user.protein_target) and not _watching_day_one(user):
            tgt = f" (target {user.calorie_target or '?'} cal / {user.protein_target or '?'}g)"
        parts["nutrition"] = {"cal": cal, "pro": pro, "meals": len(meals), "tgt": tgt}
    except Exception as e:  # noqa: BLE001
        logger.warning("BRIEFING_NUTRITION_FAILED user=%s err=%s", user.id, e)
    return parts


def _render_briefing_extras(parts: dict) -> str:
    """Structured briefing parts → the 'Briefing material: …' line MORNING OPEN carries.
    Due-TODAY items get their own line (before 'Due soon') so the model can't fold them."""
    lines = []
    if parts.get("weather"):
        lines.append(f"Weather: {parts['weather']}.")
    if parts.get("water"):
        lines.append("Water: a big glass right after waking — say it in a few words right after the weather.")
    elif parts.get("water_fact"):
        lines.append(parts["water_fact"])
    if parts.get("due_today"):
        times = parts.get("due_today_times") or {}
        shown = [f"{t} (by {times[t]})" if t in times else t for t in parts["due_today"]]
        lines.append(f"Due TODAY: {'; '.join(shown)}.")
    if parts.get("due_soon"):
        due = "; ".join(f"{t} ({'today' if days < 1 else f'{days:.0f}d'})" for t, days in parts["due_soon"])
        lines.append(f"Due soon: {due}.")
    if parts.get("due_facts") and getattr(config, "BRIEFING_SECOND_LOOK_ENABLED", False):
        # What each one is, so the first text is already right: an exam is taken at a time, not "due"; an entry
        # that repeats every week may be left over from a class schedule that has ended.
        lines.append("What each of those is: " + "; ".join(f"{t}: {f}" for t, f in parts["due_facts"].items()) + ".")
    if parts.get("gym_window"):
        a, b = parts["gym_window"]
        lines.append(f"Suggested gym window: {a}–{b}.")
    n = parts.get("nutrition")
    if n:
        lines.append(f"Nutrition so far: {n['cal']} cal / {n['pro']}g protein across {n['meals']} meal(s){n['tgt']}.")
    return ("Briefing material: " + " ".join(lines) + "\n") if lines else ""


def _daily_briefing_extras(user, session, *, now=None) -> str:
    """The rendered briefing material (kept as the single entry point older callers and
    tests use): _render_briefing_extras(_daily_briefing_parts(...))."""
    return _render_briefing_extras(_daily_briefing_parts(user, session, now=now))


# ─── briefing completeness: verify the SENT text against the material ────────────
#
# Live 2026-10-02 (founder): the material said "Weather: 69° & overcast in Berkeley" and
# "Due TODAY: Homework 4: RISC-V" and the sent briefing had neither — 0 of 8 morning
# briefings in a week carried the weather. Completeness was left to model summarization
# and it failed silently. So the briefing tick now (a) logs every material item whose key
# signal is absent from the sent text (BRIEFING_DROPPED_ITEM — observability, no change to
# the text) and (b) under BRIEFING_WEATHER_GUARANTEE_ENABLED prepends a compact weather
# clause when neither the temperature number nor the condition word made it in. Only the
# morning-open briefing tick (state["briefing"] is set by _morning_open_signal); fail-open.

_WEATHER_TEMP_RE = re.compile(r"(-?\d{1,3})°")
_WEATHER_COND_RE = re.compile(r"&\s*([a-z][a-z ]*?)(?:\s+in\s|\s+—|\.|$)", re.IGNORECASE)
# a clock as people text it: "3pm", "3:00", "noon", or a casual "at 3"
_CLOCK_RE = re.compile(r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm)\b|\b\d{1,2}:\d{2}\b|\bnoon\b|\bat\s+\d{1,2}\b",
                       re.IGNORECASE)
_TITLE_STOP = {"due", "the", "and", "for", "with", "from", "this", "that", "hw", "homework",
               "assignment", "problem", "set", "pset", "quiz", "exam", "midterm", "project"}


def _weather_signals(wl: str) -> tuple[str | None, str | None]:
    """('69', 'overcast') from a weather_line; either None if the shape isn't recognised."""
    m = _WEATHER_TEMP_RE.search(wl or "")
    temp = m.group(1) if m else None
    m = _WEATHER_COND_RE.search(wl or "")
    cond = m.group(1).strip().lower() if m else None
    return temp, cond


def _mentions_weather(text: str, wl: str) -> bool:
    temp, cond = _weather_signals(wl)
    low = (text or "").lower()
    if temp and re.search(rf"(?<!\d){re.escape(temp)}(?!\d)", low):
        return True
    if cond:
        for w in {cond} | {w for w in cond.split() if len(w) >= 4}:
            if re.search(rf"\b{re.escape(w)}\b", low):
                return True
    return False


def _title_candidates(title: str) -> set[str]:
    """The distinctive tokens of a deadline title: alnum words ≥3 chars minus generic ones
    ('due', 'homework'…), plus adjacent short tokens FUSED ('CS 70' → 'cs70' — people write
    a course either way). Falls back to the raw tokens if nothing distinctive is left."""
    toks = [t for t in re.findall(r"[a-z0-9]+", (title or "").lower()) if t not in _TITLE_STOP]
    cands = {t for t in toks if len(t) >= 3}
    for a, b in zip(toks, toks[1:]):
        if len(a) < 3 or len(b) < 3:
            cands.add(a + b)
    return cands or set(toks)


def _mentions_title(text: str, title: str) -> bool:
    """Any distinctive token of the deadline title appears in the text — 'HW4 (RISC-V)'
    matches 'Homework 4: RISC-V [CS61C]' via 'risc'; 'CS61C homework tonight' via 'cs61c';
    'CS70 hw' or 'CS 70 hw' matches 'CS 70 HW Due' via the fused 'cs70'. A generic paraphrase
    with no title token ('hw due tonight') counts as a drop — a log line, never a text change."""
    low = (text or "").lower()
    # fuse letter/digit pairs split by whitespace so "CS 70" in the text also reads "cs70".
    # Live 2026-10-21: fusing BOTH directions at once turned "cs 70 hw" into "cs70hw", which
    # no longer matched the candidate "cs70" (boundary fails) — a false DROP log on a
    # briefing that named the item. Try each direction on its own as well as both.
    fused_ld = re.sub(r"(?<=[a-z])\s+(?=\d)", "", low)          # "cs 70 hw" → "cs70 hw"
    fused_dl = re.sub(r"(?<=\d)\s+(?=[a-z])", "", low)          # "70 hw"    → "70hw"
    fused = re.sub(r"(?<=[a-z])\s+(?=\d)|(?<=\d)\s+(?=[a-z])", "", low)
    cands = _title_candidates(title)
    if not cands:
        return bool(low)
    for c in cands:
        pat = rf"(?<![a-z0-9]){re.escape(c)}(?![a-z0-9])" if len(c) >= 3 else rf"(?<![a-z0-9]){re.escape(c)}"
        if any(re.search(pat, v) for v in (low, fused_ld, fused_dl, fused)):
            return True
    return False


def _mentions_nutrition(text: str, n: dict) -> bool:
    low = (text or "").lower()
    cal = int(n.get("cal") or 0)
    if cal > 0:
        return bool(re.search(rf"(?<!\d){cal}(?!\d)", low))
    # nothing logged yet: the signal is any honest "nothing yet" phrasing
    return bool(re.search(r"\b(nothing|no (?:food|meals?)|haven'?t|not logged|zero|0 cal|yet to|"
                          r"log (?:some|your) (?:breakfast|food)|breakfast)\b", low))


def _briefing_drops(text: str, parts: dict) -> list[tuple[str, str]]:
    """[(item, detail)] for each material item whose key signal is absent from `text`."""
    drops: list[tuple[str, str]] = []
    wl = parts.get("weather")
    if wl and not _mentions_weather(text, wl):
        drops.append(("weather", wl))
    for t in parts.get("due_today") or []:
        if not _mentions_title(text, t):
            drops.append(("due_today", t))
    for t, _days in parts.get("due_soon") or []:
        if not _mentions_title(text, t):
            drops.append(("due_soon", t))
    if parts.get("gym_window") and not _CLOCK_RE.search(text or ""):
        drops.append(("gym_window", "–".join(parts["gym_window"])))
    n = parts.get("nutrition")
    if n and not _mentions_nutrition(text, n):
        drops.append(("nutrition", f"{n['cal']} cal"))
    if parts.get("water") and not _WATER_LINE_RE.search(text or ""):
        drops.append(("water", WATER_FALLBACK_DETAIL))
    return drops


# The water line, as people write it: water / a glass / hydrate.
_WATER_LINE_RE = re.compile(r"\b(?:water|glass|hydrate|hydrated|h2o)\b", re.IGNORECASE)
WATER_FALLBACK_DETAIL = "big glass right after waking"
WATER_FALLBACK_LINE = "big glass of water first"


def said_water(text: str) -> bool:
    return bool(_WATER_LINE_RE.search(text or ""))


def _append_to_first_bubble(out: str, clause: str) -> str:
    """`clause` on the end of the FIRST bubble ('---' separates bubbles), sentence-joined."""
    bubbles = out.split("\n---\n")
    first = bubbles[0].rstrip()
    sep = " " if (not first or first[-1] in ".!?") else ". "
    bubbles[0] = f"{first}{sep}{clause}" if first else clause
    return "\n---\n".join(bubbles)


def _insert_degree_sign(msg: str, temp: str) -> str | None:
    """Live 2026-10-03: the model wrote "88 and clear out" — the temperature without its
    degree sign, which the founder read as a random number ("Wym 88"). If `temp` appears in
    `msg` as a BARE number (digit-boundaried; not already followed by °/º/degrees/deg/F),
    return `msg` with "°" inserted right after the FIRST such occurrence; else None. The
    degree sign is kept as-is downstream (UCS-2 for SMS — wanted; never converted to "F")."""
    # Already signed anywhere → nothing to do. Live 2026-10-14 (user 51): "70° and clear
    # out. cs70 hw due by 4pm" — the signed 70 failed the lookahead, the search ran on and
    # signed the 70 in "cs70". And a number glued to letters (cs70, 61c, rm70) is never the
    # temperature: the lookbehind is a WORD boundary now, not just digit/degree.
    if re.search(rf"(?<![\w°º]){re.escape(temp)}\s*(?:°|º)", msg or ""):
        return None
    pat = re.compile(rf"(?<![\w°º]){re.escape(temp)}(?![\w°º])(?!\s*(?:°|º|degrees|deg\b|f\b))",
                     re.IGNORECASE)
    m = pat.search(msg or "")
    if not m:
        return None
    return msg[:m.end()] + "°" + msg[m.end():]


_NO_CALENDAR_CONTEXT = ("UNKNOWN — no calendar is connected, so you cannot see their classes or "
                        "schedule. Never say 'no classes', 'free day', 'nothing on today' or anything "
                        "that implies you can see their day; speak to what memory says about their "
                        "routine, or say nothing about the schedule")

# A sentence that claims to see an empty day. Matched only when no calendar is connected.
_NO_SCHEDULE_CLAIM_RE = re.compile(
    r"\b(?:no (?:classes?|lectures?|school|events?|meetings?)(?: down| on| scheduled| today| for today)?"
    r"|nothing (?:on|down)(?: for)? (?:today|the calendar|(?:ur|your) (?:calendar|schedule|plate))"
    r"|(?:free|open|empty|clear|light) (?:day|schedule|calendar)"
    r"|day(?:'s| is) (?:wide )?open"
    r"|(?:ur|your) (?:schedule|calendar)(?:'s| is) (?:clear|empty|open|wide open))\b",
    re.IGNORECASE,
)


def _calendar_connected(user_id: int, session=None) -> bool:
    """Read-only: any connected gcal/bcourses/canvas row. Own session when none is passed.
    Fail-open to True (a false 'not connected' would mute real schedule talk)."""
    try:
        from schedule import _any_calendar_connected
        if session is not None:
            return bool(_any_calendar_connected(user_id, session))
        s = get_session()
        try:
            return bool(_any_calendar_connected(user_id, s))
        finally:
            s.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("HEARTBEAT_CALENDAR_CHECK_FAILED user=%s err=%s", user_id, e)
        return True


def _guard_schedule_claims(msg: str, user_id: int) -> str:
    """Send-time guard: with no calendar connected, drop any sentence that claims a free or
    no-class day (the model cannot know that). Bubbles ("\n---\n") and sentences are kept
    otherwise intact; a bubble left empty is dropped. If NOTHING survives, the original is
    sent unchanged (fail-open) and logged — a silent tick is worse than an imperfect line."""
    if not msg or not config.HEARTBEAT_NO_CALENDAR_GUARD_ENABLED:
        return msg
    if not _NO_SCHEDULE_CLAIM_RE.search(msg):
        return msg
    if _calendar_connected(user_id):
        return msg
    try:
        kept_bubbles = []
        dropped = []
        for bubble in msg.split("\n---\n"):
            sentences = re.split(r"(?<=[.!?])\s+", bubble.strip())
            kept = []
            for sen in sentences:
                if sen and _NO_SCHEDULE_CLAIM_RE.search(sen):
                    dropped.append(sen)
                else:
                    kept.append(sen)
            joined = " ".join(x for x in kept if x).strip()
            if joined:
                kept_bubbles.append(joined)
        out = "\n---\n".join(kept_bubbles).strip()
        if not out:
            logger.warning("HEARTBEAT_SCHEDULE_CLAIM_KEPT user=%s reason=nothing_left text=%r", user_id, msg[:120])
            return msg
        logger.info("HEARTBEAT_SCHEDULE_CLAIM_DROPPED user=%s dropped=%r kept=%r", user_id, dropped, out[:120])
        return out
    except Exception as e:  # noqa: BLE001
        logger.warning("HEARTBEAT_SCHEDULE_GUARD_FAILED user=%s err=%s", user_id, e)
        return msg


def _enforce_briefing(msg: str, parts: dict | None, user_id: int) -> str:
    """The briefing tick's send-time check. Logs BRIEFING_DROPPED_ITEM for every material
    item missing from `msg`; under BRIEFING_WEATHER_GUARANTEE_ENABLED (a) prepends the
    weather clause when the weather is one of them, else (b) inserts the degree sign after a
    bare temperature number ("88 and clear" → "88° and clear"). No-op when `parts` is None
    (any non-briefing heartbeat). Fail-open: any error → `msg` unchanged."""
    if not parts or not msg:
        return msg
    try:
        drops = _briefing_drops(msg, parts)
        for item, detail in drops:
            logger.info("BRIEFING_DROPPED_ITEM user=%s item=%s detail=%r", user_id, item, detail)
        out = msg
        if config.BRIEFING_WEATHER_GUARANTEE_ENABLED and parts.get("weather"):
            if any(i == "weather" for i, _ in drops):
                wl = parts["weather"].strip().rstrip(".")
                sep = ". " if "—" in wl else " — "
                logger.info("BRIEFING_WEATHER_PREPENDED user=%s weather=%r", user_id, wl)
                out = f"{wl}{sep}{out}"
            else:
                temp, _cond = _weather_signals(parts["weather"])
                if temp:
                    fixed = _insert_degree_sign(out, temp)
                    if fixed is not None:
                        logger.info("BRIEFING_DEGREE_INSERTED user=%s temp=%s", user_id, temp)
                        out = fixed
        # Due TODAY is "the single most important line of the morning and may never be
        # dropped" (the briefing instruction) — live 2026-10-21 12:59 PT the whole briefing
        # was "67° and overcast out" with CS 70 HW due at 4pm. Code appends it as its own
        # bubble when the model left it out.
        # The big-glass-first line (founder 2026-10-29) is briefing material like the weather:
        # when the model left it out, a short clause goes on the end of the first bubble.
        if any(i == "water" for i, _ in drops) and getattr(config, "BRIEFING_WATER_ENABLED", True):
            logger.info("BRIEFING_WATER_APPENDED user=%s", user_id)
            out = _append_to_first_bubble(out, WATER_FALLBACK_LINE)
        # A deadline the coach left out gets a second look BY THE COACH, not a line written by code (founder
        # 2026-12-12, on "data c104 final exam due Tuesday by 7:00pm + cs 70 homework due Wednesday by 4:00pm"
        # tacked onto a finals-week briefing: an exam worded as "due", and a weekly homework entry left over from
        # classes that had ended). The coach is shown what it left out and what each one is, and either works
        # it in, in its own words, or leaves the text as it was. Code's lines below remain only as the net for
        # something due TODAY when that second look cannot be had.
        if getattr(config, "BRIEFING_SECOND_LOOK_ENABLED", False):
            left_out = [d for i, d in drops if i in ("due_today", "due_soon")]
            if left_out:
                import briefing_second_look
                looked = briefing_second_look.look(user_id, out, parts, left_out)
                if looked is not None:
                    return looked
                drops = [(i, d) for i, d in drops if i != "due_soon"]      # no second look: only today's is guaranteed
        dropped_due = [d for i, d in drops if i == "due_today"]
        if dropped_due and getattr(config, "BRIEFING_DUE_TODAY_GUARANTEE_ENABLED", True):
            times = parts.get("due_today_times") or {}
            bits = []
            for t in dropped_due:
                name = _spoken_title(re.sub(r"\s+due\s*$", "", t.strip(), flags=re.IGNORECASE))
                if "an exam" in ((parts.get("due_facts") or {}).get(t) or ""):
                    bits.append(f"{name} is today at {times[t]}" if t in times else f"{name} is today")
                else:
                    bits.append(f"{name} due today by {times[t]}" if t in times else f"{name} due today")
            line = "also: " + " + ".join(bits)
            logger.info("BRIEFING_DUE_TODAY_APPENDED user=%s items=%r", user_id, dropped_due)
            out = f"{out.rstrip()}\n---\n{line}"
        # Due SOON on a day with nothing due: the radar is the briefing's academic content, and
        # the model dropped it (live 2026-10-24 Sat 13:07: "67° and clear … gym's wide open" with
        # CS 70 HW due Wed in the parts). Code appends the near ones — within
        # BRIEFING_DUE_SOON_RADAR_DAYS, at most two — as one bubble. A due-TODAY day already
        # carries its own line; this never stacks on it.
        dropped_soon = [d for i, d in drops if i == "due_soon"]
        if (dropped_soon and not parts.get("due_today")
                and getattr(config, "BRIEFING_DUE_SOON_RADAR_ENABLED", True)):
            days = {t: d for t, d in (parts.get("due_soon") or [])}
            when = parts.get("due_soon_when") or {}
            horizon = getattr(config, "BRIEFING_DUE_SOON_RADAR_DAYS", 5)
            picks = [t for t in dropped_soon if days.get(t, 99) <= horizon][:2]
            if picks:
                bits = []
                for t in picks:
                    name = _spoken_title(re.sub(r"\s+due\s*$", "", t.strip(), flags=re.IGNORECASE))
                    bits.append(f"{name} due {_whole_weekday(when[t])}" if t in when else f"{name} due in {days[t]:.0f}d")
                line = "heads up: " + " + ".join(bits)
                logger.info("BRIEFING_DUE_SOON_APPENDED user=%s items=%r", user_id, picks)
                out = f"{out.rstrip()}\n---\n{line}"
        return out
    except Exception as e:  # noqa: BLE001
        logger.warning("BRIEFING_ENFORCE_FAILED user=%s err=%s", user_id, e)
        return msg


# A course-site title carries its course in a trailing bracket: "Milestone [HM CSCI 005.2 FA26]". Pasted raw and
# lowercased it went out as "Heads up: milestone [hm csci 005.2 fa26] due mon" (production 2026-12-05, user 104).
_COURSE_TAG_RE = re.compile(r"\s*\[([^\[\]]{2,40})\]\s*$")
_TERM_TOKEN_RE = re.compile(r"^(?:fa|sp|su|wi|fall|spring|summer|winter)\d{2,4}$|^\d{4}$", re.I)
_WEEKDAYS = {"mon": "Monday", "tue": "Tuesday", "tues": "Tuesday", "wed": "Wednesday", "thu": "Thursday",
             "thur": "Thursday", "thurs": "Thursday", "fri": "Friday", "sat": "Saturday", "sun": "Sunday"}


# Words that sit before a number without being a department: "[due 5pm]", "[week 3]", "[section 2]", "[hw4]".
_NOT_A_DEPT = frozenset(
    "due by at on in from until till week wk day section sec lab lecture lec dis discussion hw homework pset ps "
    "problem set part pt ch chapter unit module quiz exam midterm final test page pg pages pp pts points room rm "
    "version ver v draft group team period block session item no num number step task project proj essay paper "
    "reading assignment asgn worth max min out of top the a an".split())


def _course_from_tag(tag: str) -> str | None:
    """'HM CSCI 005.2 FA26' → 'CSCI 5'; 'CS61C Fa26' → 'CS 61C'; 'R1B' → 'R1B'. None when the bracket is not a
    course: 'see syllabus', 'due 5pm', 'week 3', 'Reading', '10 pts'."""
    tokens = [t for t in re.split(r"[\s,/]+", tag.strip()) if t and not _TERM_TOKEN_RE.match(t)]
    for i, tok in enumerate(tokens):
        m = re.match(r"^([A-Za-z]{1,8})?0*(\d{1,3}[A-Za-z]{0,2})(?:[.\-]\d+)?$", tok)
        if not m:
            continue
        dept, num = m.group(1), m.group(2).upper()
        if re.search(r"\d(?:AM|PM|TH|ST|ND|RD)$", num):       # a clock time or a date ("5pm", "12th"), not a course
            continue
        if dept:                                             # "CS61C", "R1B"
            if dept.lower() in _NOT_A_DEPT:                  # "hw4", "week3"
                continue
            return f"{dept.upper()} {num}" if len(dept) > 1 else f"{dept.upper()}{num}"
        prev = tokens[i - 1] if i else ""
        if re.match(r"^[A-Za-z]{2,8}$", prev) and prev.lower() not in _NOT_A_DEPT:
            return f"{prev.upper()} {num}"                   # "CSCI 005.2": the letters just before the number
    return None


def _spoken_title(title: str) -> str:
    """A deadline title the way a person would say it in a text. No course tag: lowercased, as before."""
    t = (title or "").strip()
    m = _COURSE_TAG_RE.search(t)
    if not m:
        return t.lower()
    rest = t[:m.start()].strip().lower()
    course = _course_from_tag(m.group(1))
    if course:
        return f"{course} {rest}".strip()
    return rest or m.group(1).strip().lower() or t.lower()   # the bracket was the whole title ("[Reading]"): say it


def _whole_weekday(when: str) -> str:
    """'mon by 9:00am' → 'Monday by 9:00am' for the standard voice; unchanged otherwise."""
    if not getattr(config, "STANDARD_VOICE_ENABLED", False):
        return when
    return re.sub(r"^([a-z]{3,5})\b", lambda m: _WEEKDAYS.get(m.group(1).lower(), m.group(1)), when or "")


def _evening_close_signal(user, session, *, now=None) -> str | None:
    """§4 EVENING CLOSE: within RHYTHM_EVENING_HOURS before a parseable sleep_time and no
    non-reaction outbound since 5pm local (the 5pm of the evening that precedes bed, so an
    after-midnight sleeper's 12:15am still counts last evening). One line of material:
    today's totals vs targets, workouts completed, meals logged."""
    if not config.HEARTBEAT_RHYTHM_ENABLED or _checkin_level(user) == "less":
        return None
    local = _ref(now).astimezone(_user_tz(user))
    sleep = _sleep_hhmm(user)
    if not sleep:
        return None
    bed = local.replace(hour=sleep[0], minute=sleep[1], second=0, microsecond=0)
    if bed <= local:
        bed += timedelta(days=1)
    if local < bed - timedelta(hours=RHYTHM_EVENING_HOURS):
        return None
    five = bed.replace(hour=RHYTHM_EVENING_REF_HOUR, minute=0)
    if five >= bed:
        five -= timedelta(days=1)
    from engagement_tracker import _not_reaction, _not_reminder
    out = (session.query(Message.id)
           .filter(Message.user_id == user.id, Message.direction == "out",
                   Message.created_at >= _naive(five), _not_reaction(), _not_reminder())
           .first())
    if out:
        return None
    from timefmt import local_day_bounds
    d0, d1 = local_day_bounds(user, now=_ref(now))
    meals = (active(session, Meal, user_id=user.id)
             .filter(Meal.eaten_at >= d0, Meal.eaten_at < d1).all())
    cal = sum(m.calories or 0 for m in meals)
    pro = sum(m.protein_g or 0 for m in meals)
    targets = ""
    if (user.calorie_target or user.protein_target) and not _watching_day_one(user):
        targets = f" vs targets {user.calorie_target or '?'} cal / {user.protein_target or '?'}g"
    n_w = (active(session, Workout, user_id=user.id)
           .filter(Workout.completed.is_(True), Workout.date >= d0, Workout.date < d1).count())
    mins = int((bed - local).total_seconds() // 60)
    food_today = f"{cal} cal / {pro}g protein logged across {len(meals)} meal(s){targets}; "
    if not _food_now(user):
        food_today = ""                        # they asked for food to be left out: the evening line is not about it
    return ("## EVENING CLOSE (standing condition — code-computed)\n"
            f"It's {_clock(local)}, ~{mins} min before their {_clock_hm(sleep)} bedtime, and you haven't "
            f"texted since 5pm. Today: {food_today}"
            f"{n_w} workout{'s' if n_w != 1 else ''} completed.\n"
            "One short line — a friend's evening check, not a briefing: no totals recap unless it's the "
            "one thing worth saying, no tomorrow's plan, no question stack. Once — if TICK HISTORY / "
            "RECENT PROACTIVE MESSAGES show an evening text already, this is not a reason to speak.")


def _checkin_level_block(user) -> str | None:
    if not config.SET_CHECKIN_LEVEL_TOOL_ENABLED and not getattr(user, "checkin_level", None):
        return None
    level = _checkin_level(user)
    return ("## CHECK-IN LEVEL (their choice — code enforces the cap)\n"
            f"{level} — daily proactive cap {_max_per_day(user)}/day. 'more' = they asked to hear from you "
            "more (the rhythm check-ins are on); 'less' = they asked you to chill (only training gaps, open "
            "threads and real wins — no meal-gap / morning / evening check-ins, and keep it short); "
            "'normal' = as designed.")


# ─── calendar assistant standing conditions (read-only on Events) ─────────────
# Each is flag-gated (master CALENDAR_ASSISTANT_ENABLED + its own feature flag),
# code-computed, and FAIL-OPEN (any error / no calendar data → None, the tick
# proceeds exactly as today). They are context ADDITIONS the same decide() weighs —
# never a new send path — so every one still routes through guardrail_reason (daily
# cap, quiet hours, anti-stack, in_class, calendar_block). Read-only on the Event
# store: nothing here writes an event or touches a sync / write-back path.

# Prompt guidance appended to HEARTBEAT_PROMPT in decide() only when the high-load
# tone feature is on — so the prompt is byte-for-byte unchanged with it off. Degrades
# to a no-op when no ACADEMIC LOAD block is present.
_HIGH_LOAD_GUIDANCE = """ACADEMIC LOAD — act on it, don't recite it (only when an ACADEMIC LOAD block is present below):
- An exam or a dense cluster of deadlines within ~48h is a demanding stretch. PRIORITISE sleep and recovery, SOFTEN accountability, and HOLD a demanding training nudge (a hard push, a "why'd you skip") — like the poor-recovery gate, ease up. This is a tone choice, not a license to invent a text out of nothing.
- If you do bring up training, bias toward a LIGHTER / SHORTER session (a quick lift, a walk, a mobility break to reset), never a hard "you're behind".
- Offer real stress/recovery support the night before — a check-in, a nudge to eat and sleep — not a lecture. Combine with the RECOVERY block when both are present.
- Never nag about fitness during their crunch; the deadline is the priority and a good friend knows it."""


def _cal_local_clock(dt_naive_utc, user) -> str:
    """Naive-UTC instant → a short local 'Tue 2:15pm' for calendar rendering."""
    from timefmt import to_local
    loc = to_local(dt_naive_utc, user)
    return loc.strftime("%a %-I:%M%p").replace("AM", "am").replace("PM", "pm")


def _cal_day_clock(dt_naive_utc, user, *, all_day=False) -> str:
    from timefmt import to_local
    loc = to_local(dt_naive_utc, user)
    if all_day:
        return loc.strftime("%a %b %-d")
    return loc.strftime("%a %b %-d, %-I:%M%p").replace("AM", "am").replace("PM", "pm")


def _deadline_radar_signal(user, session, *, now=None) -> str | None:
    """Feature 1 (+ 6). Surface upcoming deadlines + cluster density so the coach can
    PROACTIVELY raise them and offer to help plan — not just answer on demand. None
    when there are no deadlines on the calendar."""
    if not (config.CALENDAR_ASSISTANT_ENABLED and config.CALENDAR_DEADLINE_RADAR_ENABLED):
        return None
    from schedule import deadline_items, cluster_count, deadlines_within
    items = deadline_items(user.id, session, now=now)
    if not items:
        return None
    now_utc = _ref(now).astimezone(timezone.utc).replace(tzinfo=None)
    lines = []
    for d in items[:6]:
        hrs = d.hours_until(now_utc)
        when = (f"in {hrs:.0f}h" if hrs < 48 else f"in {d.days_until(now_utc):.0f}d")
        tag = " [EXAM]" if d.is_exam else ""
        lines.append(f"- {d.title}{tag} — due {_cal_day_clock(d.when, user, all_day=d.all_day)} ({when})")
    n_48 = len(deadlines_within(items, config.CALENDAR_HIGH_LOAD_HOURS, now=now))
    n_week = cluster_count(items, hours=7 * 24, now=now)
    density = f"{n_week} due in the next 7 days" + (f", {n_48} within 48h" if n_48 else "")
    offer = ""
    if config.CALENDAR_DEADLINE_REMINDERS_ENABLED:
        offer = (" You can OFFER to set a reminder to start one of these, or to block study time "
                 "(via the reminders you already set for them) — an offer, once, never an auto-spam.")
    return ("## DEADLINE RADAR (upcoming — code-computed from their calendar)\n"
            + "\n".join(lines) + f"\n{density}.\n"
            "A real upcoming deadline is proactive material NOW, not 'closer to the day': flag the "
            "nearest / a cluster and offer to help plan or break it down — one short line, grounded "
            "in the specific item, not a to-do dump." + offer)


def _recent_completed_workout(user, session, *, now=None):
    """(hours_ago, template_key) for the user's MOST RECENT completed workout, or None if
    they have none / it's stale beyond the caller's interest. Mirrors _training_gap_signal's
    lookup: the latest done WorkoutSession (by finished_at/date) and the latest completed
    legacy Workout, taking the max timestamp. Fail-open: any error → None (never crashes a
    tick — the free-window signal just behaves as before)."""
    try:
        now_utc = _ref(now).astimezone(timezone.utc).replace(tzinfo=None)
        last_w = (active(session, Workout, user_id=user.id)
                  .filter(Workout.completed.is_(True)).order_by(Workout.date.desc()).first())
        last_s = (session.query(WorkoutSession)
                  .filter(WorkoutSession.user_id == user.id, WorkoutSession.status == "done")
                  .order_by(WorkoutSession.finished_at.desc().nullslast(),
                            WorkoutSession.date.desc()).first())
        s_stamp = (last_s.finished_at or last_s.date) if last_s else None
        w_stamp = last_w.date if last_w else None
        stamps = [d for d in (s_stamp, w_stamp) if d]
        if not stamps:
            return None
        since = max(stamps)
        # Prefer the session's template_key when the session is the (or tied) most recent.
        key = None
        if last_s and s_stamp == since:
            key = last_s.template_key
        if not key and last_w:
            key = last_w.workout_type
        hours_ago = (now_utc - since).total_seconds() / 3600
        return hours_ago, (key or "a session").replace("_", " ")
    except Exception as e:  # noqa: BLE001
        logger.warning("RECENT_WORKOUT_LOOKUP_FAILED user=%s err=%s", user.id, e)
        return None


def _free_window_signal(user, session, *, now=None) -> str | None:
    """Feature 2 (gym windows) + Feature 5 (meal timing). Surfaces today's/tomorrow's
    open windows as candidate gym/study time, and flags a long back-to-back run of
    blocks that leaves no eating gap. Inert (None) when the user has no timed calendar
    events — an empty calendar is not a schedule to plan around.

    Recent-training guard (live 2026-09-30): if the user completed a workout within
    config.CALENDAR_RECENT_TRAIN_HOURS, the open windows are surfaced as study/rest/eating
    time only and the block carries an explicit do-NOT-suggest-training line — a friend
    doesn't push another same-day session the morning after they trained."""
    if not (config.CALENDAR_ASSISTANT_ENABLED and
            (config.CALENDAR_SCHEDULE_TRAINING_ENABLED or config.CALENDAR_MEAL_TIMING_ENABLED)):
        return None
    from schedule import timed_schedule, free_blocks, busy_runs
    if not timed_schedule(user.id, session, now=now):
        return None
    now_utc = _ref(now).astimezone(timezone.utc).replace(tzinfo=None)

    recent = _recent_completed_workout(user, session, now=now)
    trained_recently = bool(recent and 0 <= recent[0] <= config.CALENDAR_RECENT_TRAIN_HOURS)

    parts = []
    if config.CALENDAR_SCHEDULE_TRAINING_ENABLED:
        blocks = [b for b in free_blocks(user.id, session, now=now) if b.minutes >= 45][:3]
        if blocks:
            wins = "; ".join(f"{_cal_local_clock(b.start, user)}–{_cal_local_clock(b.end, user)} "
                             f"(~{b.minutes // 60}h{b.minutes % 60:02d}m)" for b in blocks)
            label = ("Open windows (candidate study/rest/eating time)"
                     if trained_recently else "Open windows (candidate gym/study time)")
            parts.append(f"{label}: {wins}.")
    if config.CALENDAR_MEAL_TIMING_ENABLED:
        thresh = timedelta(hours=config.CALENDAR_MEAL_TIMING_BLOCK_HOURS)
        long_runs = [(s, e) for (s, e) in busy_runs(user.id, session, now=now)
                     if e - s >= thresh and e > now_utc]
        if long_runs:
            s, e = long_runs[0]
            parts.append(f"Back-to-back blocks {_cal_local_clock(s, user)}–{_cal_local_clock(e, user)} "
                         "leave no real eating gap — worth a heads-up to eat before it.")
    if not parts:
        return None

    if trained_recently:
        guidance = (
            f"They already trained ({recent[1]}) {recent[0]:.0f}h ago — do NOT suggest training "
            "again today; frame any gap as study/rest/eating time (e.g. 'open stretch 2–4, good "
            "block to knock out that pset' or a heads-up to eat before a long run). Use these to "
            "make studying/eating fit their real day. One short line, only if genuinely useful; "
            "never a schedule readout.")
    else:
        guidance = (
            "Use these to make training/eating fit their real day — suggest a specific window a "
            "friend would ('good gap 2–4, wanna train then?'), or a heads-up to eat before a long "
            "stretch. One short line, only if it's genuinely useful; never a schedule readout.")
    try:
        # Never-mentioned entries are what the calendar shows (calendar_not_theirs.ASK_FIRST). Live 2026-12-15 (user
        # 128): "You've got a gap until English at 3:30", from 19 entries she has never talked about, a day after
        # the 18 "Calculus" ones turned out not to be hers.
        import calendar_not_theirs as _cnt
        if _cnt.enabled():
            guidance += " " + _cnt.ASK_FIRST
    except Exception:  # noqa: BLE001
        pass
    return ("## SCHEDULE (today/tomorrow — code-computed, read-only)\n"
            + " ".join(parts) + "\n" + guidance)


def _high_load_signal(user, session, *, now=None) -> str | None:
    """Feature 2 (training soften) + Feature 3 (tone + recovery). On high_load_soon (an
    exam or a dense deadline cluster within ~48h) render a SOFT tone gate — ease training
    intensity, prioritise sleep, soften accountability, offer stress support. Never a hard
    suppress; a real open thread / win still speaks. None when load is not high."""
    if not (config.CALENDAR_ASSISTANT_ENABLED and
            (config.CALENDAR_SCHEDULE_TRAINING_ENABLED or config.CALENDAR_HIGH_LOAD_TONE_ENABLED)):
        return None
    from schedule import deadline_items, high_load_soon, deadlines_within
    items = deadline_items(user.id, session, now=now)
    if not items or not high_load_soon(user.id, session, now=now, items=items):
        return None
    now_utc = _ref(now).astimezone(timezone.utc).replace(tzinfo=None)
    soon = deadlines_within(items, config.CALENDAR_HIGH_LOAD_HOURS, now=now)
    exams = [d for d in soon if d.is_exam]
    if exams:
        d = exams[0]
        basis = f"{d.title} in {d.hours_until(now_utc):.0f}h"
    else:
        basis = f"{len(soon)} deadlines within {config.CALENDAR_HIGH_LOAD_HOURS}h"
    return ("## ACADEMIC LOAD (standing condition — code-computed from their calendar)\n"
            f"High load soon: {basis}. SOFT tone gate: prioritise sleep + recovery, SOFTEN "
            "accountability, and HOLD a demanding training nudge (downgrade a hard push to a light "
            "session or a gentle check-in) — a friend eases up during a crunch. NOT a hard block: a "
            "genuine open thread, a real win, or warm stress/recovery support (eat, sleep, you've got "
            "this) still speaks. Combine with the RECOVERY block if present.")


def _proactive_context(user, session, *, state: dict | None = None) -> str:
    """The proactive-context string decide() hands the model. `state` (optional dict) is
    filled with side-channel material the SEND path verifies against — today only
    state["briefing"] (set by _morning_open_signal on a daily-briefing tick)."""
    parts = [build_loop_context(user, session)]

    win = _recent_win_signal(user, session)
    if win:
        parts.append(win)

    gap = _training_gap_signal(user, session)
    if gap:
        parts.append(gap)

    # How long they have been up and quiet (asleep_fact.py): a fact for the decision, never a block. Production
    # 2026-12-08 (user 42): "Have you eaten anything today?" at 2:13 am, eighteen hours after his only text that day.
    try:
        import asleep_fact
        asleep = asleep_fact.block(session, user)
        if asleep:
            parts.append(asleep)
    except Exception as e:  # noqa: BLE001
        logger.warning("ASLEEP_FACT_CONTEXT_FAILED user=%s err=%s", user.id, e)

    # They said "later" to the goal conversation and that time has come (goal_invite.py).
    try:
        import goal_invite as _goal_invite
        _gis = _goal_invite.heartbeat_signal(user)
    except Exception:  # noqa: BLE001
        _gis = None
    if _gis:
        parts.append(_gis)
    try:
        import sunday_review as _sunday_review
        _srs = _sunday_review.heartbeat_signal(user)
    except Exception:  # noqa: BLE001
        _srs = None
    if _srs:
        parts.append(_srs)

    # A parked card (workouts/park.py): the proactive coach doesn't nudge 'ur card's ready'
    # or push the session early — it goes out on the coach's next start call, when they go.
    try:
        from workouts.park import context_line as _parked_line
        parked = _parked_line(user)
    except Exception:  # noqa: BLE001
        parked = None
    if parked:
        parts.append(parked)

    # Wearable recovery (flag-gated + fail-open inside; inert without fresh wearable data).
    try:
        rec = _recovery_signal(user, session)
    except Exception as e:  # noqa: BLE001
        logger.warning("RECOVERY_SIGNAL_FAILED user=%s err=%s", user.id, e)
        rec = None
    if rec:
        parts.append(rec)

    # Daily rhythm standing conditions (each flag-gated inside; a failure never kills the tick).
    for fn in (_meal_gap_signal, _morning_open_signal, _evening_close_signal):
        try:
            blk = (fn(user, session, state=state) if fn is _morning_open_signal
                   else fn(user, session))
        except Exception as e:  # noqa: BLE001
            logger.warning("RHYTHM_SIGNAL_FAILED fn=%s user=%s err=%s", fn.__name__, user.id, e)
            blk = None
        if blk:
            parts.append(blk)

    # Calendar assistant standing conditions (each flag-gated + fail-open inside; inert
    # without calendar data). Read-only on Events, weighed by the same decide().
    for fn in (_calendar_now_signal, _setup_offer_signal, _deadline_radar_signal, _free_window_signal, _high_load_signal):
        try:
            blk = fn(user, session)
        except Exception as e:  # noqa: BLE001
            logger.warning("CALENDAR_SIGNAL_FAILED fn=%s user=%s err=%s", fn.__name__, user.id, e)
            blk = None
        if blk:
            parts.append(blk)

    lvl = _checkin_level_block(user)
    if lvl:
        parts.append(lvl)

    # Adaptive targets: a due weigh-in is a standing condition (once a week, mornings).
    if config.ADAPTIVE_TARGETS_ENABLED:
        try:
            from adaptive_targets import weigh_in_condition
            wc = weigh_in_condition(user, session)
            if wc:
                parts.append(wc)
        except Exception as e:  # noqa: BLE001
            logger.warning("WEIGH_IN_CONDITION_FAILED user=%s err=%s", user.id, e)

    from engagement_tracker import _not_reaction
    last_out = (session.query(Message)
                .filter(Message.user_id == user.id, Message.direction == "out", _not_reaction())
                .order_by(Message.created_at.desc()).first())
    if last_out and last_out.created_at:
        hrs = (datetime.now(timezone.utc) - last_out.created_at.replace(tzinfo=timezone.utc)).total_seconds() / 3600
        parts.append(f"## TIME SINCE YOUR LAST MESSAGE\n~{hrs:.1f} hours")

    # The inbound age, code-computed — the model can't date the transcript's last
    # user message, so without this it reads a history that ends on the coach's own
    # question as a live exchange and re-cites "waiting on reply" from tick history
    # for hours (the unanswered-gap deadlock, reappeared at the model layer; the
    # HEARTBEAT_ACTIVE_CONVO_MINUTES code gate only blocks the genuinely-fresh case).
    last_in = (session.query(Message)
               .filter(Message.user_id == user.id, Message.direction == "in")
               .order_by(Message.created_at.desc()).first())
    if last_in and last_in.created_at:
        hrs_in = (datetime.now(timezone.utc) - last_in.created_at.replace(tzinfo=timezone.utc)).total_seconds() / 3600
        parts.append(f"## TIME SINCE THEIR LAST MESSAGE\n~{hrs_in:.1f} hours — judge "
                     "'mid-conversation' by THIS number, not by where the transcript ends.")

    # They just came back after a long silence (stale_skip.last_return — the same fact the
    # reply turn reads). Live 2026-11-04 (u33): 44 min after her first text in 26 days this
    # tick sent "u eat yet today" — a weak second text. If the coach has texted since her
    # return, that text is the open thread: don't stack. If only a tapback went back, THIS
    # tick is the backstop for the one bubble of offers (founder: "offer instead").
    try:
        from stale_skip import last_return, return_offers
        _ret = last_return(user, session)
        if _ret and _ret["hours_ago"] <= float(getattr(config, "REENGAGE_HEARTBEAT_HOLD_HOURS", 18)):
            if _ret["coach_text_after"]:
                _body = ("You have already texted them since. That text is the open thread and the only thing "
                         "on the table: do NOT stack another on it today — no meal check ('u eat yet'), no "
                         "training nudge, no second ask. stay_silent (recheck tomorrow morning). Tomorrow's "
                         "briefing is fair game and opens warm, never with the gap.")
            else:
                _body = ("Nothing but a tapback has gone back to them. THIS is the moment for the one "
                         "re-engagement bubble: say what their text did in a few words, ask how they've been, "
                         "and OFFER two or three concrete things you can do for them right now — exactly "
                         "these, in this order, nothing else off your capability list: "
                         + "; ".join(return_offers(user, session=session)) + ". Close with that you're around ('lmk if u need "
                         "anything, i got you'). Not the training gap, not their numbers, nothing to fix.")
            parts.append(f"## THEY JUST CAME BACK — first text in {round(_ret['gap_days'])} days, "
                         f"~{_ret['hours_ago']:.1f}h ago\n{_body}")
    except Exception as e:  # noqa: BLE001
        logger.warning("REENGAGE_HEARTBEAT_CUE_FAILED user=%s err=%s", user.id, e)

    thread = _open_thread_signal(user, session)
    if thread:
        parts.append(thread)

    try:
        from reminders import context_block
        rb = context_block(user, session)
        if rb:
            parts.append(rb)
    except Exception as e:  # noqa: BLE001
        logger.warning("REMINDER_CONTEXT_FAILED user=%s err=%s", user.id, e)
    try:
        import what_they_train
        tb = what_they_train.context_block(user)
        if tb:
            parts.append(tb)
    except Exception as e:  # noqa: BLE001
        logger.warning("WHAT_THEY_TRAIN_CONTEXT_FAILED user=%s err=%s", user.id, e)
    try:
        from workouts.program import program_context
        pb = program_context(user)
        if pb:
            parts.append(pb)
    except Exception as e:  # noqa: BLE001
        logger.warning("PROGRAM_CONTEXT_FAILED user=%s err=%s", user.id, e)
    # The RSF's hours (today + tomorrow) for people who train there — a proposed or confirmed
    # session time is never one the doors are shut for (live Sat 2026-10-31, user 51).
    try:
        from gym_beats import rsf_hours_line
        hl = rsf_hours_line(user, _now_aware().astimezone(_user_tz(user)))
        if hl:
            parts.append(hl)
    except Exception as e:  # noqa: BLE001
        logger.warning("RSF_HOURS_CONTEXT_FAILED user=%s err=%s", user.id, e)

    day_start = _local_day_start_utc(user)
    todays_out = (session.query(Message)
                  .filter(Message.user_id == user.id, Message.direction == "out",
                          Message.created_at >= day_start, _not_reaction())
                  .order_by(Message.created_at.desc()).limit(6).all())

    ticks = (session.query(HeartbeatTick)
             .filter(HeartbeatTick.user_id == user.id,
                     ~HeartbeatTick.reason.like(f"{SKIP_PREFIX}%"))
             .order_by(HeartbeatTick.decided_at.desc())
             .limit(config.HEARTBEAT_RECENT_TICKS).all())

    # Invert the empty-history signal (bias #1): a quiet slate used to render as
    # NOTHING, and the model read that void as "no proof this isn't a duplicate →
    # stay cautious" — it wouldn't speak because it hadn't spoken. Empty history is
    # PERMISSION, not caution. Render it explicitly rather than omitting the blocks.
    if not todays_out and not ticks:
        parts.append("## PROACTIVE STATUS\n"
                     "You have sent NO proactive messages today and have no recent tick "
                     "decisions on file — you have NOT nudged about anything yet. The "
                     "absence of history is PERMISSION to speak if there's a real reason, "
                     "never a reason for caution: there is nothing here you could be "
                     "repeating.")
    else:
        if todays_out:
            parts.append("## RECENT PROACTIVE MESSAGES (today — do NOT repeat these)\n"
                         + "\n".join(f"- {m.body}" for m in reversed(todays_out)))
        if ticks:
            if getattr(config, "HEARTBEAT_TICK_HISTORY_DATED_ENABLED", True):
                # Each decision carries its LOCAL day. Live 2026-10-24 (Sat) 16:37–19:07 PT: the
                # history listed Friday's "how'd the quiz go" and Friday's silent reasons undated;
                # the model read them as today ("already asked about today's quiz … nothing new
                # to add") and stayed silent through a second zero-food day — and its own stale
                # reason then re-entered the history as fact for the next tick.
                tl = "\n".join(
                    f"- [{_tick_day_label(t.decided_at, user)}] {'SPOKE' if t.spoke else 'silent'}: "
                    f"{t.message if t.spoke else t.reason}"
                    for t in reversed(ticks))
                parts.append("## TICK HISTORY (your recent proactive decisions — don't re-send a thought)\n"
                             "Only entries marked [today] count toward today's budget. Earlier days are context "
                             "for tone and variety, never a reason to stay silent today — yesterday's nudges don't "
                             "'already' cover today. An earlier day's question they never answered is CLOSED: it "
                             "doesn't block you, and you don't re-ask it either (live: 'how'd the quiz go' asked "
                             "Friday, re-asked Sunday as 'how'd the quiz go sat' — wrong day, same question). "
                             "Move on to what's real today.\n" + tl)
            else:
                tl = "\n".join(
                    f"- {'SPOKE' if t.spoke else 'silent'}: {t.message if t.spoke else t.reason}"
                    for t in reversed(ticks))
                parts.append("## TICK HISTORY (your recent proactive decisions — don't re-send a thought)\n" + tl)

    return "\n\n".join(parts)


def standing_prompt(person_first: bool) -> str:
    """The check-in's fixed instructions, the same for everyone they apply to. One function, so a replay of a saved
    decision (scripts/checkin_replay.py) is asked the way the live one was."""
    prompt = HEARTBEAT_PROMPT
    if person_first:
        import checkin_person
        prompt = checkin_person.prompt(prompt)
    if config.HEARTBEAT_WEARABLE_AWARE_ENABLED:
        prompt = prompt + "\n\n" + _WEARABLE_GUIDANCE
    # High-load academic tone guidance — appended only when the feature is on, so the
    # prompt is byte-for-byte unchanged with it off; a no-op with no ACADEMIC LOAD block.
    if config.CALENDAR_ASSISTANT_ENABLED and config.CALENDAR_HIGH_LOAD_TONE_ENABLED:
        prompt = prompt + "\n\n" + _HIGH_LOAD_GUIDANCE
    return prompt


TICK_LINE = "[heartbeat tick — decide: speak or stay silent]"


def _save_seen(user_id: int, system, tools, *, polls_on: bool, search_available: bool, person_first: bool,
               briefing: bool) -> dict | None:
    """What this decision is about to be shown, saved the way a reply turn's is (turn_context.py, kind "checkin",
    kept TURN_CONTEXT_KEEP_DAYS): the per-person block exactly as sent, and what is needed to ask the same question
    again. A reply turn has been saved since 2026-12-16; a check-in was not, so a cheaper way to decide could
    only be judged in shadow, live, one week at a time (the first-pass model: 2026-12-17 to 12-24, failed). With
    this a week of real decisions can be put to another model in an afternoon (scripts/checkin_replay.py).
    Never raises; None when saving is off."""
    if not getattr(config, "CHECKIN_CONTEXT_SAVE_ENABLED", False):
        return None
    try:
        import hashlib
        import turn_context
        last = system[-1] if isinstance(system, list) and system else None
        text = last.get("text") if isinstance(last, dict) else None
        if not text:
            return None
        rid = turn_context.save(user_id, text, TICK_LINE, kind="checkin")
        if not rid:
            return None
        standing = "\n".join(b.get("text", "") for b in system[:-1] if isinstance(b, dict))
        search_tool = next((t for t in tools if t.get("name") == "web_search"), None)
        return {"id": rid, "calls": [], "extra": {
            "tools": [t.get("name") for t in tools], "polls_on": bool(polls_on),
            "search_available": bool(search_available), "search_localized": bool(search_tool and "user_location" in search_tool),
            "person_first": bool(person_first), "briefing": bool(briefing), "cached_blocks": len(system) - 1,
            "standing_sha": hashlib.sha1(standing.encode("utf-8")).hexdigest()[:12]}}
    except Exception as e:  # noqa: BLE001 — a record of the decision must never cost the decision
        logger.warning("CHECKIN_CONTEXT_SAVE_FAILED user=%s err=%s", user_id, e)
        return None


def _finish_seen(seen: dict | None, spoke: bool, payload: str) -> None:
    """What the coach decided, beside what it saw: each model call's tool calls with their inputs, whether it
    spoke, and the text sent or the reason for silence. Never raises."""
    if not seen:
        return
    try:
        import turn_context
        turn_context.finish(seen["id"], seen["calls"], payload if spoke else "",
                            model=seen.get("model") or config.AGENT_LOOP_MODEL, effort="low", extra={**seen["extra"], "spoke": bool(spoke),
                                                 "reason": None if spoke else (payload or "")[:500]})
    except Exception as e:  # noqa: BLE001
        logger.warning("CHECKIN_CONTEXT_FINISH_FAILED err=%s", e)


def checkin_tools(user_id, *, polls_on: bool = False, search: bool = False) -> list:
    """The tools one check-in decision is offered: speak, stay silent, a poll where one can land as a poll right
    now (`polls_on`), a search while today's budget has room (`search`).

    `user_id=None` gives the list EVERY check-in is sent (shared_tools.py): a poll and a search wherever
    either is possible at all, and the search as Berkeley has it. It reads no row."""
    everyone = user_id is None
    tools = [SEND_TEXT_TOOL, STAY_SILENT_TOOL]
    if (bool(config.SEND_POLL_TOOL_ENABLED and not config.SEND_POLL_USER_IDS and config.IMESSAGE_CHANNEL_ENABLED
             and config.SIDECAR_URL) if everyone else polls_on):
        from agent_tools import SEND_POLL_TOOL
        tools.append(SEND_POLL_TOOL)
    if (config.HEARTBEAT_WEB_SEARCH if everyone else search):
        from agent_tools import WEB_SEARCH_TOOL
        from place_profiles import web_search_tool_for_id
        tools.append(WEB_SEARCH_TOOL if everyone else web_search_tool_for_id(user_id))
    return tools


def decide(user_id: int, *, allow_skip: bool = True) -> tuple[bool, str, dict]:
    """One decision (see _decide), with what it saw and what it chose kept for replays (_save_seen)."""
    spoke, payload, search = _decide(user_id, allow_skip=allow_skip)
    _finish_seen(search.pop("_seen", None) if isinstance(search, dict) else None, spoke, payload)
    return spoke, payload, search


def _decide(user_id: int, *, allow_skip: bool = True) -> tuple[bool, str, dict]:
    """One decision call. Returns (spoke, payload, search): payload is the message if
    spoke, else the silence reason; search is the tick-record side-channel — the search
    DECISION ({"available": offered-under-budget, "used": model-invoked-it, "query":
    first query or None}) plus the stale-skip fields ("fingerprint", "stale_would_skip",
    "stale_detail", "recheck_at"). The model calls send_text to speak or stay_silent to
    stay quiet (both outcomes are explicit tools — see SEND_TEXT_TOOL). Loads the user
    in its own session so callers can pass just an id (no detached instance).

    Stale skip (stale_skip.py): with HEARTBEAT_STALE_SKIP_ENABLED and a would-skip
    verdict, returns a labelled silent tick WITHOUT calling the model. allow_skip=False
    (the admin dry-run) always runs the model. In shadow mode the verdict is recorded
    on the tick and the model runs regardless."""
    session = get_session()
    try:
        user = session.get(User, user_id)
        phone = user.phone          # for a text sent inside decide (text + poll in one tick)
        state: dict = {}
        context = _proactive_context(user, session, state=state)
        search = {"available": _search_available(user, session), "used": False, "query": None}
        if (config.HEARTBEAT_STALE_SKIP_SHADOW or config.HEARTBEAT_STALE_SKIP_ENABLED
                or config.HEARTBEAT_BACKOFF_SHADOW or config.HEARTBEAT_BACKOFF_ENABLED):
            try:
                from stale_skip import evaluate
                v = evaluate(user, session, context)
                search["fingerprint"] = v.fingerprint
                search["stale_would_skip"] = v.would_skip and v.kind == "stale"
                search["backoff_would_skip"] = v.would_skip and v.kind == "backoff"
                search["stale_detail"] = v.detail
            except Exception as e:  # noqa: BLE001 — fail open: an eval error means "run the model"
                logger.warning("HEARTBEAT_STALE_EVAL_FAILED user=%s err=%s", user_id, e)
        # Who it is texting (checkin_person.py): the page on them, their silence counted, which kinds of our texts
        # they answer. Added after the stale check so that check keeps comparing what it always compared.
        person_first = False
        try:
            import checkin_person
            if checkin_person.enabled(user):
                person_first = True
                _who = checkin_person.context(user, session)
                if _who:
                    context = context + "\n\n" + _who
        except Exception as e:  # noqa: BLE001 — the decision still runs on what it had
            logger.warning("CHECKIN_PERSON_CONTEXT_FAILED user=%s err=%s", user_id, e)
    finally:
        session.close()

    if allow_skip and config.HEARTBEAT_STALE_SKIP_ENABLED and search.get("stale_would_skip"):
        logger.info("HEARTBEAT_STALE_SKIPPED user=%s detail=%s", user_id, search.get("stale_detail"))
        return (False, f"{SKIP_REASON_PREFIX} ({search.get('stale_detail')})", search)
    if allow_skip and config.HEARTBEAT_BACKOFF_ENABLED and search.get("backoff_would_skip"):
        logger.info("HEARTBEAT_BACKOFF_SKIPPED user=%s detail=%s", user_id, search.get("stale_detail"))
        return (False, f"{BACKOFF_REASON_PREFIX} ({search.get('stale_detail')})", search)
    # Set only on the morning-open daily-briefing tick: the material the sent text is
    # verified against (weather guarantee + BRIEFING_DROPPED_ITEM). None on every other tick.
    briefing = state.get("briefing")
    # A briefing that carries the water line is the day's first water ping: heartbeat_tick
    # folds the pending first GIF slot once the text is sent (reminders.fold_first_water_slot).
    if briefing and briefing.get("water"):
        search["briefing_water"] = True
    elif briefing and briefing.get("water_state") == "on":
        search["briefing_water_if_said"] = True        # the coach's choice: the fold follows what it actually wrote
    # A morning-open briefing tick, whatever it carries: a sent one folds the program's "gym"
    # ping that was held for it (reminders.fold_held_program_ping).
    if briefing is not None:
        search["morning_open"] = True

    prompt = standing_prompt(person_first)
    # Offered only where a poll can land AS a poll right now (polls.proactive_ok: the flag, setup
    # done, iMessage, no run of untapped polls, room under the open cap) — otherwise the tick
    # would spend a round on a refusal, or an SMS user would get an unprompted numbered list.
    from polls import proactive_ok as _poll_ok
    polls_on = _poll_ok(user_id)
    poll_nudged = False
    poll_answer_shown = False
    poll_guidance = (_POLL_GUIDANCE + ("\n" + _POLL_GUIDANCE_FIT if _polls_fit() else "")) if polls_on else ""
    if config.PROMPT_CACHING_ENABLED and getattr(config, "HEARTBEAT_STATIC_CACHE_ENABLED", False):
        # The fixed instructions are their own 1-hour block, the same for everyone (2026-12-17: ~3k tokens
        # were re-billed at full price on each of 916 decisions a week). What varies per person — the poll
        # guidance, then their context — follows it, in the order it always had.
        system = [
            {"type": "text", "text": _voice_prompt(user_id), "cache_control": stable_cache_control()},
            {"type": "text", "text": prompt, "cache_control": stable_cache_control()},
            {"type": "text", "text": (poll_guidance + "\n\n" if poll_guidance else "") + context},
        ]
    else:
        if poll_guidance:
            prompt = prompt + "\n\n" + poll_guidance
        system = [
            {"type": "text", "text": _voice_prompt(user_id), "cache_control": stable_cache_control()},
            {"type": "text", "text": prompt + "\n\n" + context},
        ]
    tools = checkin_tools(user_id, polls_on=polls_on, search=search["available"])     # this decision's own

    messages = [{"role": "user", "content": TICK_LINE}]
    search["_seen"] = _save_seen(user_id, system, tools, polls_on=polls_on, search_available=search["available"],
                                 person_first=person_first, briefing=briefing is not None)
    if getattr(config, "HEARTBEAT_SCREEN_SHADOW", False):
        # The cheaper first pass, in shadow: asked first, recorded on the tick, never acted on.
        search["screen_verdict"] = _screen_verdict(client, user_id, system, tools, messages)
    # One tool list for every check-in (shared_tools.py): the request carries the shared list, and where this
    # decision's differs (no poll right now, the search budget spent, someone not at Berkeley) one message after
    # the tick line says how. `tools` stays this decision's own list.
    import shared_tools
    # The people listed in OPENAI_USER_IDS get this decision from an OpenAI model (openai_bridge.py), with this
    # decision's own tools; if OpenAI cannot answer, Claude decides, sent what everyone is sent.
    import openai_bridge
    _on_openai = openai_bridge.on_for(user_id)
    _wire = shared_tools.Wire(None if _on_openai else (lambda: checkin_tools(None)), tools,
                              site="heartbeat.decide", user_id=user_id)
    messages.extend(_wire.after_their_text())
    for _ in range(config.AGENT_LOOP_MAX_TOOL_ITERS):
        # Dedicated ceiling, NOT MAX_RESPONSE_TOKENS: thinking + tool JSON + the
        # composed message all bill against this one budget (Aug 6 truncation).
        _kw = _wire.put(dict(
            model=config.AGENT_LOOP_MODEL, max_tokens=config.HEARTBEAT_DECIDE_MAX_TOKENS,
            thinking={"type": "adaptive"}, output_config={"effort": "low"},
            system=system, messages=messages,
        ))
        resp = None
        if _on_openai:
            try:
                resp = openai_bridge.create(**_kw)
            except Exception as e:  # noqa: BLE001 — a refused key, spent credits, an outage: Claude decides
                openai_bridge.fallback(user_id, "heartbeat.decide", e)
                _on_openai = False
                _wire = shared_tools.Wire(lambda: checkin_tools(None), tools, site="heartbeat.decide", user_id=user_id)
                messages[:] = openai_bridge.as_claude(messages)
                messages[1:1] = _wire.after_their_text()
                _wire.put(_kw)
        if resp is None:
            keepalive_note("heartbeat.decide", model=config.AGENT_LOOP_MODEL, system=system,
                           tools=_kw.get("tools"), thinking={"type": "adaptive"}, output_config={"effort": "low"})
            resp = _wire.create(client, _kw)     # a refusal of the message is sent once more as it was before
        _model = openai_bridge.model_of(resp, config.AGENT_LOOP_MODEL)
        try:
            track(user_id, "heartbeat.decide", _model, resp)
        except Exception as e:
            logger.warning("HEARTBEAT_COST_TRACK_FAILED user=%s err=%s", user_id, e)

        stop = getattr(resp, "stop_reason", None)
        search["stop"] = stop  # surfaces in the HEARTBEAT_TICK log line
        if search.get("_seen"):
            search["_seen"]["model"] = _model    # who decided, kept with the saved decision
            search["_seen"]["calls"].append(
                [{"name": getattr(b, "name", None), "input": getattr(b, "input", None)} for b in resp.content
                 if getattr(b, "type", None) in ("tool_use", "server_tool_use")])

        # Search invocations arrive as inline server_tool_use blocks (executed
        # server-side), on any stop_reason — scan every response before branching.
        for b in resp.content:
            if (getattr(b, "type", None) in ("server_tool_use", "tool_use")
                    and getattr(b, "name", None) == "web_search"):
                search["used"] = True
                if search["query"] is None:
                    search["query"] = (getattr(b, "input", None) or {}).get("query")
        from agent_tools import log_web_search_results
        log_web_search_results(user_id, resp.content, "heartbeat.decide")

        if stop == "pause_turn":
            messages.append({"role": "assistant", "content": resp.content})
            continue
        if stop == "tool_use":
            # The two decision tools terminate the loop. send_text = speak (payload is
            # the message); stay_silent = quiet (payload is the reason).
            spoke_tool = next((b for b in resp.content
                               if getattr(b, "type", None) == "tool_use" and b.name == "send_text"), None)
            poll_tool = next((b for b in resp.content
                              if getattr(b, "type", None) == "tool_use" and b.name == "send_poll"), None)
            if poll_tool is not None and polls_on and not poll_answer_shown:
                # About to ask something they answered in the last few days: show it the answer, once, before
                # anything goes out. Its next decision is final (polls.already_answered).
                from polls import already_answered, record_note
                poll_answer_shown = True
                _pi = poll_tool.input or {}
                try:
                    answered = already_answered(user_id, _pi.get("title"), _pi.get("topic"))
                except Exception as e:  # noqa: BLE001 — a look back never costs the tick
                    logger.warning("POLL_ANSWERED_CHECK_FAILED user=%s err=%s", user_id, e)
                    answered = None
                if answered:
                    logger.info("HEARTBEAT_POLL_ALREADY_ANSWERED user=%s title=%r", user_id, str(_pi.get("title") or "")[:60])
                    record_note(user_id, "heartbeat", _pi.get("title"), answered)
                    messages.append({"role": "assistant", "content": resp.content})
                    messages.append({"role": "user", "content": [
                        {"type": "tool_result", "tool_use_id": b.id,
                         "content": answered if b.id == poll_tool.id else "not sent yet: decide again with the poll's answer"}
                        for b in resp.content if getattr(b, "type", None) == "tool_use"
                    ]})
                    continue
            if spoke_tool is not None and poll_tool is not None and polls_on:
                # Briefing + the day's poll in ONE tick (2026-11-18 watch: the morning text was
                # where "legs after c104?" belonged and the tick had to choose). The text goes
                # out HERE so it lands before the question bubble and the poll; the caller sends
                # nothing more. One tick row: text --- poll body. A refused poll leaves the
                # text standing as a normal spoke.
                from polls import send_poll_to_user, poll_row_body
                msg = (spoke_tool.input or {}).get("message", "").strip()
                if msg:
                    msg = _guard_schedule_claims(_enforce_briefing(msg, briefing, user_id), user_id)
                    msg = _second_look(user_id, msg)
                    if msg:                                   # "" = the look left nothing to say; the poll still asks
                        send_sms(phone, msg, user_id=user_id, message_type="heartbeat", as_written=True)
                inp = poll_tool.input or {}
                out = send_poll_to_user(user_id, inp.get("title"), inp.get("options"),
                                        topic=inp.get("topic"), source="heartbeat")
                logger.info("HEARTBEAT_POLL user=%s ok=%s with_text=%s title=%r", user_id, out.startswith("ok:"),
                            bool(msg), str(inp.get("title") or "")[:60])
                search["sent_inline"] = True
                if out.startswith("ok:"):
                    opts = [" ".join(str(o or "").split()) for o in (inp.get("options") or []) if str(o or "").strip()]
                    body = poll_row_body(" ".join(str(inp.get("title") or "").split()), opts, inp.get("topic"))
                    return (True, f"{msg} --- {body}" if msg else body, search)
                if msg:
                    return (True, msg, search)
                return (False, f"send_poll refused: {out[:120]}", search)
            if (spoke_tool is not None and polls_on and not poll_nudged
                    and config.HEARTBEAT_POLL_NUDGE_ENABLED):
                # One lone short question in words, with send_poll in hand: hand it back ONCE
                # (live 2026-11-25 00:19 PT, user 51: "lab get in?" as a sentence, after did-you
                # checks became polls in the prompt). The model re-decides — send_poll, or the
                # same send_text again when it isn't a pick; the second answer is final.
                from polls import lone_short_question, record_note
                _q = (spoke_tool.input or {}).get("message", "").strip()
                if lone_short_question(_q):
                    poll_nudged = True
                    search["poll_nudged"] = True
                    logger.info("HEARTBEAT_POLL_NUDGE user=%s text=%r", user_id, _q[:80])
                    record_note(user_id, "heartbeat", _q, "nudge: lone question in words sent back once")
                    messages.append({"role": "assistant", "content": resp.content})
                    messages.append({"role": "user", "content": [
                        {"type": "tool_result", "tool_use_id": b.id,
                         "content": (_POLL_NUDGE_FIT if _polls_fit() else _POLL_NUDGE) if b.id == spoke_tool.id else "n/a"}
                        for b in resp.content if getattr(b, "type", None) == "tool_use"
                    ]})
                    continue
            if spoke_tool is not None:
                msg = (spoke_tool.input or {}).get("message", "").strip()
                # send_text is terminal either way — an empty message can't be sent, so
                # log it as silence rather than continuing (which would leave this
                # tool_use unanswered and malform the next request).
                if msg:
                    return (True, _guard_schedule_claims(_enforce_briefing(msg, briefing, user_id), user_id), search)
                return (False, "send_text empty message", search)
            silent = next((b for b in resp.content
                           if getattr(b, "type", None) == "tool_use" and b.name == "stay_silent"), None)
            if silent is not None:
                inp = silent.input or {}
                try:
                    mins = inp.get("recheck_in_minutes")
                    if mins is not None:
                        mins = max(RECHECK_MIN_MINUTES, min(RECHECK_MAX_MINUTES, int(mins)))
                        search["recheck_at"] = _naive_utcnow() + timedelta(minutes=mins)
                except (TypeError, ValueError):
                    pass
                return (False, inp.get("reason", "chose silence"), search)
            if poll_tool is not None and polls_on:
                # The third decision: the poll goes out HERE (question bubble, then the poll).
                # ok → this tick spoke, the poll's row body is its message (anti-repetition
                # reads it; the caller sends nothing more). error → hand the reason back and
                # let the model fall through to send_text / stay_silent.
                from polls import send_poll_to_user, poll_row_body
                inp = poll_tool.input or {}
                out = send_poll_to_user(user_id, inp.get("title"), inp.get("options"),
                                        topic=inp.get("topic"), source="heartbeat")
                logger.info("HEARTBEAT_POLL user=%s ok=%s title=%r", user_id, out.startswith("ok:"),
                            str(inp.get("title") or "")[:60])
                if out.startswith("ok:"):
                    search["sent_inline"] = True
                    opts = [" ".join(str(o or "").split()) for o in (inp.get("options") or []) if str(o or "").strip()]
                    return (True, poll_row_body(" ".join(str(inp.get("title") or "").split()), opts, inp.get("topic")), search)
                poll_nudged = True      # a poll was just refused: the words that follow are final
                messages.append({"role": "assistant", "content": resp.content})
                messages.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": b.id,
                     "content": out if b.id == poll_tool.id else "n/a"}
                    for b in resp.content if getattr(b, "type", None) == "tool_use"
                ]})
                continue
            # a server tool (web_search) — feed nothing back for client tools; continue
            _decision_names = ("send_text", "stay_silent", "send_poll")
            messages.append({"role": "assistant", "content": resp.content})
            # A decision tool that was withdrawn for this decision (send_poll with no poll possible right now) is
            # answered too: an unanswered call would make the next request invalid.
            messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": b.id,
                 "content": shared_tools.NOT_OFFERED if b.name in _wire.withdrawn else "n/a"}
                for b in resp.content
                if getattr(b, "type", None) == "tool_use" and (b.name not in _decision_names or b.name in _wire.withdrawn)
            ] or "continue"})
            continue

        # Truncation is its OWN outcome, checked BEFORE the bare-text fallback: a
        # max_tokens stop means the decision was cut off mid-generation — usually
        # zero text (thinking ate the budget), sometimes a partial compose. Neither
        # is chosen silence, and a partial must never reach the phone (a mid-sentence
        # SMS is the "glitchy connection" class). Log it by name so it can't hide as
        # a silent tick again; degrade to a labeled silent tick, don't raise.
        if stop == "max_tokens":
            block_types = [getattr(b, "type", None) for b in resp.content]
            logger.warning(
                "HEARTBEAT_TRUNCATED user=%s stop=max_tokens blocks=%s max_tokens=%d "
                "— decide cut off mid-generation; NOT chosen silence, nothing sent",
                user_id, block_types, config.HEARTBEAT_DECIDE_MAX_TOKENS)
            return (False, "truncated:max_tokens (decide hit the output cap "
                           "mid-generation — not chosen silence)", search)

        # Safety-classifier refusal (HTTP 200, stop_reason=refusal; broader set on Opus
        # 5.5): nothing composed, nothing to send. Name it so it never reads as "no
        # message composed" or as chosen silence in the tick ledger.
        if stop == "refusal":
            cat = getattr(getattr(resp, "stop_details", None), "category", None)
            logger.warning("HEARTBEAT_REFUSAL user=%s category=%s", user_id, cat)
            return (False, f"refusal:{cat or 'unspecified'} (classifier declined — not chosen silence)", search)

        # Fallback: the model ended with bare text instead of calling send_text (rarer
        # now that speaking is an explicit tool, but kept for robustness). Concatenate
        # EVERY text block, not just the first — with adaptive thinking + inline
        # web_search the model splits the nudge across blocks (a lead-in before the
        # search result, the substance after). Same seam as agent_loop's _join_text.
        text = _bare_text_fallback(resp.content, user_id, briefing)
        if text:
            return (True, text, search)
        # A clean terminal stop with neither a decision tool nor text is an anomaly
        # — log the response shape by name (the signal whose absence let the
        # truncation bug hide) before recording the silent tick.
        logger.warning("HEARTBEAT_NO_OUTPUT user=%s stop=%s blocks=%s",
                       user_id, stop, [getattr(b, "type", None) for b in resp.content])
        return (False, "no message composed", search)
    return (False, "decision loop exhausted", search)


@went_out.sent_by("heartbeat")
def heartbeat_tick(user_id: int):
    """One tick for one user: guardrails -> decision -> log (+ send if speaking).
    Typing bubble before decide() is flag-gated OFF (TYPING_INDICATOR_HEARTBEAT):
    decide may choose silence, and dots followed by nothing reads as a glitch."""
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user or not user.active:
            return
        reason = guardrail_reason(user, session)
        if not reason:
            try:
                reason = night_reason(user, session)
            except Exception as e:  # noqa: BLE001 — a guard must never break the tick
                logger.warning("NIGHT_GUARD_FAILED user=%s err=%s", user_id, e)
        phone = user.phone
    finally:
        session.close()

    if reason:
        _log_tick(user_id, False, f"guardrail:{reason}")
        return

    # Weeks of silence and a pile of unanswered check-ins: this tick is the one last message, not another
    # check-in (gone_quiet.py). It lands here so it obeys every guardrail a check-in does.
    try:
        import gone_quiet
        last = gone_quiet.say_it(user_id) if gone_quiet.enabled() else None
    except Exception as e:  # noqa: BLE001
        logger.warning("GONE_QUIET_SEND_FAILED user=%s err=%s", user_id, e)
        last = None
    if last:
        _log_tick(user_id, True, "last_message", last)
        return

    if config.TYPING_INDICATOR_HEARTBEAT:
        from typing_indicator import typing_start
        typing_start(user_id)  # a friend texting first: dots, then the message
    spoke, payload, search = decide(user_id)
    # Shadow audit (stale_skip.py): a would-skip verdict that the model then SPOKE on is
    # a false negative of the skip rule — the number that decides whether the real skip
    # can be turned on. Only meaningful when the model actually ran (not already skipped).
    if search.get("stale_would_skip") and not payload.startswith(SKIP_PREFIX):
        if spoke:
            logger.warning("HEARTBEAT_STALE_SHADOW_MISS user=%s detail=%s message=%r",
                           user_id, search.get("stale_detail"), payload[:160])
        else:
            logger.info("HEARTBEAT_STALE_SHADOW_HIT user=%s detail=%s reason=%r",
                        user_id, search.get("stale_detail"), payload[:120])
    # Same audit for the dormant backoff (stale_skip.backoff_verdict): a would-skip tick
    # the model spoke on is a text the backoff would have delayed to the next look.
    if search.get("backoff_would_skip") and not payload.startswith(SKIP_PREFIX):
        if spoke:
            logger.warning("HEARTBEAT_BACKOFF_SHADOW_MISS user=%s detail=%s message=%r",
                           user_id, search.get("stale_detail"), payload[:160])
        else:
            logger.info("HEARTBEAT_BACKOFF_SHADOW_HIT user=%s detail=%s reason=%r",
                        user_id, search.get("stale_detail"), payload[:120])
    if spoke and not search.get("sent_inline"):
        looked = _second_look(user_id, payload)
        if not looked:
            # The look took out everything the check-in said (second_look.hollowed): staying silent is the honest
            # outcome, and the tick records why.
            spoke, payload = False, "second look left nothing to say: " + payload[:200]
        else:
            payload = looked
    if spoke:
        if not search.get("sent_inline"):
            send_sms(phone, payload, user_id=user_id, message_type="heartbeat", as_written=True)
        # sent_inline: the text and/or poll already went out inside decide (text first, then
        # the question bubble, then the poll); the tick still records it as spoken.
        _log_tick(user_id, True, "spoke", payload, search=search)
        if ((search.get("briefing_water") or (search.get("briefing_water_if_said") and said_water(payload)))
                and getattr(config, "BRIEFING_WATER_FOLDS_FIRST_PING_ENABLED", True)):
            try:
                from reminders import fold_first_water_slot
                fold_first_water_slot(user_id, now=_naive_utcnow())
            except Exception as e:  # noqa: BLE001 — the briefing is sent; a fold failure is a log line
                logger.warning("WATER_FIRST_SLOT_FOLD_FAILED user=%s err=%s", user_id, e)
        if search.get("morning_open") and getattr(config, "PROGRAM_REMINDER_YIELDS_TO_BRIEFING_ENABLED", True):
            try:
                from reminders import fold_held_program_ping
                fold_held_program_ping(user_id, now=_naive_utcnow())
            except Exception as e:  # noqa: BLE001 — same: the briefing is sent
                logger.warning("PROGRAM_PING_FOLD_FAILED user=%s err=%s", user_id, e)
    else:
        if config.TYPING_INDICATOR_HEARTBEAT:
            from typing_indicator import typing_stop
            typing_stop(user_id)  # chose silence — never leave dots with no message
        _log_tick(user_id, False, payload, search=search)


SWEEP_JOB_ID = "global_heartbeat"


def first_sweep_at(*, now=None) -> datetime:
    """When a new process should run its first check-in sweep: as soon as the last sweep on file is one
    interval old, never sooner than the start-up pause (job_clock). Until a sweep has been stamped (the
    first deploy of this), the newest check-in tick on file stands in for it."""
    import job_clock
    newest = None
    try:
        from sqlalchemy import func
        session = get_session()
        try:
            newest = session.query(func.max(HeartbeatTick.decided_at)).scalar()
        finally:
            session.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("HEARTBEAT_LAST_TICK_READ_FAILED err=%s", e)
    return job_clock.first_run_at(SWEEP_JOB_ID, timedelta(minutes=config.HEARTBEAT_TICK_MINUTES),
                                  now=now, fallback=newest)


def heartbeat_all():
    """Global tick: run a heartbeat for each active allowlisted user. Called by the
    scheduler on the (jittered) interval."""
    if not config.HEARTBEAT_ENABLED:
        return
    session = get_session()
    try:
        # Exclude waitlisted (pending) accounts — they're active=true but not
        # onboarded, so they must never be proactively coached. guardrail_reason
        # also blocks them (defense in depth); filtering here saves the per-user work.
        q = (session.query(User)
             .filter(User.active.is_(True))
             .filter((User.waitlist_status.is_(None)) | (User.waitlist_status != "pending"))
             .filter(User.onboarding_step >= 3))
        if config.HEARTBEAT_ALLOWLIST:
            q = q.filter(User.phone.in_(config.HEARTBEAT_ALLOWLIST))
        user_ids = [u.id for u in q.all()]
    finally:
        session.close()
    for uid in user_ids:
        try:
            heartbeat_tick(uid)
        except Exception as e:
            logger.error("HEARTBEAT_TICK_FAILED user=%s err=%s", uid, e, exc_info=True)


def _bare_text_fallback(content, user_id, briefing=None):
    """The model ended with bare text instead of calling send_text: every text block
    joined, then the briefing + schedule guards. A tool-call element written AS the
    text (live 2026-11-20, reminders: a lone invoke carrying the line) is unwrapped to
    its line; XML mixed into prose is dropped (None → the silent-tick path), never sent."""
    from agent_tools import has_leaked_tool_xml, unwrap_leaked_tool_xml
    text = _join_text(content)
    if text and has_leaked_tool_xml(text):
        text = unwrap_leaked_tool_xml(text)
        logger.warning("HEARTBEAT_TOOL_XML_IN_TEXT user=%s unwrapped=%s", user_id, bool(text))
    if not text:
        return None
    return _guard_schedule_claims(_enforce_briefing(text, briefing, user_id), user_id)
