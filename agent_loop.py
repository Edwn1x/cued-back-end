"""
Phase 2 — the single agent loop (inbound only).

One model call per inbound, one voice, full context. Replaced the legacy
classifier→specialists→merge pipeline, which was deleted in Phase 6 Commit C.
The loop is the SOLE responder now: on any exception the webhook sends one safe
minimal line and logs at ERROR (there is no legacy fallback). Gated by
SINGLE_AGENT_LOOP_ENABLED, kept as a permanently-on lever.

Context is UNIFIED — all memory categories rendered (not the per-agent slice), so
a fact told in one domain is available in another (fixes failure 1). Safety
constraints stay universal via render_categories(include_safety_universal=True).
Model: claude-opus-5-5 (config.AGENT_LOOP_MODEL; was 4.8 until 2026-10-26), no sampling params, adaptive
thinking + low effort held constant (Opus 4.8 rejects temperature/budget_tokens;
switching thinking modes would break the messages cache — see INVESTIGATION §5).
"""

from __future__ import annotations

import logging
import time
import re
import os
from datetime import datetime, timezone, timedelta

import anthropic
import config
from cost_tracking import track
from memory import render_categories, CATEGORIES, render_body_line, render_dietary_line
from models import get_session, User, Message, Workout, Meal, active
from events import todays_events
from split_pointer import get_split_pointer
from llm_client import make_client

logger = logging.getLogger("cued.agent_loop")
client = make_client()

_IDENTITY_PATH = os.path.join(os.path.dirname(__file__), "prompts", "identity.md")
_VOICE_PATH = os.path.join(os.path.dirname(__file__), "prompts", "voice.md")
_identity_cache: str | None = None
_voice_cache: str | None = None

_MEAL_ESTIMATION_PATH = os.path.join(os.path.dirname(__file__), "prompts", "meal_estimation.md")
_meal_estimation_cache: str | None = None

_MEAL_ROUTING_PATH = os.path.join(os.path.dirname(__file__), "prompts", "meal_routing.md")
_meal_routing_cache: str | None = None


def _prompt_path(name: str) -> str:
    return os.path.join(os.path.dirname(_IDENTITY_PATH), name)


def identity_prompt() -> str:
    """prompts/identity.md — the ONE identity (a friend at Berkeley who knows
    training and food cold). Loaded first on every surface: coach loop, heartbeat
    (via _voice_prompt) and onboarding (directly — it never gets the tool rules)."""
    global _identity_cache
    if _identity_cache is None:
        v2 = getattr(config, "PROMPTS_V2_ENABLED", False)
        with open(_prompt_path("identity_v2.md") if v2 else _IDENTITY_PATH, "r", encoding="utf-8") as f:
            text = f.read()
        if getattr(config, "COACHING_PRINCIPLES_ENABLED", False) and not v2:      # v2 has "How you coach" built in
            # "How you coach" (prompts/coaching.md) rides at the end of the identity, so the coach loop,
            # the heartbeat and setup all get it and still share one cached prefix.
            with open(os.path.join(os.path.dirname(_IDENTITY_PATH), "coaching.md"), "r", encoding="utf-8") as f:
                text = text.rstrip("\n") + "\n\n" + f.read()
        _identity_cache = text
    return _identity_cache


def stable_cache_control() -> dict:
    """cache_control for a STABLE prefix block (the voice prompt, the routing prompt,
    training knowledge, the onboarding head): ephemeral with the 1-hour TTL under
    config.PROMPT_CACHE_TTL="1h" (default), plain 5-minute otherwise. Every site uses
    this on the same byte-identical _voice_prompt() so they all read ONE warm entry.
    Ordering rule (API): 1-hour entries must come before 5-minute ones — stable blocks
    are always first and per-turn context is never cached, so it holds everywhere."""
    cc = {"type": "ephemeral"}
    if (config.PROMPT_CACHE_TTL or "").strip().lower() == "1h":
        cc["ttl"] = "1h"
    return cc


MAX_CACHE_BREAKPOINTS = 4        # the API's limit per request, automatic one included
_tail_cache_refused = False      # set when the API 400s a request that carried it (see the reply loop)


def turn_tail_cache(system) -> dict | None:
    """The top-level `cache_control` for a reply-loop request, or None. Automatic caching puts ONE 5-minute
    breakpoint on the last cacheable block and moves it as the turn grows, so calls 2..n of a turn read the
    per-turn context and everything the turn has added so far from cache instead of paying full input price
    for it again. Nothing in `messages` or `system` is touched. None when caching or the flag is off, and
    when the explicit 1-hour breakpoints already fill the request (a fifth is a 400)."""
    if not (config.PROMPT_CACHING_ENABLED and getattr(config, "TURN_TAIL_CACHE_ENABLED", False)) or _tail_cache_refused:
        return None
    if not isinstance(system, list):
        return None                      # string system = caching off for this request shape
    used = sum(1 for b in system if isinstance(b, dict) and b.get("cache_control"))
    if used >= MAX_CACHE_BREAKPOINTS:
        return None
    return {"type": "ephemeral"}         # 5 minutes: it only has to outlive the reply; 1-hour blocks come before it


def context_cache_control() -> dict:
    """The breakpoint at the end of the person's context block on a reply: 5 minutes (it only has to outlive a
    restart and the turn's own later calls; 1-hour entries come before it, as the API requires)."""
    return {"type": "ephemeral"}


def fit_breakpoints(system, *, reserve: int = 0) -> None:
    """Take explicit breakpoints off the shared stable blocks until those left, plus `reserve` (the turn's automatic
    one), fit the API's limit of 4. The voice block keeps its own (the heartbeat shares it) and so does the last
    marked block; a block in between loses its marker. That costs nothing: a breakpoint looks back for entries written
    at earlier block ends, and the people without the in-between block keep writing them. Production: a student at
    a campus with its own rules (voice, routing, campus) plus the turn's tail already used all four; the context
    block's breakpoint is a fifth. In place; a string system is left alone."""
    if not isinstance(system, list):
        return
    marked = [i for i, b in enumerate(system) if isinstance(b, dict) and b.get("cache_control")]
    while len(marked) + reserve > MAX_CACHE_BREAKPOINTS and len(marked) > 2:
        drop = marked.pop(1)           # the first one after the voice: routing before a campus block
        system[drop] = {k: v for k, v in system[drop].items() if k != "cache_control"}


def turn_texts_block(session, user, answering) -> str | None:
    """What RECENT CONVERSATION would have said about the texts this reply answers, minus the texts: they are in the
    message being answered, once (build_loop_context(answering=…)). Their [m…] refs for react_to_message and
    reply_in_thread, in order, and which earlier text each answered when they long-pressed one. None when there is
    nothing to say (no refs, an SMS thread)."""
    ids = sorted({int(i) for i in (answering or ()) if i is not None})
    if not ids:
        return None
    try:
        from models import Message
        from reply_target import notes as _reply_notes
        from tapbacks import is_event_id as _is_event_id
        rows = (session.query(Message).filter(Message.user_id == user.id, Message.id.in_(ids), Message.direction == "in")
                .order_by(Message.id).all())
        if not rows:
            return None
        before = (session.query(Message).filter(Message.user_id == user.id, Message.id < rows[0].id)
                  .order_by(Message.id.desc()).first())
        answers = _reply_notes(session, user.id, ([before] if before is not None else []) + rows)
        from sms import IMAGE_MARKER
        bits, said = [], False
        for m in rows:
            ref = f"[m{m.id}]" if (m.channel == "imessage" and m.provider_sid and not _is_event_id(m.provider_sid)) else ""
            note = (answers.get(m.id) or "").strip()
            said = said or bool(ref or note)
            kind = "(a photo)" if (m.body or "").strip() == IMAGE_MARKER else ""
            bits.append(" ".join(p for p in (ref or "(no ref)", kind, note) if p))
        if not said:
            return None
        which = "the text you are answering" if len(rows) == 1 else f"the {len(rows)} texts you are answering, in order"
        return (f"## THEIR TEXTS ON THIS TURN\nRECENT CONVERSATION leaves out {which}: "
                + ("it is" if len(rows) == 1 else "they are") + " in their message below, not repeated above. "
                + ("Its ref: " if len(rows) == 1 else "Their refs: ") + "; ".join(bits))
    except Exception as e:  # noqa: BLE001 — the refs are a convenience; never cost a turn
        logger.warning("TURN_TEXTS_BLOCK_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None


_voice_cache_cut: str | None = None        # the voice without the retired routing bullets, for the trial list only


def _voice_text(cut: bool) -> str:
    """identity + voice. `cut`: built without the routing bullets whose tool now says the same (prompt_tool_rules)."""
    v2 = getattr(config, "PROMPTS_V2_ENABLED", False)
    places = getattr(config, "PLACE_PROMPTS_ENABLED", False)
    if places or cut:
        # Built from voice.md itself: prompt_tool_rules takes out the routing bullets whose tool now says the
        # same thing; prompt_places gives the same rules with no campus in them, so one prefix serves every place.
        with open(_VOICE_PATH, "r", encoding="utf-8") as f:
            body = f.read()
        if cut:
            import prompt_tool_rules
            body = prompt_tool_rules.without(body)
        if places:
            import prompt_places
            body = prompt_places.shared(body)
        if v2:
            from plain_voice import respell_prompt
            body = respell_prompt(body)
        return identity_prompt() + "\n\n---\n\n" + body
    with open(_prompt_path("voice_v2.md") if v2 else _VOICE_PATH, "r", encoding="utf-8") as f:
        return identity_prompt() + "\n\n---\n\n" + f.read()


def _voice_prompt(user_id=None) -> str:
    """identity.md + voice.md as ONE stable, cacheable prefix. The heartbeat
    composes its system from this same string, so both surfaces stay one person.
    NEVER prepend identity_prompt() to this — it already starts with identity; a
    second copy makes a different byte prefix that can't share the warm cache
    (reminders paid a full 30k-token write on every water ping until 2026-10-26).

    `user_id`: someone on the trial list (config.PERSON_FIRST_TRIAL_USER_IDS) reads the voice without the retired
    routing bullets while the switch is off for everyone else. That is a second prefix, cached for them alone, on
    the reply and the check-in; every other site passes no id and reads the shared one."""
    global _voice_cache, _voice_cache_cut
    import prompt_tool_rules
    if user_id is not None and not prompt_tool_rules.enabled() and prompt_tool_rules.enabled(user_id):
        if _voice_cache_cut is None:
            _voice_cache_cut = _voice_text(True)
        text = _voice_cache_cut
    else:
        if _voice_cache is None:
            _voice_cache = _voice_text(prompt_tool_rules.enabled())
        text = _voice_cache
    # The one shape rule (data_layout.py) is part of the voice every path reads, not a block one path adds.
    try:
        import data_layout
        return data_layout.in_voice(text)
    except Exception as e:  # noqa: BLE001 — the voice goes without it
        logger.warning("DATA_LAYOUT_RULE_FAILED err=%s", e)
        return text


_place_doc_cache: dict = {}


def _place_doc_text(place: str) -> str:
    """The rules only this place has data for (prompt_places.place_doc), in the voice the prompt is in."""
    v2 = bool(getattr(config, "PROMPTS_V2_ENABLED", False))
    key = (place, v2)
    if key not in _place_doc_cache:
        import prompt_places
        with open(_VOICE_PATH, "r", encoding="utf-8") as f:
            doc = prompt_places.place_doc(f.read(), place)
        if v2:
            from plain_voice import respell_prompt
            doc = respell_prompt(doc)
        _place_doc_cache[key] = doc
    return _place_doc_cache[key]


def place_blocks(user) -> list[dict]:
    """The system block(s) for this person's place, to go right after the shared stable prefix. Stable
    text, so it is cached too: people at one campus share the entry. Empty when the split is off, and for
    anyone who is not at a campus with rules of its own (place_profiles.uses_berkeley covers "away")."""
    if not getattr(config, "PLACE_PROMPTS_ENABLED", False) or user is None:
        return []
    try:
        import place_profiles
        if not place_profiles.uses_berkeley(user):
            return []
        block = {"type": "text", "text": _place_doc_text("berkeley")}
        if config.PROMPT_CACHING_ENABLED:
            block["cache_control"] = stable_cache_control()
        return [block]
    except Exception as e:  # noqa: BLE001 — a missing campus block must not cost them the turn
        logger.warning("PLACE_BLOCK_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return []


def _meal_estimation_prompt() -> str:
    global _meal_estimation_cache
    if _meal_estimation_cache is None:
        with open(_MEAL_ESTIMATION_PATH, "r", encoding="utf-8") as f:
            _meal_estimation_cache = f.read()
    return _meal_estimation_cache


def _meal_routing_prompt() -> str:
    global _meal_routing_cache
    if _meal_routing_cache is None:
        with open(_MEAL_ROUTING_PATH, "r", encoding="utf-8") as f:
            _meal_routing_cache = f.read()
    return _meal_routing_cache


def _lifts(user) -> bool:
    """Code may assume a lifting program for them (what_they_train.lifting, fail-open to today's behaviour)."""
    try:
        import what_they_train
        return what_they_train.lifting(user)
    except Exception:  # noqa: BLE001
        return True


def _known_gaps(user) -> list[str]:
    """What the coach does NOT know — models ask good follow-ups when they see gaps."""
    gaps = []
    if not (user.confirmed_workout_time or user.workout_time):
        gaps.append("workout time is unconfirmed")
    if not get_split_pointer(user.id) and _lifts(user):
        gaps.append("no known split day yet — hasn't logged a workout")
    from food_logger import known_gap_line
    fl = known_gap_line(user)
    if fl:
        gaps.append(fl)
    return gaps


# Late-hour / near-sleep detection for the REACTIVE nudging priority-flip. Small-hours
# default when the user has no parseable sleep pattern: 1am–6am local. A late-night
# sleep_time only shifts the START later (someone who sleeps 2am isn't "past sleep" at
# 1am); an evening sleep_time (10pm) does NOT make 10pm "too late to eat dinner" — the
# 1am floor governs then. See config.LATE_HOUR_SLEEP_FIRST_ENABLED.
LATE_HOUR_DEFAULT_START = 1   # 1am local
LATE_HOUR_DEFAULT_END = 6     # 6am local


def _after_midnight_bed_wake(user, session=None) -> tuple[int, int | None] | None:
    """(bed_hour, wake_hour) local when their usual bedtime is AFTER midnight (0–6am) —
    measured (watch) first, else the profile clock values. None when bed is in the evening
    or unknown: then the clock's idea of "late" is roughly right and no signal is owed."""
    from heartbeat import _parse_hour
    measured = _measured_late_hours(user, session)
    if measured is not None:
        hs, hw = measured
    else:
        hs = _parse_hour(getattr(user, "sleep_time", None))
        hw = _parse_hour(getattr(user, "wake_time", None))
    if hs is None or not (0 <= hs <= LATE_HOUR_DEFAULT_END):
        return None
    return hs, hw


def _hour_words(h: int | None, *, fallback: str) -> str:
    if h is None:
        return fallback
    if h == 0:
        return "midnight"
    if h == 12:
        return "noon"
    return f"{h}am" if h < 12 else f"{h - 12}pm"


def _evening_not_late_block(user, session=None, *, now: datetime = None) -> str | None:
    """The EVENING FOR THEM, NOT LATE signal: 9pm → their (after-midnight) bed hour, so the
    coach doesn't read 10:56pm as bedtime for someone who sleeps at 3. Live 2026-10-05
    (user 48): "it's almost 11, maybe just sleep" / "it's past 11, u eating or calling it?".
    Flag-gated, fail-open (None)."""
    if not config.EVENING_NOT_LATE_SIGNAL_ENABLED:
        return None
    try:
        bw = _after_midnight_bed_wake(user, session)
        if not bw:
            return None
        bed, wake = bw
        from timefmt import resolve_tz
        ref = now if now is not None else _late_clock()
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        local = ref.astimezone(resolve_tz(user))
        if not (local.hour >= 21 or local.hour < bed):
            return None
        clock = local.strftime("%I:%M%p").lstrip("0").lower()
        return (
            "## EVENING FOR THEM, NOT LATE\n"
            f"It's {clock}; their usual bed is ~{_hour_words(bed, fallback='after midnight')} "
            f"(up ~{_hour_words(wake, fallback='late morning')}). This is mid-evening on THEIR clock. "
            "Do NOT call it late, suggest sleep, or 'call it a night' — eating now is normal for them "
            "and still today's food. Late is defined by their rhythm, not the wall clock: when it is "
            "actually past their bedtime, the past-bedtime sleep-first block appears instead."
        )
    except Exception:  # noqa: BLE001 — a clock/tz hiccup must never break a turn
        return None


def _up_since_block(user, session=None, *, now: datetime = None) -> str | None:
    """They're UP — today's wake is KNOWN (watch sleep end, or their first activity), it was
    at least UP_SINCE_MIN_MINUTES ago, and it's daytime. Says so, and that any 'go sleep'
    earlier in the thread belongs to last night. Live 2026-10-08 12:33 PT (user 48): the
    reply to "What?" ended "go sleep rn" 44 minutes after a measured 11:50 wake, in class —
    the 5am exchange carried forward because nothing marked the sleep in between.
    Profile / typical wakes are guesses, not evidence they're up → no block. Fail-open."""
    if not config.UP_SINCE_SIGNAL_ENABLED or session is None:
        return None
    try:
        from wake_model import resolve_wake
        from timefmt import resolve_tz
        info = resolve_wake(user, session, now=now)
        if info is None or info.source not in ("measured_today", "activity") or info.at_utc is None:
            return None
        ref = now if now is not None else _late_clock()
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        local = ref.astimezone(resolve_tz(user))
        woke_local = info.at_utc.replace(tzinfo=timezone.utc).astimezone(resolve_tz(user))
        mins = int((ref - info.at_utc.replace(tzinfo=timezone.utc)).total_seconds() // 60)
        if mins < config.UP_SINCE_MIN_MINUTES or local.hour >= 21 or woke_local.date() != local.date():
            return None
        how = "the watch's sleep end" if info.source == "measured_today" else f"their first activity ({info.detail or 'text'})"
        up = f"{mins} min" if mins < 120 else f"{mins // 60}h{mins % 60:02d}"
        clock = woke_local.strftime("%I:%M%p").lstrip("0").lower()
        return (
            f"## UP SINCE {clock} (today — {how})\n"
            f"They've been up {up}. Any \"go sleep\" / \"go down now\" / sleep math earlier in this thread "
            "was LAST NIGHT, before they slept — it is stale now; do not repeat it or tell them to sleep. "
            "A short night can shape today's plan (a lighter session, an earlier bed tonight), never a "
            "mid-day bedtime push."
        )
    except Exception as e:  # noqa: BLE001 — a hint must never break a turn
        logger.warning("UP_SINCE_BLOCK_FAILED user=%s err=%s", getattr(user, "id", "?"), e)
        return None


def _late_clock() -> datetime:
    """The reactive loop's clock (aware UTC). Patched in tests to freeze a wall time so
    the late-hour signal is deterministic (never assert against real now — date-fragile). While a restartable reply
    builds its context this is the turn's pinned clock (timefmt.pinned_clock)."""
    from timefmt import utc_now
    return utc_now()


def _measured_late_hours(user, session):
    """(bed_hour, wake_hour) local from the MEASURED sleep window, or None → static
    profile times. Flag-gated by MEASURED_SLEEP_WINDOW_ENABLED; fail-open."""
    if session is None or not config.MEASURED_SLEEP_WINDOW_ENABLED:
        return None
    try:
        from wearable_read import measured_sleep_window
        w = measured_sleep_window(user, session)
        if not w:
            return None
        return w.bed_hm[0], w.wake_hm[0]
    except Exception:  # noqa: BLE001
        return None


def _late_hour_window(user, session=None) -> tuple[int, int]:
    """(start_hour, end_hour) local — the small-hours 'past sleep' window. Uses the user's
    sleep_time as the start when it parses to a genuine late-night hour (midnight–6am) and
    wake_time as the end when it parses to a morning hour; otherwise the 1am–6am default.
    When a MEASURED sleep window is available (typical bed/wake from the watch), its hours
    REPLACE the static profile hours — same small-hours constraints. Always returns a clean
    small-hours window (falls back to the default if the derived bounds would be
    degenerate)."""
    from heartbeat import _parse_hour
    start, end = LATE_HOUR_DEFAULT_START, LATE_HOUR_DEFAULT_END
    measured = _measured_late_hours(user, session)
    if measured is not None:
        hs, hw = measured
    else:
        hs = _parse_hour(getattr(user, "sleep_time", None))
        hw = _parse_hour(getattr(user, "wake_time", None))
    # Only a small-hours sleep_time moves the start (a 2am sleeper isn't "past sleep" at
    # 1am). An evening/late-evening sleep_time is ignored here — the 1am floor still holds.
    if hs is not None and 0 <= hs <= LATE_HOUR_DEFAULT_END:
        start = hs
    # A morning wake_time (up to 8am) tightens the end to it; a late waker keeps the 6am
    # cap so we never tell someone who's clearly awake and texting at, say, 10am to sleep.
    if hw is not None and 0 <= hw <= 8:
        end = hw
    if not (0 <= start < end <= 12):
        start, end = LATE_HOUR_DEFAULT_START, LATE_HOUR_DEFAULT_END
    return start, end


def _is_late_hour(user, *, now: datetime = None, session=None) -> bool:
    """True when the user's LOCAL time is in the small hours past their sleep pattern —
    the moment reactive nutrition nudging should prioritize sleep over macro-completion.
    When a `session` is given the window prefers the user's MEASURED bed/wake (flag-gated),
    else the static profile times. Flag-gated + fail-open: any error → False (today's
    behavior)."""
    if not config.LATE_HOUR_SLEEP_FIRST_ENABLED:
        return False
    try:
        from timefmt import resolve_tz
        ref = now if now is not None else _late_clock()
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        local_hour = ref.astimezone(resolve_tz(user)).hour
        start, end = _late_hour_window(user, session)
        return start <= local_hour < end
    except Exception:  # noqa: BLE001 — a clock/tz hiccup must never break a turn
        return False


def _new_here_block(user, *, now: datetime | None = None) -> str | None:
    """The orientation block for a user who finished setup within
    NEW_USER_ORIENTATION_HOURS. None once they've been around (or before setup)."""
    if (getattr(user, "onboarding_step", 0) or 0) < 3:
        return None
    created = getattr(user, "created_at", None)
    if not created:
        return None
    ref = now or datetime.now(timezone.utc)
    ref = ref.astimezone(timezone.utc).replace(tzinfo=None) if ref.tzinfo else ref   # naive UTC, like the column
    created = created.replace(tzinfo=None) if created.tzinfo else created
    hours = (ref - created).total_seconds() / 3600.0
    if hours < 0 or hours > config.NEW_USER_ORIENTATION_HOURS:
        return None
    h = int(hours)
    age = "under an hour" if h < 1 else f"~{h}h"
    return (
        f"## NEW HERE (finished setup {age} ago)\n"
        "They may not know what to do with you yet. When they ask \"what now\" / \"so what do i do\" / "
        "\"ok?\" or seem lost, give the short orientation in 1–2 lines, in your voice: text or pic what "
        "u eat and it's logged against ur targets; say when ur heading to the gym (or \"starting push\") "
        "and the card shows up; a morning rundown lands when u wake; calendar / watch connect offers "
        "come over the next day. Never answer \"nothing til ur at the gym\" — food and the day are "
        "yours too. Don't repeat the orientation once they've started doing things."
    )


def _reengagement_cue(user, session) -> str | None:
    """First text back after a long gap (founder 2026-11-04). Live u33: 26 days dark under
    179 water gifs, tapbacked + typed 👍 to the ping check-in within a minute; the reply
    turn read "Coach: <ask> / Krla: 👍", followed the react-instead-of-texting rule and
    sent a bare 👍 — nothing in the reactive context said it was her first text in 26 days
    (only the heartbeat gets TIME SINCE THEIR LAST MESSAGE). This cue is that line for the
    reply turn, with the founder's call attached: their 👍 is a door, so react AND send one
    bubble of concrete OFFERS ("ok, they stay. how u been? any meals from today you want to
    log? midterm season — want a study room link? i got you"), not a vague "anything you
    need?" and never a training-gap nudge. The dating is stale_skip.last_return (burst-safe;
    the heartbeat reads the same fact so it never stacks a second text on this one)."""
    from stale_skip import last_return, return_offers
    ret = last_return(user, session)
    if not ret:
        return None
    if ret["hours_ago"] > 2 or ret["coach_text_after"]:
        return None   # not the live turn for that text, or it has already been answered
    from timefmt import render_date
    since = render_date(ret["prev_at"], user)
    offers = return_offers(user, session=session)
    lines = [
        f"## FIRST TEXT FROM THEM IN {round(ret['gap_days'])} DAYS — re-engagement turn",
        f"They went quiet on {since} and just texted. Whatever they sent — a 👍, an 'ok', a pic — is a "
        "door opening, not an acknowledgment, and this turn is the one shot at it: the react-only "
        "rule does NOT apply here. React if it's earned, then ALSO send ONE short bubble, friend "
        "first: say what their text did in a few words, ask how they've been, and OFFER two or three "
        "concrete things you can actually do for them right now — exactly these, in this order, and "
        "nothing else off your capability list (no gym-crowd check, no workout card unless it is "
        "listed here): " + "; ".join(offers) + ". Close "
        "with that you're around ('lmk if u need anything, i got you'). If their text carries a real "
        "ask or something to log, handle that FIRST and let the offers shrink to whatever is left — "
        "the full offers bubble is for a bare 👍 / ok / hey. Leave out: how long it's been (beyond "
        "'been a min'), the training gap, their numbers, anything to fix. If they don't answer, "
        "that's the end of it — no second nudge.",
    ]
    if ret["answers_checkin"]:
        lines.append("Their text answers the ping check-in you sent ('still want the water pings?'): a 👍 "
                     "or anything warm means the pings STAY — code already kept them, there is nothing "
                     "to call, just say so ('ok, they stay'). Only an explicit stop means cancel_reminder.")
    return "\n".join(lines)


def sms_thread_block(user) -> str | None:
    """What the coach is told when this thread is on SMS and a move to iMessage is possible. Production 2026-12-07
    (user 110): "im iphone" got "Got it. What time do you usually go to sleep?", and she had been on SMS for two
    days because the sign-up link went untapped, not because she has no iPhone. Nobody should have to say it first:
    the coach sees how they came to be on SMS, what device the sign-up came from, whether the link already went,
    and what moving gets them. When to bring it up, and reading what they say about their phone, is the coach's."""
    if not (getattr(config, "MOVE_TO_IMESSAGE_TOOL_ENABLED", True) and config.IMESSAGE_CHANNEL_ENABLED and config.SIDECAR_URL):
        return None
    from sms import _resolve_channel as _chan
    if _chan(user.id) == "imessage":
        return None
    feats = user.features_introduced if isinstance(getattr(user, "features_introduced", None), dict) else {}
    device = feats.get("signup_device")
    offered = feats.get("imessage_move_offered_at")
    pref = (getattr(user, "preferred_channel", None) or "sms")
    if getattr(user, "imessage_opted_in_at", None):
        how = "They have texted on iMessage before, so they have an iPhone; a send failed and the thread dropped back to SMS."
    elif pref == "imessage" and getattr(user, "channel_failed_over", False):
        how = ("At sign-up they were sent a link to start on iMessage and never tapped it, so the thread fell back to "
               "SMS. They did not say they have no iPhone.")
    elif getattr(user, "photon_user_id", None):
        how = "At sign-up they tapped 'I don't have an iPhone'. People mis-tap that, so take their word if they say otherwise."
    else:
        how = "They started on SMS. Whether they have an iPhone is not known."
    lines = ["## THIS THREAD IS ON SMS", how]
    if device == "iphone":
        lines.append("The sign-up form was filled in on an iPhone, so they almost certainly have one.")
    elif device == "android":
        lines.append("The sign-up form was filled in on an Android phone, so SMS is probably right for them: leave it.")
    lines.append("On iMessage a workout is a card they tap through, questions come as polls and photos come through "
                 "sharp. On SMS a workout is one text per exercise and none of that exists.")
    if offered:
        lines.append(f"You already sent them the link to move on {str(offered)[:10]}. Do not bring it up again unless they do.")
    else:
        said_no = pref != "imessage" and bool(getattr(user, "photon_user_id", None)) and not getattr(user, "imessage_opted_in_at", None)
        if device == "android" or (said_no and device != "iphone"):
            lines.append("Do not offer the move yourself. If they ever say they do have an iPhone, call move_to_imessage then.")
        else:
            lines.append("You have never offered the move, and it is on you to, once: nobody should have to tell you "
                         "what phone they have. The moment is the next time they are about to train or you start a "
                         "workout for them: say in one line what they get there and call move_to_imessage in that "
                         "same turn (it texts them the one-tap link). Set knows_iphone=false when all you have is "
                         "that they never said no; the link text then says 'if you're on an iPhone' for you.")
    lines.append("Whatever they say about their phone, in any words, is yours to read: if it means they have an "
                 "iPhone, call move_to_imessage in that same turn.")
    return "\n".join(lines)


def _ends_on_the_shape_pointer(build):
    """Every loop-based path's context (a reply, a setup turn, a check-in, a follow-up, a background task) ends on
    the same one-line pointer to the shape rule (data_layout.closing_line). The rule itself is in the voice prompt;
    this is the last thing read before writing, after whatever a path added about how much to say."""
    import functools

    @functools.wraps(build)
    def with_pointer(user, session, **kw) -> str:
        context = build(user, session, **kw)
        try:
            import data_layout
            closing = data_layout.closing_line(user)
            if closing:
                context = f"{context}\n\n{closing}"
        except Exception as e:  # noqa: BLE001 — the context goes without it
            logger.warning("DATA_LAYOUT_CLOSING_FAILED err=%s", e)
        return context
    return with_pointer


WORKOUT_ROW_EXERCISES = 6       # exercises shown per row in RECENT WORKOUTS; the rest are counted
WORKOUT_ROW_NOTE_CHARS = 100    # the note saved with a row, cut at a word


def _workout_contents(w) -> str:
    """What a RECENT WORKOUTS row holds: its type, the exercises with their numbers, and the note saved with it.

    Production 2026-12-28: the coach logged "kettlebell routine" with the note "exercises not given yet", then hours
    later asked whether the kettlebell routine was still coming and said it would log it once it knew what was in it.
    The block printed only id, date and type ("(logged)"), so it could not see the row it had written. Meals have
    always shown their description; a workout now shows what is in it the same way."""
    import re as _re
    from day_recap import _exercise_bits
    kind = " ".join(str(w.workout_type or "logged").replace("_", " ").split())[:30]
    rows = [e for e in (w.exercises or []) if isinstance(e, dict) and e.get("name")]
    bits = _exercise_bits(rows[:WORKOUT_ROW_EXERCISES])
    more = len(rows) - WORKOUT_ROW_EXERCISES
    out = f"{kind}: " + ", ".join(bits) + (f" +{more} more" if more > 0 else "") if bits else f"{kind}: no exercises written"
    note = " ".join(str(w.user_notes or "").split())
    if _re.fullmatch(r"card session #\d+", note):
        note = "from the workout card"
    elif len(note) > WORKOUT_ROW_NOTE_CHARS:
        note = note[:WORKOUT_ROW_NOTE_CHARS].rsplit(" ", 1)[0] + "…"
    return out + (f" (note: {note})" if note else "")


@_ends_on_the_shape_pointer
def build_loop_context(user, session, *, answering=None) -> str:
    """The VOLATILE per-user block, injected AFTER the cached voice prefix.

    UNIFIED memory render (all categories + universal safety) is the failure-1 fix:
    the single loop sees every domain's facts, not a per-agent slice.

    answering: ids of their messages this reply answers. They are left out of RECENT CONVERSATION, because the
    reply's own user message carries them (with their photos), and a block that does not contain them has the same
    bytes when a second text restarts the reply: the restart reads it from cache (turn_texts_block says which refs
    those texts have). None or empty: every message in the window, as before.
    """
    profile = user.user_profile_memory or {}
    parts: list[str] = []

    # Plain English for the people who don't text in slang (plain_voice.py, founder 2026-11-09,
    # user 94: 67). First block after the cached voice prefix so it reads as the override it is.
    from plain_voice import prompt_block as _plain_voice_block
    _pv = _plain_voice_block(user)
    if _pv:
        parts.append(_pv)
    # THEIR LANGUAGE (language.py): the one line that says which language every text goes in, when it is not English.
    try:
        import language as _language
        _lb = _language.context_block(user, tool=bool(config.LANGUAGE_SETTING_ENABLED))
    except Exception:  # noqa: BLE001
        _lb = None
    if _lb:
        parts.append(_lb)

    # GOAL (goals.py): what they are going for, the one-month mark, this week. At the top, on
    # every path that starts here: a reply, a heartbeat tick, a setup turn.
    try:
        import goals as _goals
        _gb = _goals.context_block(user, session=session)
    except Exception:  # noqa: BLE001
        _gb = None
    if _gb:
        parts.append(_gb)

    # WHERE THEY ARE (where.py): the usual place, and a current one when they are away.
    try:
        import where as _where
        _where.settle(user.id)
        _wb = _where.context_block(user)
    except Exception:  # noqa: BLE001
        _wb = None
    if _wb:
        parts.append(_wb)
    # WHAT THEY TRAIN (what_they_train.py): the activity and the place, in their words, once they have said it.
    try:
        import what_they_train as _wtt
        _tb = _wtt.context_block(user)
    except Exception:  # noqa: BLE001
        _tb = None
    if _tb:
        parts.append(_tb)
    # OPEN COMMITMENTS (commitments.py): what they said they'd do, what the coach said it would come back to.
    try:
        import commitments as _commitments
        _cb = _commitments.context_block(user, session)
    except Exception:  # noqa: BLE001
        _cb = None
    if _cb:
        parts.append(_cb)
    # THE NIGHTLY RECAP (coach_recap.py): what the automatic recap is, for the people the coach writes it for, so a
    # promise about it is one that will be kept.
    try:
        import coach_recap as _coach_recap
        _cr = _coach_recap.context_line(user)
    except Exception:  # noqa: BLE001
        _cr = None
    if _cr:
        parts.append(_cr)
    # WHICH OF THEIR GOOGLE CALENDARS YOU ARE READING (calendar_use.py): only when some are not being read.
    try:
        import calendar_use as _calendar_use
        _cu = _calendar_use.context_block(user, session)
        if _cu:
            parts.append(_cu)
    except Exception as _e:  # noqa: BLE001
        logger.warning("CALENDAR_USE_BLOCK_FAILED user=%s err=%s", user.id, _e)
    # ON THEIR CALENDAR BUT NOT THEIRS (calendar_not_theirs.py) and HOW THEY TALK (how_they_talk.py).
    try:
        import calendar_not_theirs as _cnt
        _nt = _cnt.context_block(user)
        if _nt:
            parts.append(_nt)
        import how_they_talk as _htt
        _ht = _htt.context_block(user)
        if _ht:
            parts.append(_ht)
    except Exception as _e:  # noqa: BLE001
        logger.warning("LEARNED_BLOCKS_FAILED user=%s err=%s", user.id, _e)
    # WHAT THEY ASKED YOU TO LEAVE OUT (coaching_scope.py), then what the coach left unasked when it closed setup
    # at their ask (setup_close.py).
    try:
        import coaching_scope as _coaching_scope
        _scope = _coaching_scope.context_block(user)
        if _scope:
            parts.append(_scope)
        import setup_close as _setup_close
        _sc = _setup_close.context_block(user)
        if _sc:
            parts.append(_sc)
        import setup_sequence as _setup_sequence
        _sm = _setup_sequence.context_block(session, user)   # the setup poll, while it is the coach's to send
        if _sm:
            parts.append(_sm)
    except Exception as _e:  # noqa: BLE001
        logger.warning("SETUP_CLOSE_BLOCK_FAILED user=%s err=%s", user.id, _e)

    # WHEN THEY ARE UP (wake_varies.py): for someone whose wake time varies, what the coach needs to reason
    # about whether they are awake before it starts their day.
    try:
        import wake_varies as _wake_varies
        _wv = _wake_varies.context_block(user, session)
    except Exception:  # noqa: BLE001
        _wv = None
    if _wv:
        parts.append(_wv)

    # Render every timestamp in the user's LOCAL zone (burn-in fix) — the model has no
    # local clock to reason "tomorrow/later" against otherwise, and bare UTC is 7h ahead.
    from timefmt import render_time, render_date, now_anchor, local_day_bounds, to_local
    _local = config.CONTEXT_LOCAL_TIME_ENABLED

    def _t(dt, *, relative=True):
        return render_time(dt, user, relative=relative) if _local else f"{dt:%H:%M}Z"

    def _d(dt):
        return render_date(dt, user) if _local else f"{dt:%m-%d}"

    # 1. Unified memory (ALL categories, safety appended universally). Fix 2: expose
    # each fact's [id:…] so the model can update/invalidate a specific entry precisely
    # (invalidate needs an entry_id; without ids shown it could only use the fragile
    # substring update). The ids are threaded into the injected block via render_categories.
    # coaching_lessons are the coach's notes about ITSELF, not facts about the user —
    # they render as their own authoritative block below, never inside this one.
    _fact_cats = tuple(c for c in CATEGORIES if c != "coaching_lessons")
    mem_text, _ids = render_categories(
        profile, _fact_cats, include_safety_universal=True,
        show_ids=config.MEMORY_ENTRY_IDS_IN_PROMPT_ENABLED)
    if mem_text:
        parts.append(f"## WHAT YOU REMEMBER ABOUT {user.name.upper()}\n{mem_text}")

    # 1a. The page on them (person_page.py), rewritten nightly from their thread: who they are, what not to do with
    # them, what we got wrong, which texts they welcome. Empty until PERSON_PAGE_SHOWN_ENABLED. It reaches the
    # heartbeat too, whose _proactive_context begins with this builder (checkin_person leaves its own copy out then).
    try:
        import person_page as _person_page
        _pg = _person_page.context_block(user, session)
        if _pg:
            parts.append(_pg)
    except Exception as e:  # noqa: BLE001 — never break a turn over the page
        logger.warning("PERSON_PAGE_CONTEXT_FAILED user=%s err=%s", user.id, e)

    # 1b. Lessons from coaching them (lessons.py) — flag-gated, fail-open; also reaches
    # the heartbeat, whose _proactive_context begins with this builder.
    try:
        from lessons import lessons_block
        _lb, _ = lessons_block(user)
        if _lb:
            parts.append(_lb)
    except Exception as e:  # noqa: BLE001 — never break a turn over a hint
        logger.warning("LESSONS_CONTEXT_FAILED user=%s err=%s", user.id, e)

    # 1c. NEW HERE — the first hours after setup. Live 2026-10-05 (user 48, from zero):
    # "So what now" ×3 → "nothing til ur at the gym. wanna lock the squat number" — the
    # product collapsed to workouts for someone who had just been told it logs food and
    # reads his calendar. The block names what to say to "what now".
    nh = _new_here_block(user)
    if nh:
        parts.append(nh)

    # 2. Typed-column profile (source of truth for body/diet/targets).
    if user.profile_summary:
        parts.append(f"## PROFILE\n{user.profile_summary}")
    body = render_body_line(user)
    diet = render_dietary_line(user)
    if body:
        parts.append(body)
    if diet:
        parts.append(diet)
    if (user.food_context or "").strip():
        parts.append(f"Food context: {user.food_context.strip()}")
    if config.SAVE_MENU_TOOL_ENABLED:
        from saved_menus import render_menus_block
        menus = render_menus_block(getattr(user, "saved_menus", None))
        if menus:
            parts.append(menus)
    if config.SOURCES_ENABLED:
        from sources import render_sources_block
        srcs = render_sources_block(getattr(user, "sources", None))
        if srcs:
            parts.append(srcs)
    # Staged-but-unwritten proposals (the confirm gate): a yes in this turn must be actionable.
    try:
        from agent_tools import render_pending_block
        pend = render_pending_block(user.id)
        if pend:
            parts.append(pend)
    except Exception as e:  # noqa: BLE001 — context must never fail on this
        logger.warning("PENDING_BLOCK_FAILED user=%s err=%s", getattr(user, "id", None), e)

    # Cross-turn image persistence: what recent inbound photos showed (the image itself
    # is gone next turn — this is the durable trace so a later turn references it instead
    # of mislabeling it, denying it was sent, or re-asking what it already answered).
    if config.RECENT_MEDIA_ENABLED:
        from recent_media import render_recent_photos_block
        photos = render_recent_photos_block(getattr(user, "recent_photos", None))
        if photos:
            parts.append(photos)
    try:
        import photo_keep as _photo_keep
        kept = _photo_keep.context_block(user, session) if config.READ_IMAGE_ENABLED else ""
        if kept:
            parts.append(kept)                       # the ones still held, which look_at_photo can show again
    except Exception as e:  # noqa: BLE001 — context must never fail on this
        logger.warning("KEPT_PHOTOS_BLOCK_FAILED user=%s err=%s", getattr(user, "id", None), e)

    # 3. Events, lifecycle-aware (memory-freshness Fix 1). Upcoming vs passed is a
    # FACT computed from the row's datetimes — the model must never infer it from a
    # timeless string (that's how a Jul 31 interview resurfaced Aug 3 as upcoming).
    from events import upcoming_events, recently_passed_events, event_end
    _now_utc = datetime.now(timezone.utc).replace(tzinfo=None)

    def _is_all_day(e):
        if getattr(e, "all_day", False):     # synced calendar all-day events set this
            return True
        if not e.occurred_at or not e.ends_at:
            return False
        s_l, e_l = to_local(e.occurred_at, user), to_local(e.ends_at, user)
        return (s_l.hour, s_l.minute) == (0, 0) and (e_l.hour, e_l.minute) == (23, 59)

    # Calendar-ish sources (log_event, gcal, bcourses) carry a title in raw_text and
    # render the same way; only the regex floor (went_to_gym/in_class) uses event_type.
    _CAL_SRC = ("model", "gcal", "bcourses", "canvas")

    # 3a. Today's events (local-day). Regex floor (went_to_gym / in_class) AND
    # model-logged dated schedule items (log_event) — the latter carry a description
    # in raw_text + a start/end window, so a timely check-in can reference them.
    # What the school's own calendar says about this week (school_week.py): a synced calendar
    # keeps listing a repeating lecture through reading week and finals.
    try:
        import school_week
        _sw = school_week.note(user, to_local(_now_utc, user).date())
        if _sw:
            parts.append(_sw)
    except Exception as _e:  # noqa: BLE001 — a note must never break the context
        logger.warning("SCHOOL_WEEK_BLOCK_FAILED user=%s err=%s", user.id, _e)

    evs = todays_events(user.id)
    if evs:
        def _fmt_event(e):
            if e.source in _CAL_SRC:
                label = (e.raw_text or e.title or e.event_type or "").strip()
                if _is_all_day(e):
                    span = " (all day)"
                elif e.occurred_at:
                    span = f" {_t(e.occurred_at, relative=False)}" + (
                        f"–{_t(e.ends_at, relative=False)}" if e.ends_at else "")
                elif e.ends_at:
                    span = f" until {_t(e.ends_at, relative=False)}"
                else:
                    span = ""
            else:
                label = e.event_type
                span = f" until {_t(e.ends_at, relative=False)}" if e.ends_at else ""
            # [id N] so the model can reference/correct/delete an event via manage_log,
            # the same way it can for meals and workouts.
            line = f"[id {e.id}] {label}{span}"
            # A same-day 2:15pm event at 6pm must not read like one at 9pm.
            if e.source in _CAL_SRC and e.occurred_at and event_end(e) < _now_utc:
                if getattr(config, "PLAIN_FACTS_ENABLED", False):
                    line += " — already over"                # the fact; it was an order on every past event
                else:
                    line += (" — PASSED (already happened; never treat as upcoming, "
                             "at most one natural follow-up)")
            return line
        ev_txt = "; ".join(_fmt_event(e) for e in evs)
        parts.append(f"## TODAY'S EVENTS\n{ev_txt}")

    # 3b. Forward visibility — the reader gap: an event for Friday used to be
    # invisible until Friday, so "interview tomorrow, get some sleep" was impossible.
    ups = upcoming_events(user.id)
    if ups:
        def _fmt_upcoming(e):
            label = (e.raw_text or e.event_type or "").strip()
            when = _d(e.occurred_at)
            if not _is_all_day(e):
                when += f" {_t(e.occurred_at, relative=False)}"
                # Include the end the same way today's events do — otherwise a synced
                # calendar event's end time (ends_at) never reaches the coach, so "when
                # does my friday quiz end" reads as "the calendar has no end time" when it
                # does (live: founder 2026-09-24).
                if e.ends_at:
                    when += f"–{_t(e.ends_at, relative=False)}"
            rep = " (repeats)" if getattr(e, "series_id", None) else ""
            return f"[id {e.id}] {label} — {when}{rep}"
        _ask_first = ""
        try:
            import calendar_not_theirs as _cnt_ask
            if _cnt_ask.enabled() and any(e.source in ("gcal", "bcourses", "canvas") for e in ups):
                _ask_first = _cnt_ask.ASK_FIRST + "\n"
        except Exception:  # noqa: BLE001
            pass
        parts.append("## UPCOMING EVENTS (next 7 days — logged ahead of time; you may "
                     "reference or prep them)\n" + _ask_first
                     + "\n".join(_fmt_upcoming(e) for e in ups))

    # 3c. Bounded follow-up window (48h), then the event retires. Once-ness comes
    # from the anti-repetition machinery (tick history / RECENT PROACTIVE), and
    # manage_log delete is the explicit retire path — no stored lifecycle state.
    passed = recently_passed_events(user.id)
    if passed:
        parts.append("## RECENTLY PASSED (happened, not followed up on yet — at most "
                     "ONE natural \"how'd it go\", then let it go; NEVER mention as "
                     "still upcoming)\n"
                     + "\n".join(f"[id {e.id}] {(e.raw_text or e.event_type or '').strip()}"
                                 f" — {_d(e.occurred_at)}" for e in passed))

    # 4. Their split as a day cycle (their own grouping when they gave one), then the
    # pointer WITH provenance — the model hedges on inferred days. Live 2026-09-22
    # (user 43): the loop never saw the split at all, so "bro split" was invisible.
    from split_pointer import cycle_for
    from workouts.templates import day_label
    cycle = cycle_for(user)
    split_label = (user.current_split or user.confirmed_training_split or "").strip()
    if cycle:
        parts.append(
            f"## SPLIT\n{split_label or 'their days'}: " + " → ".join(day_label(d) for d in cycle)
            + ". start_workout_session picks the next day in this order unless they name one "
              "(template_key accepts these day keys: " + ", ".join(cycle) + ")."
        )
    elif split_label and split_label.lower() not in ("none",):
        parts.append(
            f"## SPLIT\n{split_label} — but WHICH days they run isn't saved, so the card can't "
            f"be built. When they mention their days (\"chest and bis, back and tris, legs\"), "
            f"call save_routine with split_days."
        )
    try:
        from training_pause import is_paused, describe
        if is_paused(user):
            parts.append("## TRAINING PAUSED " + describe(user) + " — they told you they're out. No sessions, "
                         "cards, gym pings or 'why'd u skip' till then; food and sleep coaching as usual; ask how "
                         "they're feeling only if it fits. When they say they're back, call pause_training days=0.")
    except Exception as e:  # noqa: BLE001
        logger.warning("TRAINING_PAUSE_CONTEXT_FAILED user=%s err=%s", user.id, e)
    p = get_split_pointer(user.id)
    if p:
        parts.append(
            f"## SPLIT POINTER\nlast completed: {day_label(p['day'])} ({p['source']}). "
            f"Derive today's likely day from this and the split; if the source is "
            f"'inferred', hedge (ask/confirm) rather than assert."
        )
    # 4a. Their own routine (custom_templates) if they've given one — so the coach never
    # re-asks and can name the real exercises — else the no-routine state, so a "send my
    # push day" gets a captured routine instead of a generic default silently passed off as
    # theirs (live incident user 31). Only the day cycle they've stated is defaults-only.
    try:
        from workouts.program import program_context
        pb = program_context(user)
        if pb:
            parts.append(pb)
    except Exception as e:  # noqa: BLE001
        logger.warning("PROGRAM_CONTEXT_FAILED user=%s err=%s", user.id, e)
    try:
        from workouts.routine import describe_routine
        routine_desc = describe_routine(getattr(user, "custom_templates", None))
    except Exception:  # noqa: BLE001
        routine_desc = None
    if routine_desc:
        parts.append("## THEIR ROUTINE (on their workout cards — the real exercises; don't re-ask)\n"
                     + routine_desc)
    elif not _lifts(user):
        pass    # a lifting program is not what they came for (what_they_train.py): no routine is missing
    elif config.ROUTINE_CAPTURE_OFFER_ENABLED and config.START_WORKOUT_TOOL_ENABLED:
        from workouts.start import is_novice as _is_novice
        if _is_novice(user):
            # A beginner is following YOU. Founder 2026-10-18: "we're the experts here so we
            # should be guiding him" — never ask what they run, prescribe and explain.
            parts.append("## THEIR ROUTINE\nnone — they're a BEGINNER following you. The workout card IS the "
                         "program you prescribe (the PROGRAM block when present; else the day's starter "
                         "exercises). NEVER ask what they run / what they'd like the plan to be — they have "
                         "nothing to give you. When a card goes out, say WHY it's built that way and the one "
                         "thing to focus on; questions to them are about pain, equipment, or time only.")
        else:
            parts.append("## THEIR ROUTINE\nnone on file — their workout cards fall back to GENERIC default "
                         "exercises for each day. When they ask for a card / start a session, tell them it's "
                         "starting defaults and offer to save what they actually run (save_routine with "
                         "routine_text). Don't pass a default day off as their real routine.")
    # 4a-i. Even with NO saved routine, their PAST sessions and every set ARE logged and
    # can be reconstructed — so the coach never confabulates "I don't have your old card's
    # exercises" (live incident user 31: 8 completed push sessions on record, coach said
    # the data was gone). Cheap DISTINCT of the day keys they've actually finished; fail-open.
    if config.START_WORKOUT_TOOL_ENABLED:
        try:
            from workouts.session_ops import completed_template_keys
            from workouts.templates import day_label as _day_label
            _done_keys = completed_template_keys(user.id)
        except Exception:  # noqa: BLE001 — a context note must never break the turn
            _done_keys = []
        if _done_keys:
            _labels = ", ".join(_day_label(k) for k in _done_keys[:8])
            parts.append(
                "## PRIOR SESSIONS (their real logged workouts — reconstructable)\n"
                f"they have completed sessions logged for: {_labels}. Every set is on record. "
                "If they ask what they did on a past day, or you need their REAL exercises for a "
                "day with no saved routine, call reconstruct_routine_from_history (template_key = "
                "the day) — it reads the actual movements back. NEVER say you don't have their "
                "previous workout's exercises; you do. After showing them, offer to save it "
                "(save_routine)."
            )
    # What they've told us they lift — the first card's numbers come from this. When
    # nothing is on file the card is estimated from their stats; a stated weight in
    # conversation ("i bench 135") belongs in set_lift_anchors, not remember.
    try:
        from workouts.calibrate import describe_anchors
        anchors_line = describe_anchors(user)
    except Exception:  # noqa: BLE001
        anchors_line = None
    if anchors_line:
        parts.append(f"## LIFTS THEY'VE STATED\n{anchors_line} — a new number they say replaces it (set_lift_anchors).")
    elif config.START_WORKOUT_TOOL_ENABLED and (user.equipment or "").strip().lower() not in ("bodyweight", "none", "no_equipment"):
        parts.append("## LIFTS THEY'VE STATED\nnone yet — if they mention what they bench / squat / "
                     "deadlift / press ('i bench 135'), set_lift_anchors so their card starts there.")
    # Whether the card has ever rendered on their phone (= the iMessage extension is
    # installed). Drives the honest answer to "what is this" / "it won't open".
    try:
        from workouts.card_setup import context_line as _card_line
        card_line = _card_line(user)
    except Exception:  # noqa: BLE001
        card_line = None
    if card_line:
        parts.append(card_line)
    # A first-card question is waiting on their answer and the card will go out by itself (FIRST_CARD_ALONE_ENABLED):
    # the answer is the coach's to read, so it is told what was asked and what sends the card.
    try:
        from workouts.card_setup import pending_ask_line as _pending_ask_line
        pending_ask = _pending_ask_line(user)
    except Exception:  # noqa: BLE001
        pending_ask = None
    if pending_ask:
        parts.append(pending_ask)
    # Mid-workout right now (founder, 2026-10-19): coach the session, never the clock.
    try:
        from workouts.session_ops import session_in_progress
        from timefmt import pinned_now as _pinned_now    # the context clock, when one is pinned (timefmt.pinned_clock)
        _pin = _pinned_now()
        if not config.HEARTBEAT_SESSION_GUARD_ENABLED:
            _sip = None
        else:
            _sip = session_in_progress(user.id, now=_pin.replace(tzinfo=None)) if _pin else session_in_progress(user.id)
    except Exception:  # noqa: BLE001
        _sip = None
    if _sip:
        parts.append(f"## SESSION IN PROGRESS\nthey are mid-workout RIGHT NOW (card #{_sip[0]} open, last activity "
                     f"{_sip[1]} min ago). Coach the session: sets, form, the next lift. Whatever the clock says, no "
                     "'go to sleep' / 'it's late' / bedtime talk and no food plan — they got here late, it happens; "
                     "the session is the plan. The summary and review come when they close the card; sleep talk, "
                     "if any, comes after that.")
        parts.append("When they tell you in their own words that they are finished ('ok that's me done for today', a list "
                     "of what they did ending in 'done'), log anything they reported first, then call "
                     "reset_workout_session: it finalizes the session, keeps every logged set and sends the summary. "
                     "A session left open holds up everything after it.")
        # Plain texts: the workout went out as one text per exercise. Production 2026-12-07 (user 110, on SMS):
        # "use 20 even though the card says 15. Change the number on the card when you tap the set."
        try:
            from sms import _resolve_channel as _chan
            if _chan(user.id) != "imessage":
                parts.append("They are on plain texts, so this workout is in the thread as one text per exercise. There "
                             "is NO card and nothing to tap: never say 'the card', 'tap', or 'change it on the card'. "
                             "When they tell you a different weight, a swap or what they did, log it and name the next "
                             "exercise with its numbers.")
        except Exception:  # noqa: BLE001
            pass

    # A parked card (workouts/park.py): the coach must not re-call the start tool off a
    # mention or claim the card is 'ready'.
    try:
        from workouts.park import context_line as _parked_line
        _parked = _parked_line(user)
    except Exception:  # noqa: BLE001
        _parked = None
    if _parked:
        parts.append(_parked)

    # Someone on SMS who may have an iPhone (sms_thread_block): the coach is given what is known and decides.
    try:
        _sms_block = sms_thread_block(user)
    except Exception:  # noqa: BLE001
        _sms_block = None
    if _sms_block:
        parts.append(_sms_block)

    # 4a-ii. A one-time form-demo link for a movement on their card they haven't been
    # shown yet (exercise_demos.py). Resolver is PURE (no DB write); we mark seen in a
    # background thread ONLY for the demo we actually inject, so it never repeats. Flag-
    # gated + fail-open: off flag or any error injects nothing and never breaks the turn.
    if config.EXERCISE_DEMOS_ENABLED:
        try:
            from exercise_demos import unseen_demos_for, mark_demos_seen, _resolve
            names = []
            for _day_exs in (getattr(user, "custom_templates", None) or {}).values():
                if isinstance(_day_exs, list):
                    for _ex in _day_exs:
                        if isinstance(_ex, dict):
                            # label first so the human-readable name is what we show if it
                            # resolves; slug/name are fallbacks (unseen_demos_for dedups by
                            # the resolved canonical key, so the first form to resolve wins).
                            for _k in ("label", "slug", "name"):
                                if _ex.get(_k):
                                    names.append(str(_ex[_k]))
            demos = unseen_demos_for(user, names, limit=1)
            if demos:
                _lines = "\n".join(f"{ex}: {url}" for ex, url in demos.items())
                parts.append(
                    "## FORM DEMO (share naturally if it fits — one time only)\n"
                    f"{_lines}\n"
                    "Drop this link in your own voice ONLY when it fits — programming this "
                    "movement, sending/discussing the card, or if they ask how to do it. "
                    "Don't force it, don't list it robotically, and offer it just this once."
                )
                _keys = [k for k in (_resolve(ex) for ex in demos) if k]
                # At the turn's gate when this turn can still be thrown away (turn_gate.py).
                import turn_gate
                turn_gate.defer(lambda _uid=user.id, _k=_keys: mark_demos_seen(_uid, _k))
        except Exception as e:  # noqa: BLE001 — a form-demo hint must never break a turn
            logger.warning("EXERCISE_DEMOS_CONTEXT_FAILED user=%s err=%s", user.id, e)

    # 4b. The in-progress session's REAL type + start + logged-set count. Kills the
    # confabulation where the coach called the pull session it had just created "a push
    # session from earlier" — it never saw the active session's actual template_key.
    if config.ACTIVE_SESSION_CONTEXT_ENABLED:
        try:
            from workouts.session_ops import active_session_brief
            brief = active_session_brief(user)
        except Exception:  # noqa: BLE001 — never let this block break the turn
            brief = None
        if brief:
            parts.append(brief)
        # 4c. And the session that JUST closed (how + what was logged), so "why did my
        # workout stop" gets the real answer (she tapped Finish) instead of a guess.
        try:
            from workouts.session_ops import recent_close_brief
            closed = recent_close_brief(user)
        except Exception:  # noqa: BLE001 — never let this block break the turn
            closed = None
        if closed:
            parts.append(closed)

    # 5. Coaching summary + delivered points.
    if (user.coaching_summary or "").strip():
        parts.append(f"## COACHING SUMMARY\n{user.coaching_summary.strip()}")
    if (user.delivered_coaching_points or "").strip():
        parts.append("## ALREADY TOLD THEM (they have heard each of these from you, on the date shown)\n"
                     "When one of these comes up again, do not explain it again. Act on it and, at most, point back "
                     "in a few words ('same as yesterday, not adding it back'). Explaining something twice reads as "
                     "not listening.\n"
                     + user.delivered_coaching_points.strip())

    # 5b. Recent episodic notes (Phase 5) — non-fitness life context worth following
    # up on. The heartbeat's raw material ("how'd the midterm go"); the reactive loop
    # sees it too. Flag-gated; distinct ground from the coaching summary above.
    if config.EPISODIC_ENABLED:
        from episodic import recent_episodic
        notes = recent_episodic(user.id)
        if notes:
            nl = "\n".join(f"- {_d(n.occurred_on)}: {n.text}" for n in notes)
            parts.append(f"## RECENT LIFE CONTEXT (personal — follow up naturally)\n{nl}")

    # 5c. Connected integrations — the one-line status, NEVER a token. Lets the
    # coach know what it can see (calendar, strava) and mention a disconnect once.
    if (config.GCAL_ENABLED or config.STRAVA_READ_ENABLED or config.BCOURSES_ENABLED
            or config.CANVAS_ENABLED or config.GOOGLE_HEALTH_ENABLED):
        try:
            from integrations.base import status_line
            from connect_offers import context_line as _google_account_line, integrations_block
            # Every enabled provider, connected OR NOT — and the block is the only truth.
            # Live 2026-10-02 (founder, mid demo): the coaching summary said "Connected
            # feeds: Google Calendar…" while the row had been removed; the block listed
            # only what WAS connected, so the model trusted the summary, said "yeah i can
            # see it", and argued when corrected. Absence has to be stated, not implied.
            parts.append(integrations_block(user, status_line(user.id), _google_account_line(user)))
        except Exception:
            logger.exception("INTEGRATIONS_STATUS_FAILED user=%s", user.id)

    # 6. Recent conversation window (reuse the watermark boundary — no overlap with summary).
    watermark = user.last_compressed_message_id or 0
    _answering = sorted({int(i) for i in (answering or ()) if i is not None})
    _window = session.query(Message).filter(Message.user_id == user.id, Message.id > watermark)
    if _answering:
        # Left out before the limit, so the window starts at the same message however many texts the turn has.
        _window = _window.filter(Message.id.notin_(_answering))
    msgs = (_window.order_by(Message.created_at.desc())
            .limit(config.CONVERSATION_HISTORY_LIMIT)
            .all())
    msgs.reverse()
    if msgs:
        from reply_target import notes as _reply_notes
        from tapbacks import is_event_id as _is_event_id
        import photo_notes as _photo_notes
        answers = _reply_notes(session, user.id, msgs)
        # Which part sent a text the coach started, and when (went_out.py): "Coach (recap, Mon Dec 29 9:06pm): …".
        # A reply, and a text typed by hand, stay "Coach:". The time is when it went, never "x ago", so the line is
        # the same on every turn.
        import went_out as _went_out
        _who_sent = _went_out.labels_on(user)

        def _line(m):
            if m.direction == "out":
                _label = _went_out.label(m, user) if _who_sent else ""
                return f"Coach{_label}{f' [they reacted {m.tapback}]' if m.tapback else ''}: {m.body}"
            # Their iMessages carry a ref the react/reply tools can target.
            tag = f" [m{m.id}]" if (m.channel == "imessage" and m.provider_sid and not _is_event_id(m.provider_sid)) else ""
            return f"{user.name}{tag}{answers.get(m.id, '')}: {_photo_notes.shown(m.body, m.image_note)}"
        window = "\n".join(_line(m) for m in msgs)
        parts.append(f"## RECENT CONVERSATION\n{window}")

    # 6a. Which of those texts are settled, and a number that was set on purpose (hand_texts.py). A text typed on the
    # admin page reads 'Coach:' above like any other; without this the coach took two of them back in one evening.
    try:
        import hand_texts as _hand_texts
        _ht = _hand_texts.block(user, session)
        if _ht:
            parts.append(_ht)
    except Exception as e:  # noqa: BLE001 — never break a turn over this
        logger.warning("HAND_TEXTS_CONTEXT_FAILED user=%s err=%s", user.id, e)

    # 7. Today's logged meals (ACTIVE only) — with short IDs + macros. This is the
    # "read" for read-before-write: the model sees what's already logged and decides
    # log vs skip vs a legitimate second serving, instead of a deterministic dedup
    # silently dropping real calories. It also lets the model reference/correct an
    # entry by id via manage_log.
    _start, _end = local_day_bounds(user)   # ONE shared local-day window (timefmt)
    meals = (active(session, Meal, user_id=user.id)
             .filter(Meal.eaten_at >= _start, Meal.eaten_at < _end)
             .order_by(Meal.eaten_at).all())
    if meals:
        # Provenance markers: a guessed portion is the row a correction lands on; an
        # app-sourced row is printed truth a screenshot re-send edits, never re-adds.
        def _prov(m):
            if m.source == "app":
                return " (from their app)"
            import meal_parts as _mp
            return (" (portion guessed)" if m.confidence == "low" else "") + _mp.context_note(m)
        ml = "\n".join(
            f"[id {m.id}] {_t(m.eaten_at)} {m.description} — {m.calories or 0}cal/{m.protein_g or 0}g protein{_prov(m)}"
            for m in meals)
        parts.append("## TODAY'S LOGGED MEALS (already recorded — reference by id; do not "
                     "double-log the same serving; a genuine second serving is fine)\n" + ml)

    # Code-computed totals — the model must NOT re-add these (LLM arithmetic drifts).
    # Authoritative source: the SUM over the already-fetched active meals (soft-delete
    # filtered via active(), local-day windowed). ALWAYS rendered — even at 0 — so the
    # first meal of a new day reads against 0, and the model never falls back to a stale
    # running total from earlier in the thread (the live 2026-09-17/18 bug: yesterday's
    # total, still in RECENT CONVERSATION, got carried across midnight). Denormalized
    # user.calories_today counters exist for legacy use but deliberately do NOT reach here.
    tot_cal = sum(m.calories or 0 for m in meals)
    tot_pro = sum(m.protein_g or 0 for m in meals)
    tot_carb = sum(m.carbs_g or 0 for m in meals)
    tot_fat = sum(m.fat_g or 0 for m in meals)
    lines = [f"calories: {tot_cal} | protein: {tot_pro}g | carbs: {tot_carb}g | fat: {tot_fat}g"]
    try:
        import goals as _goals_focus
        _food_in_focus = _goals_focus.food_now(user)
    except Exception:  # noqa: BLE001
        _food_in_focus = True
    try:
        import day_one as _day_one
        if _day_one.is_open(user):
            _day_one.settle(user, session)        # have the numbers been said since? then targets read as usual
        _watching = _day_one.is_open(user)
    except Exception:  # noqa: BLE001
        _watching = False
    if _watching and _food_in_focus:
        # Day one is for watching (day_one.py): the running total, and no target beside it yet.
        lines.append("their numbers have not been shared yet (the block right below says where that stands): give "
                     "the running total when you log, nothing about what is left")
        _food_in_focus = False
    elif not _food_in_focus:
        # They asked for food to be left out (coaching_scope.py): the totals are here so a log can be confirmed,
        # and nothing about targets or what is left is.
        lines.append("they asked you to leave food out: these are only so you can confirm a log. No targets, "
                     "nothing about what is left or short, no ask for what they ate")
    if getattr(config, "EATING_DAY_FACT_ENABLED", False) and _food_in_focus and (user.calorie_target or user.protein_target):
        # Their targets as facts, and where they are in their own eating day (week_review.eating_day). No
        # code-computed "remaining": live 2026-12-15/16 (user 108) "33g short" at 8:22pm and "300 over" at 3am.
        _tg = " and ".join(x for x in ((f"{int(user.calorie_target):,} cal" if user.calorie_target else ""),
                                        (f"{int(user.protein_target)}g protein" if user.protein_target else "")) if x)
        lines.append(f"their targets: {_tg} a day")
        try:
            import week_review as _wr_day
            _ed = _wr_day.eating_day_line(user, session)
            if _ed:
                lines.append(_ed)
        except Exception as _e:  # noqa: BLE001
            logger.warning("EATING_DAY_LINE_FAILED user=%s err=%s", user.id, _e)
    else:
        if user.calorie_target and _food_in_focus:
            lines.append(f"calories remaining vs target: {user.calorie_target - tot_cal} "
                         f"({tot_cal}/{user.calorie_target})")
        if user.protein_target and _food_in_focus:
            lines.append(f"protein remaining vs target: {user.protein_target - tot_pro}g "
                         f"({tot_pro}/{user.protein_target}g)")
    if getattr(user, "reported_intake", None):
        lines.append(f"they said they eat about {user.reported_intake} cal a day"
                     + (f" / {user.reported_protein_intake}g protein" if getattr(user, "reported_protein_intake", None) else "")
                     + "; the target started within 20% of that and steps up off the scale — never call it low, "
                     "it's the feasible first step")
    try:
        import intake_from_logs
        _seen = intake_from_logs.fact_line(user, session)
        if _seen:
            lines.append(_seen)
    except Exception as _e:  # noqa: BLE001 — a fact must never break the context
        logger.warning("INTAKE_FROM_LOGS_LINE_FAILED user=%s err=%s", user.id, _e)
    from timefmt import describe_day_reset
    reset_txt = describe_day_reset(user)
    parts.append(
        "## TODAY'S TOTALS (authoritative — the ONLY source for today's running total; "
        f"it resets to 0 at {reset_txt})\n" + "\n".join(lines) +
        "\nWhen you state the day's total, use THESE numbers as they are — read them here, "
        "don't recompute or add meals up yourself, and don't carry forward a total from "
        "earlier in the thread (it may be a previous day). Just after you log or edit a meal "
        "THIS turn, the tool result gives you the updated day total — use that number "
        "instead, since this block was built before the change. State the number plainly, as "
        "your own knowledge; NEVER say \"quote from context\", \"per the totals\", or "
        "otherwise announce that you're reading it — that narration is a bug, not a reply.")

    # 7a0. Day one is for watching: their numbers have not been shared yet (day_one.py).
    try:
        import day_one as _day_one_block
        _d1 = _day_one_block.context_block(user, session)
        if _d1:
            parts.append(_d1)
    except Exception as _e:  # noqa: BLE001 — a fact must never break the context
        logger.warning("DAY_ONE_BLOCK_FAILED user=%s err=%s", user.id, _e)

    # 7a0b. Their goal weight, its date and the pace agreed with them: what the date needs, what each pace means,
    # and, once a pace is agreed, the days that missed the number (pace.py; PACE_WITH_PERSON_ENABLED).
    try:
        import pace as _pace_block
        _pb = _pace_block.context_block(user, session)
        if _pb:
            parts.append(_pb)
    except Exception as _e:  # noqa: BLE001 — a fact must never break the context
        logger.warning("PACE_BLOCK_FAILED user=%s err=%s", user.id, _e)

    # 7a1. The plan beside what they actually eat, their floors, and what to do when the two stay apart
    # (off_plan.py). Right under the totals, because the totals are what drove "you're 63g short" every day.
    try:
        import off_plan
        _off_plan = off_plan.context_block(user, session)
        if _off_plan:
            parts.append(_off_plan)
    except Exception as _e:  # noqa: BLE001 — a fact must never break the context
        logger.warning("OFF_PLAN_BLOCK_FAILED user=%s err=%s", user.id, _e)

    # 7a1b. The last 7 days side by side, and how much the coach actually knows (week_review.py).
    try:
        import week_review
        _wr = week_review.context_block(user, session)
        if _wr:
            parts.append(_wr)
    except Exception as _e:  # noqa: BLE001 — a fact must never break the context
        logger.warning("WEEK_REVIEW_BLOCK_FAILED user=%s err=%s", user.id, _e)

    # 7a2. Late-hour / near-sleep priority flip (LATE_HOUR_SLEEP_FIRST). Live 2026-09-28
    # ~4am: with an unmet protein target the coach kept pushing "eat some actual protein"
    # toward the daily number at 4am. The reasoning to say "go to sleep, protein can wait"
    # existed (the coach agreed when asked) but wasn't applied PROACTIVELY. In the user's
    # small hours this compact signal flips the priority: nudge SLEEP, frame remaining
    # macros as a tomorrow thing, don't push a big meal. Advisory only — logging still
    # works (never refuse a log) and a direct food/macro question is still answered
    # honestly. Placed right after TODAY'S TOTALS so it reframes the "protein remaining"
    # line that would otherwise drive the 4am harping.
    if _is_late_hour(user, session=session):
        unmet = ""
        if user.protein_target and (user.protein_target - tot_pro) > 0:
            unmet = (f" They're ~{user.protein_target - tot_pro}g of protein short of "
                     f"today's target — that's fine, it resets at {reset_txt.split(' (')[0]}.")
        parts.append(
            "## LATE / PAST SLEEP WINDOW — PRIORITIZE SLEEP OVER MACRO-COMPLETION\n"
            "It's the small hours for them (past their sleep pattern)." + unmet +
            " Do NOT harp on unmet macros or push more food / a big meal at this hour — "
            "protein can wait till tomorrow. The nudge here is SLEEP, not eating. If they "
            "report food, still LOG it normally (never refuse a log); just change the "
            "nudging PRIORITY. If they explicitly ask about food or their macros, answer "
            "honestly and plainly — don't proactively push them to eat to hit a target now.")

    # 7b. YESTERDAY's meals — ids for corrections, never for today's math. Live
    # 2026-09-19: the muffin she disputed was yesterday's row; with only today's ids in
    # context the coach re-estimated it out loud and had nothing to edit. A past day is
    # reference-only: its total is stated so it can't be re-summed into today.
    from datetime import timedelta as _td
    _ystart = _start - _td(days=1)
    ymeals = (active(session, Meal, user_id=user.id)
              .filter(Meal.eaten_at >= _ystart, Meal.eaten_at < _start)
              .order_by(Meal.eaten_at).all())
    if ymeals:
        yl = "\n".join(f"[id {m.id}] {m.description} — {m.calories or 0}cal/{m.protein_g or 0}g protein"
                       for m in ymeals)
        ycal = sum(m.calories or 0 for m in ymeals)
        ypro = sum(m.protein_g or 0 for m in ymeals)
        parts.append("## YESTERDAY'S LOGGED MEALS (a PAST day — reference only; its total was "
                     f"{ycal}cal/{ypro}g; NEVER add any of these into today's total; if a "
                     "re-estimate changes one, edit it by id with manage_log before you quote "
                     "the new number)\n" + yl)

    # 8. Recent training log (active only).
    workouts = (active(session, Workout, user_id=user.id)
                .order_by(Workout.date.desc()).limit(5).all())
    if workouts:
        wl = "\n".join(f"[id {w.id}] {_d(w.date)} · {_workout_contents(w)}" for w in workouts)
        parts.append(f"## RECENT WORKOUTS (what each row holds, as you logged it)\n{wl}")

    # 7c. Logger bridge — a coexisting user's empty day is not an unlogged day
    # (food_logger.context_block; everything in it is code-computed).
    try:
        from food_logger import context_block as _fl_block
        _flb = _fl_block(user, session)
        if _flb:
            parts.append(_flb)
    except Exception as e:  # noqa: BLE001
        logger.warning("FOOD_LOGGER_CONTEXT_FAILED user=%s err=%s", user.id, e)

    # 7d. Reminders code WILL send / sent today (reminders.context_block — the same
    # block the heartbeat sees). Live 2026-09-23: without it the loop had no idea
    # Alex's tue/thu run ping existed and planned to "set the standing reminder" again.
    try:
        from reminders import context_block as _rem_block
        _rb = _rem_block(user, session)
        if _rb:
            import ping_control as _pc
            if _pc.enabled():
                _rb += ("\nThese are yours to adjust: update_reminder moves or skips the NEXT one (`once`) or changes a "
                        "standing time. When one will land at a bad moment today, move or skip that one occurrence.")
            parts.append(_rb)
    except Exception as e:  # noqa: BLE001
        logger.warning("REMINDER_CONTEXT_FAILED user=%s err=%s", user.id, e)
    try:
        import ping_control as _pc
        _hb = _pc.context_block(user)
        if _hb:
            parts.append(_hb)
    except Exception as e:  # noqa: BLE001
        logger.warning("TEXTS_HOLD_CONTEXT_FAILED user=%s err=%s", user.id, e)

    # 7e. First text back after a long gap — their 👍 is a door, not an ack (founder 2026-11-04;
    # live u33). Code-dated because the model cannot date the transcript's previous message.
    try:
        _re_cue = _reengagement_cue(user, session)
        if _re_cue:
            parts.append(_re_cue)
    except Exception as e:  # noqa: BLE001
        logger.warning("REENGAGE_CUE_FAILED user=%s err=%s", user.id, e)

    # 8. Known gaps + follow-up permission.
    gaps = _known_gaps(user)
    if gaps:
        parts.append(
            "## KNOWN GAPS\nYou don't currently know: " + "; ".join(gaps) +
            ". If one matters to this reply, you may ask at most ONE follow-up."
        )

    # 9. Their profile page — a fact the code knows, so the coach never has to
    # "remember" it. Live 2026-09-11: "can you send me that link again to my
    # profile" → "i don't have a profile link to send you tbh" — the kickoff that
    # sent it had rolled to the edge of the history window. This is the ONE link
    # the coach may always send.
    if getattr(user, "phone", None):
        # profile_page.profile_url(user) is the single link builder (PR #34: a signed
        # token, the phone number never in the URL) — the same one the kickoff sends.
        from profile_page import profile_url as _profile_url
        if config.PROFILE_CARD_ENABLED and getattr(config, "PLAIN_FACTS_ENABLED", False):
            parts.append("## THEIR PROFILE PAGE\n"
                         "They have their own profile/settings page: everything you have on them. "
                         "send_profile_link sends it: with the extension it opens right inside this thread, "
                         "otherwise it arrives as a link.")
        elif config.PROFILE_CARD_ENABLED:
            # The tool sends it (a card that opens in the thread when they have the extension,
            # else the link), so the URL isn't handed over to paste (2026-12-16).
            parts.append("## THEIR PROFILE PAGE\n"
                         "They have their own profile/settings page: everything you have on them. When "
                         "they ask for their profile, their link, want to open it (even 'in this thread') "
                         "or double-check what you have on them, call send_profile_link. Never say you "
                         "don't have it or can't open it; never paste a link yourself.")
        else:
            _link = _profile_url(user)
            parts.append("## THEIR PROFILE PAGE\n"
                         f"{_link}\n"
                         "This is their own profile/settings page. When they ask for their profile, "
                         "their link, or want to double-check what you have on them, send this URL "
                         "(the one link you may always send). Never say you don't have it.")

    # Series §1.5: what they have at home (receipts / text), so dinner suggestions
    # prefer it. Flag-gated inside pantry_context.
    if (getattr(user, "onboarding_step", 0) or 0) >= 3:
        try:
            from receipts import pantry_context
            _pc = pantry_context(user.id)
            if _pc:
                parts.append(_pc)
        except Exception as e:  # noqa: BLE001
            logger.warning("PANTRY_CONTEXT_FAILED user=%s err=%s", user.id, e)

    # Adaptive targets: the weight trend, and today's cycle result if there is one.
    if (getattr(user, "onboarding_step", 0) or 0) >= 3:
        try:
            from adaptive_targets import weight_context, todays_adjustment_context
            for _blk in (weight_context(user, session), todays_adjustment_context(user, session)):
                if _blk:
                    parts.append(_blk)
        except Exception as e:  # noqa: BLE001
            logger.warning("ADAPTIVE_CONTEXT_FAILED user=%s err=%s", user.id, e)

    # Wearable (Part 2a): last night / steps / HR vs baseline from a connected Fitbit /
    # Pixel Watch (Google Health API).
    # Next to WEIGHT on purpose — same "act on it, don't recite it" contract. The
    # heartbeat wraps this builder, so its ticks see the block too.
    if config.GOOGLE_HEALTH_ENABLED and (getattr(user, "onboarding_step", 0) or 0) >= 3:
        try:
            from integrations.google_health_sync import wearable_context
            _wb = wearable_context(user, session)
            if _wb:
                parts.append(_wb)
        except Exception as e:  # noqa: BLE001
            logger.warning("WEARABLE_CONTEXT_FAILED user=%s err=%s", user.id, e)

    # Recent-activity awareness (advisory): today's measured steps/active minutes so the
    # coach acknowledges real movement and doesn't imply they've been sedentary or over-
    # push exercise. Flag-gated + fail-open (inert with no wearable / no today row).
    if config.WEARABLE_ACTIVITY_CONTEXT_ENABLED and (getattr(user, "onboarding_step", 0) or 0) >= 3:
        try:
            from wearable_read import activity_context
            _act = activity_context(user, session)
            if _act:
                parts.append(_act)
        except Exception as e:  # noqa: BLE001 — never break a turn over an advisory hint
            logger.warning("WEARABLE_ACTIVITY_CONTEXT_FAILED user=%s err=%s", user.id, e)

    # WHAT YOU CAN DO (capability_index.py): every capability by group, with this person's status where it
    # is not "ready". On every path that builds from here.
    try:
        import capability_index as _capability_index
        _ci = _capability_index.block(user, session)
        if _ci:
            parts.append(_ci)
    except Exception as e:  # noqa: BLE001 — never break a turn over the index
        logger.warning("CAPABILITY_INDEX_CONTEXT_FAILED user=%s err=%s", user.id, e)

    # Contextual reveals: capabilities they haven't touched yet (capabilities.py).
    # Post-onboarding only; the voice rule limits it to one clause when it fits.
    if (getattr(user, "onboarding_step", 0) or 0) >= 3:
        try:
            from capabilities import unused_context
            _uc = unused_context(user, session)
            if _uc:
                parts.append(_uc)
        except Exception as e:  # noqa: BLE001 — never break a turn over a hint
            logger.warning("UNUSED_CAPABILITIES_CONTEXT_FAILED user=%s err=%s", user.id, e)

    # Anti-nagging: which standing nudges the coach has ALREADY raised today. Every
    # proactive path (reactive replies AND the heartbeat) writes an outbound Message
    # row, so scanning recent outbound catches them all in one place. Live 2026-09-28
    # (user 31): the coach re-derived "eat some protein" ~5× in a day with no memory it
    # had said it. Surfacing the already-raised topics lets it vary the angle or let a
    # gap rest instead of restating the same line. Flag-gated + fail-open inside; also
    # reaches the heartbeat, whose _proactive_context begins with build_loop_context.
    # Deferred tasks in flight (agent_tasks.py) — so the coach doesn't re-promise or
    # pre-empt what code is already doing. Flag-gated, fail-open.
    if config.TASKS_ENABLED:
        try:
            from agent_tasks import context_block as _tasks_block
            _tb = _tasks_block(user, session)
            if _tb:
                parts.append(_tb)
        except Exception as e:  # noqa: BLE001
            logger.warning("TASKS_CONTEXT_FAILED user=%s err=%s", user.id, e)

    if config.NUDGE_REPETITION_GUARD_ENABLED:
        try:
            from nudge_guard import nudge_guard_block
            _ng = nudge_guard_block(user, session)
            if _ng:
                parts.append(_ng)
        except Exception as e:  # noqa: BLE001 — never break a turn over a hint
            logger.warning("NUDGE_GUARD_CONTEXT_FAILED user=%s err=%s", user.id, e)

    if _local:
        parts.append(f"## NOW\n{now_anchor(user)}")
    else:
        now = datetime.now(timezone.utc)
        parts.append(f"## NOW\n{now:%A %Y-%m-%d %H:%M}Z (resolve times against the user's "
                     f"timezone: {user.user_timezone or 'America/Los_Angeles'})")

    # EVENING FOR THEM, NOT LATE — rides with the clock line: 9pm → their (after-midnight)
    # bed hour, so 10:56pm isn't read as bedtime for a 3am sleeper. Its hours are disjoint
    # from the LATE / PAST SLEEP WINDOW block above (that one starts AT their bed hour).
    _ev = _evening_not_late_block(user, session)
    if _ev:
        parts.append(_ev)
    # UP SINCE — the daytime mirror: today's wake is known, so last night's "go sleep" is stale.
    _up = _up_since_block(user, session)
    if _up:
        parts.append(_up)

    # Re-engaged mid-setup user in the food-first window (onboarding_reengage.py): log the
    # meal, say the numbers, no setup questions — code asks the next one after the meal.
    if (getattr(user, "onboarding_step", 0) or 0) < 3:
        # Intake in the loop (intake.py): this turn IS the setup conversation — the SETUP
        # block carries what's known / still unknown, the one-question rule and the mode.
        # The food-first and meal blocks below say "no setup questions"; on an intake turn
        # they don't apply (the meal is logged AND the question asked, in one reply).
        try:
            import intake as _intake
            _ib = _intake.context_block(user) if _intake.is_turn(user.id) else None
        except Exception:  # noqa: BLE001
            _ib = None
        if _ib:
            parts.append(_ib)
            return "\n\n".join(parts)
        try:
            from onboarding_reengage import context_block as _reengage_block
            _rb = _reengage_block(user, session)
        except Exception:  # noqa: BLE001
            _rb = None
        if _rb:
            parts.append(_rb)
        # A meal / photo mid-setup (onboarding_meals.py): log it as normal, no targets, no
        # setup questions — code asks the next one after the line.
        try:
            from onboarding_meals import context_block as _meal_block
            _mb = _meal_block(user)
        except Exception:  # noqa: BLE001
            _mb = None
        if _mb:
            parts.append(_mb)

    return "\n\n".join(parts)


# Returned when the loop can't produce a clean reply but the turn's tool writes have
# already persisted — a neutral ack beats raising into legacy (which would re-answer and
# ignore the work done) or asking to resend (which would re-log). Rare with the raised cap.
_LOOP_DEGRADE_REPLY = "Got it."


def _join_text(content) -> str:
    """The reply is EVERY text block in the response, concatenated in order — not just
    the first. A single Sonnet 5 response interleaves blocks: thinking, then text, then
    (for inline server-side web_search) server_tool_use + web_search_tool_result, then
    MORE text; citations likewise split the answer across multiple text blocks. Taking
    only the first text block sent a lead-in ("from what I can find:") and silently
    dropped the substance that came after the tool result (burn-in finding). Non-text
    blocks (thinking / tool_use / server_tool_use / *_tool_result) contribute nothing."""
    return "".join(
        b.text for b in content
        if getattr(b, "type", None) == "text" and getattr(b, "text", None)
    ).strip()


# A schedule question, asked outright. Pre-building the rundown for these (below) is what
# makes "send me my week" complete every time — the tool stays for everything else.
_WEEK_ASK_RE = re.compile(
    r"\b(?:my|this|next|the|ur|your)\s+week\b"
    r"|\brest\s+of\s+(?:the|my|this)\s+week\b"
    r"|\bweek\s+look\b"
    r"|\bwhat(?:'?s|\s+is|\s+do\s+i\s+(?:have|got))\b[^.?!\n]{0,40}\b(?:due|coming\s+up|on\s+(?:my\s+)?(?:calendar|schedule)|"
    r"tomorrow|today|tonight|(?:mon|tues?|wednes|thurs?|fri|satur|sun)(?:day)?)\b"
    r"|\bwhat(?:'?s|\s+is)\s+(?:on\s+)?(?:the\s+)?schedule\b"
    r"|\banything\s+due\b|\bwhat'?s\s+due\b",
    re.I)


# An academic task they mention (quiz, readings, hw, pset…) — the thing the coach tends to
# pin to the wrong course when none is named.
_ACADEMIC_TASK_RE = re.compile(
    r"\b(quiz(?:zes)?|exam|midterm|final|readings?|homework|hw\d*|pset\d*|problem\s*set|essay|paper|"
    r"lab\s*report|project|warm-?ups?|assignment|study(?:ing)?|review\s+session)\b", re.I)
# A course named outright: "cs70", "data c104", "engin 183", "61c", "math 54", "ochem", "stat 20"
_COURSE_TOKEN_RE = re.compile(
    r"\b(?:[a-z]{2,8}\s?c?\d{1,3}[a-z]?\b|\d{2,3}[a-z]\b|o-?chem|physics|chem(?:istry)?|bio(?:logy)?|"
    r"calc(?:ulus)?|econ(?:omics)?|stats?\b|linear\s+algebra)", re.I)
_CLASS_KIND_RE = re.compile(r"\b(discussion|disc|section|lecture|lab|seminar|recitation)\b", re.I)
_CLASS_TITLE_RE = re.compile(r"\b(lecture|discussion|section|lab|seminar|recitation)\b", re.I)


# A deliverable they name — the thing that must not vanish from the coach's head.
_DELIVERABLE_NOUN = (r"(?:project|pset|problem\s*set|homework|hw|essay|paper|lab(?:\s*report)?|assignment|report|"
                     r"write-?up|problem\s*\d+|p\d[ab]?|\d[ab]\b|midterm|final|quiz|exam)(?:zes|es|s)?")
# An assessment they mention with no verb around it — "got a midterm thursday", "exam friday
# at 2", "the quiz friday", "finals next week". Live 2026-10-27 (user 51): "Gotta study for
# midterms / Got one Thursday and Friday and also the quiz Friday" → nothing captured (the
# plural missed the noun, and "got one thursday" has no deliverable verb), so two midterms
# never reached the calendar and the next briefing's radar. Optional course token, then the
# assessment noun; `test` stays verb-path only (too noisy alone).
_ASSESSMENT_RE = re.compile(
    r"\b(?P<what>(?:(?:my|the|a|an|this|that|one|two|\d)\s+)?"
    r"(?:(?:[a-z]{2,8}\s?c?\d{1,3}[a-z]?|o-?chem|physics|chem(?:istry)?|bio(?:logy)?|calc(?:ulus)?|econ(?:omics)?|stats?|math|cs|data)\s+)?"
    r"(?:midterm|final|exam|quiz)(?:zes|es|s)?\b"
    r"(?!\s+(?:rep|set|round|lift|push|pull|workout|form|stretch|mile|lap|sprint|week\s+of|few)s?\b)"   # 'final set', 'final rep' = gym talk
    r"[^.?!\n]{0,30})", re.I)
_DELIVERABLE_RE = re.compile(
    r"\b(?:finish|submit|turn\s+in|hand\s+in|work\s+on|get\s+(?:\w+\s+){0,3}done|haven'?t\s+(?:even\s+)?started|"
    r"start(?:ed)?\s+(?:on\s+)?|due|complete|grind\s+(?:out\s+)?|knock\s+out|wrap\s+up|study\s+for|prep\s+for)"
    r"\b[^.?!\n]{0,40}?\b(?P<what>(?:my|the|this|that|a|an)?\s*(?:[a-z0-9]+\s+){0,3}" + _DELIVERABLE_NOUN + r"\b[^.?!\n]{0,30})",
    re.I)
_DUE_WORD_RE = re.compile(r"\b(today|tonight|tmrw|tomorrow|by\s+\w+day|\w+day|this\s+week(?:end)?|by\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?|"
                          r"due\s+\w+)\b", re.I)
_STOP = {"my", "the", "this", "that", "a", "an", "for", "on", "to", "of", "and", "i", "it", "have", "got", "need"}


_DELIVERABLE_DUE_RE = re.compile(
    r"\b(?P<what>(?:my|the|this|that|a|an)?\s*(?:[a-z0-9]+\s+){0,3}" + _DELIVERABLE_NOUN + r"\b[^.?!\n]{0,30})\s+(?:is\s+|'s\s+)?due\b", re.I)


# Per-user note from the context build, read by the loop's nudge. Lives here because
# begin_turn() resets the tool-side turn state AFTER the context is built.
_DELIVERABLE_NOTES: dict[int, dict | None] = {}


def _deliverable_mention(text: str) -> str | None:
    """The deliverable phrase they named ('project 2b for 61c', 'pset 4'), or None."""
    if not text:
        return None
    m = _DELIVERABLE_RE.search(text) or _DELIVERABLE_DUE_RE.search(text) or _ASSESSMENT_RE.search(text)
    if not m:
        return None
    what = re.sub(r"\s+", " ", m.group("what")).strip(" .,")
    return what[:80] or None


def _deliverable_keywords(what: str) -> list[str]:
    toks = [t for t in re.findall(r"[a-z0-9]+", (what or "").lower()) if t not in _STOP and len(t) >= 2]
    return toks[:6]


def _deliverable_block(user, text: str, session, *, now: datetime = None) -> str | None:
    """They named a deliverable; if nothing on their calendar matches it, tell the coach to
    log_event it now (or ask the due date) — a deadline they told you about has to survive
    to tomorrow. Live 2026-10-09 (user 48): 'finish project 2b for 61c' at 2pm vanished; at
    5:49pm the coach said 'nothing left today tho right?'. Read-only, fail-open."""
    _DELIVERABLE_NOTES.pop(getattr(user, "id", None), None)
    if not config.DELIVERABLE_CAPTURE_ENABLED or not text or session is None:
        return None
    try:
        what = _deliverable_mention(text)
        if not what:
            return None
        kws = _deliverable_keywords(what)
        from models import Event, active
        from events import CALENDAR_SOURCES
        from sqlalchemy import or_
        ref = (now or _late_clock())
        ref = ref.astimezone(timezone.utc).replace(tzinfo=None) if ref.tzinfo else ref
        q = (active(session, Event, user_id=user.id)
             .filter(Event.occurred_at >= ref - timedelta(days=1), Event.occurred_at <= ref + timedelta(days=21)))
        generic = {"project", "pset", "homework", "hw", "essay", "paper", "lab", "assignment", "report", "problem", "set"}
        course_like = re.compile(r"^(?:\d{2,3}[a-z]?|[a-z]{1,2})$")     # 61c, cs, c104 — the course, not the item
        class_kind = re.compile(r"\b(lecture|discussion|section|seminar|recitation)\b", re.I)
        specific_kws = [k for k in kws if k not in generic and not course_like.match(k)]
        hits, maybes = [], []
        if kws:
            conds = [Event.title.ilike(f"%{k}%") for k in kws]
            for e in q.filter(or_(*conds)).order_by(Event.occurred_at).limit(10).all():
                t = (e.title or "").lower()
                if class_kind.search(t) and not re.search(r"\b(due|project|pset|hw|homework|essay|paper|quiz|exam|midterm|final)\b", t):
                    continue                                  # a class meeting is not the deliverable
                if any(k in t for k in specific_kws):
                    hits.append(e)                            # shares a specific token ("2b")
                elif any(k in t for k in kws if k in generic):
                    maybes.append(e)                          # only the generic noun matches
        from timefmt import resolve_tz
        tz = resolve_tz(user)

        def _line(e):
            return f"[id {e.id}] {e.title} — {e.occurred_at.replace(tzinfo=timezone.utc).astimezone(tz).strftime('%a %b %-d %-I:%M%p').lower()}"
        when_said = bool(_DUE_WORD_RE.search(text))
        if hits:
            _DELIVERABLE_NOTES[user.id] = None
            return (f"## DELIVERABLE THEY MENTIONED: \"{what}\" — it IS on their calendar: "
                    f"{'; '.join(_line(e) for e in hits[:3])}. Tie what they said to that item (don't re-log it); "
                    "use its real date.")
        if maybes:
            _DELIVERABLE_NOTES[user.id] = None
            return (f"## DELIVERABLE THEY MENTIONED: \"{what}\" — POSSIBLY this calendar item: "
                    f"{'; '.join(_line(e) for e in maybes[:3])}. Confirm it's the same thing in one short line "
                    "before you rely on its date; if it's a different one, log_event the new one (or ask when).")
        _DELIVERABLE_NOTES[user.id] = {"what": what, "when_said": when_said}
        return (
            f"## DELIVERABLE NOT ON THE CALENDAR: \"{what}\"\n"
            "Nothing matching it is on their calendar (no feed carries it). A deadline they tell you about has to "
            "survive to tomorrow — the context won't remember it for you. "
            + ("They said WHEN: call log_event NOW (description = the deliverable + course, date = the day they "
               "said; starts_at only if they gave a time), then reply. "
               if when_said else
               "They didn't say when: ask \"when's it due?\" in ONE short line (and log_event it the moment they "
               "answer). ")
            + "log_event writes YOUR radar (the briefing, the week rundown, the deadline radar) — NOT their Google "
              "Calendar. Say \"it's on my radar\" / \"logged it on my side\", never \"it's on ur calendar\" unless "
              "create_calendar_event actually ran with their yes. If they'd want it on their Google Calendar too, "
              "offer that in the same line (one tap-free yes → create_calendar_event). "
            + "Never answer a later \"anything left today?\" as if this doesn't exist (live: \"nothing left today tho "
              "right?\" → \"I literally told you earlier\")."
        )
    except Exception as e:  # noqa: BLE001 — a hint must never break a turn
        logger.warning("DELIVERABLE_BLOCK_FAILED user=%s err=%s", getattr(user, "id", "?"), e)
        return None


# "same overnight oats but with strawberries instead of blueberries" — a repeat they NAMED.
# Live 2026-10-22 (user 51): the coach estimated fresh (350cal/12g) and dropped the scoop
# of whey that all three prior logs carried (470cal/37g); match_meal_history was never
# called, and with the user's two-word name it couldn't have matched anyway (Jaccard 0.2).
# Code finds the prior by name containment and hands the model the ground truth + the
# stated change; the matcher's silence (no prior) stays silent.
_REPEAT_LEAD = r"(?:^|\b)(?:and\s+|also\s+|just\s+)?(?:eating|ate|had|having|drank|drinking|made|did|doing|got|grabbed)?\s*"
_REPEAT_MEAL_RE = re.compile(
    r"\b(?:the\s+)?(?:same|usual|regular|my\s+(?:usual|regular|normal|go[- ]to))\s+"
    r"(?!(?:as|but|with|w/|except|minus|plus|without|no|instead|again|from|this|for|and|that|i|rn|lol|always|before|yesterday|time|thing|stuff|one|here|there|lol)\b)"
    r"(?P<food>[a-z][a-z'/-]*(?:\s+[a-z][a-z'/-]*){0,4}?)"
    r"(?=\s*(?:,|\.|!|$|\b(?:but|with|w/|except|minus|plus|without|no|instead|again|as|from|this|for|and|that|i|rn|lol)\b))",
    re.I)
_REPEAT_AGAIN_RE = re.compile(
    r"(?P<food>[a-z][a-z'/-]*(?:\s+[a-z][a-z'/-]*){0,3}?)\s+(?:again|like\s+(?:last\s+time|yesterday|usual|always|before|normal))\b(?P<rest>.*)$",
    re.I)
_REPEAT_FOOD_STOP = {"thing", "stuff", "meal", "food", "breakfast", "lunch", "dinner", "snack",
                     "one", "order", "as", "time", "way", "place", "spot", "deal"}


def _repeat_meal_mention(text: str) -> tuple[str, str] | None:
    """(food name, their stated change) when the text names a repeat meal; None otherwise.
    'same overnight oats but with strawberries instead of blueberries' → ('overnight oats',
    'but with strawberries instead of blueberries'). A bare 'same thing' has no name → None."""
    t = (text or "").strip()
    if not t:
        return None
    m = _REPEAT_MEAL_RE.search(t)
    if m:
        food = m.group("food").strip()
        rest = t[m.end():].strip(" ,.!")
    else:
        m = _REPEAT_AGAIN_RE.search(t)
        if not m:
            return None
        food = re.sub(_REPEAT_LEAD, "", m.group("food").strip(), count=1, flags=re.I).strip()
        rest = (m.group("rest") or "").strip(" ,.!")
    food = re.sub(r"^(?:that|the|a|an|my|some|this|those|these)\s+", "", food, flags=re.I).strip()
    words = [w for w in re.findall(r"[a-z][a-z'/-]*", food.lower())]
    if not words or all(w in _REPEAT_FOOD_STOP for w in words):
        return None
    return food, rest


def _repeat_meal_block(user, text: str, session) -> str | None:
    """Their own prior for a meal they called a repeat — code-matched by name, with the
    change they stated — so the model starts from the ground truth instead of a fresh
    estimate. Read-only, fail-open: no phrasing or no prior → None (silent)."""
    if not getattr(config, "REPEAT_MEAL_ANCHOR_ENABLED", True) or not text:
        return None
    try:
        hit = _repeat_meal_mention(text)
        if not hit:
            return None
        food, change = hit
        from meal_history import match_repeat_meal
        matches = match_repeat_meal(user.id, food, session=session)
        if not matches:
            logger.info("REPEAT_MEAL_NO_MATCH user=%s food=%r", user.id, food[:60])
            return None
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        lines = []
        for m in matches[:2]:
            days = max(0, (now - m["last_eaten_at"]).days) if m["last_eaten_at"] else None
            when = "today" if days == 0 else (f"{days}d ago" if days is not None else "unknown")
            macros = [f"~{m['calories']}cal" if m["calories"] is not None else None,
                      f"{m['protein_g']}g protein" if m["protein_g"] is not None else None,
                      f"{m['carbs_g']}g carbs" if m["carbs_g"] is not None else None,
                      f"{m['fat_g']}g fat" if m["fat_g"] is not None else None]
            macros = [x for x in macros if x]
            lines.append(f"'{m['description']}' — logged {m['count']}x, last {when}"
                         + (", usually " + "/".join(macros) if macros else ", no macros recorded"))
        top = matches[0]
        logger.info("REPEAT_MEAL_ANCHOR user=%s food=%r change=%r match=%r n=%s cal=%s pro=%s",
                    user.id, food[:60], change[:80], (top["description"] or "")[:60],
                    top["count"], top["calories"], top["protein_g"])
        change_line = (f"Their stated change: \"{change}\".\n" if change
                       else "They stated no change.\n")
        return (
            "## REPEAT MEAL — their own history (code-matched; this is the ground truth, not a guess)\n"
            f"They said \"{food}\" is the SAME as something they've logged before. Best match"
            + ("es" if len(lines) > 1 else "") + ":\n" + "\n".join(lines) + "\n"
            + change_line +
            "Rules: start from the top prior's numbers. Everything they did NOT mention stays "
            "exactly as in the prior — the milk, the honey, the scoop of whey — never drop an "
            "ingredient because they didn't re-list it this time. Adjust ONLY for the stated "
            "change: a like-for-like swap (fruit for fruit, one bread for another) is ~0 change; "
            "a removed or added ingredient moves the numbers by that ingredient alone. If they "
            "ate it, call log_meal NOW with the adjusted numbers and a description that carries "
            "the prior's ingredients with the change applied; say you used their usual. Do not "
            "re-estimate from scratch and do not ask them to re-list what's in it."
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("REPEAT_MEAL_BLOCK_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None


def _which_class_block(user, text: str, session, *, now: datetime = None) -> str | None:
    """They named an academic task but not its course → this week's classes from the
    calendar, plus the code's own match when they pointed at a kind of class ("discussion
    today" → the one discussion on today's calendar). Tells the coach to pair the task
    with THAT, or ask — never with another course's item. None when it doesn't apply.
    Read-only, fail-open."""
    if not config.ACADEMIC_COURSE_MATCH_ENABLED or not text or session is None:
        return None
    try:
        if not _ACADEMIC_TASK_RE.search(text) or _COURSE_TOKEN_RE.search(text):
            return None
        from schedule import collect_rundown, _fmt_span, _tz, _ref_local
        from timefmt import to_local
        local = _ref_local(user, now)
        tz = _tz(user)
        day0 = local.replace(hour=0, minute=0, second=0, microsecond=0)
        lo = day0.astimezone(timezone.utc).replace(tzinfo=None)
        hi = (day0 + timedelta(days=7)).astimezone(timezone.utc).replace(tzinfo=None)
        # class-titled events, INCLUDING a section the radar also reads as a quiz day
        # ("cs70 Discussion (friday = quiz)") — it is still the class they may point at
        events = [e for e in collect_rundown(user.id, lo=lo, hi=hi, now=now, session=session)
                  if _CLASS_TITLE_RE.search(e.title or "")]
        if not events:
            return None
        today = local.date()
        kinds = {k.lower() for k in _CLASS_KIND_RE.findall(text)}
        kinds = {"discussion" if k in ("disc", "section", "recitation") else k for k in kinds}
        says_today = bool(re.search(r"\b(today|tonight|this morning|this afternoon|rn|right now)\b", text, re.I))
        match = None
        if kinds:
            cands = [e for e in events if any(k in (e.title or "").lower() or (k == "discussion" and "section" in (e.title or "").lower()) for k in kinds)]
            if says_today:
                cands = [e for e in cands if to_local(e.start, user).date() == today]
            if cands:
                match = sorted(cands, key=lambda e: e.start)[0]
        lines = []
        for e in sorted(events, key=lambda e: e.start)[:14]:
            d = to_local(e.start, user)
            lines.append(f"- {d.strftime('%a')}{' (today)' if d.date() == today else ''} {_fmt_span(user, e)} — {e.title}")
        head = "## WHICH CLASS? (they named a task but not the course)\n"
        if match:
            head += (f"Code match: they pointed at a {', '.join(sorted(kinds))}{' today' if says_today else ''} and the "
                     f"calendar has exactly that: {match.title} ({to_local(match.start, user).strftime('%a')} "
                     f"{_fmt_span(user, match)}). Treat the task as belonging to THAT course unless they say otherwise.\n")
        else:
            head += ("No course named and nothing they said pins it to one of these — ask which class in one short "
                     "line if it matters to the reply, or stay neutral.\n")
        head += ("Never pair the task with a DIFFERENT course's calendar item (live: 'weekly warmup quiz' readings "
                 "were pinned to the CS70 quiz; they were for the Data C104 discussion). Their classes this week:\n")
        return head + "\n".join(lines)
    except Exception as e:  # noqa: BLE001 — a hint must never break a turn
        logger.warning("WHICH_CLASS_BLOCK_FAILED user=%s err=%s", getattr(user, "id", "?"), e)
        return None


CONTINUATION_HDR = "## CONTINUATION — THIS TEXT LANDED WHILE UR LAST REPLY WAS BEING WRITTEN"


# "No… It's Tuesday lunch" / "not X, Y" / "that was dinner" — a continuation that CORRECTS something
# already said or logged, not the tail of the thought in flight. Live 2026-10-27 (user 77): the
# coach had said "today's breakfast was the sandwich w pepper jack, so i'll add a slice of cheese";
# his "No… It's Tuesday lunch" landed mid-turn, the continuation turn logged his lifts (the other
# message's unfinished business) and never touched the meal — eaten_at stayed 9am, no acknowledgement.
_CONTINUATION_CORRECTION_RE = re.compile(
    r"^\s*(?:no+\b|nah\b|nope\b|not\b|wrong\b|actually\b|that(?:'s| was| is)\b|it(?:'s| was)\b|i meant\b|"
    r"i said\b|u (?:got|logged|have) (?:it|that) wrong\b)", re.I)


def _continuation_block(user, combined_body: str, session) -> str | None:
    """The block for a continuation turn: what the previous replies said (they went out after
    this text was already in the thread), and the rule — [silent] when it's covered; a
    correction is acted on, never skipped. None only on error (never breaks a turn)."""
    try:
        from models import Message
        from agent_tools import REACTION_ONLY_SENTINEL
        outs = (session.query(Message)
                .filter(Message.user_id == user.id, Message.direction == "out")
                .order_by(Message.id.desc()).limit(3).all())
        prev = (outs[0].body or "").strip().replace("\n", " / ")[:300] if outs else ""
        earlier = [(o.body or "").strip().replace("\n", " / ")[:200] for o in outs[1:] if (o.body or "").strip()]
        body = (combined_body or "").strip()
        name = user.name or "they"
        correction = bool(getattr(config, "CONTINUATION_CORRECTION_HINT_ENABLED", True) and _CONTINUATION_CORRECTION_RE.search(body))
        lines = [CONTINUATION_HDR,
                 f"{name} sent this before seeing ur last reply — it's the tail of the thought u were "
                 f"already answering, NOT a fresh prompt: \"{body[:300]}\""]
        if prev:
            lines.append(f"ur last reply went out AFTER it, with this text already in the thread: \"{prev}\"")
        if earlier:
            lines.append("the replies just before that (code may have sent some of these): "
                         + " | ".join(f"\"{e}\"" for e in earlier))
        if correction:
            lines.append(
                "This reads as a CORRECTION (\"no… it's X\", \"not that, Y\") — of something u said or logged "
                "EARLIER, not necessarily ur last reply: find what it corrects in RECENT CONVERSATION / TODAY'S "
                "MEALS (a logged meal's name or time, a number, a date), FIX it with the tool (manage_log for a "
                "meal — eaten_at/description —, log_event for a date) and confirm in ONE short line naming the "
                f"fix. Never {REACTION_ONLY_SENTINEL} on a correction, and never answer only the other message "
                "and leave this unaddressed.")
        lines.append(
            f"If that reply already covers it, or it needs no answer, reply exactly {REACTION_ONLY_SENTINEL} "
            f"— code puts a 👍 on their text and that's the whole reply. If it adds something new (a "
            f"correction, a question u didn't answer), answer ONLY that in one short line. Don't react to "
            f"its mood or timing as if it just arrived, and don't restate anything u already said.")
        if correction:
            lines.append(f"({REACTION_ONLY_SENTINEL} does NOT apply here — see CORRECTION above.)")
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001 — a hint must never break a turn
        logger.warning("CONTINUATION_BLOCK_FAILED user=%s err=%s", getattr(user, "id", "?"), e)
        return None


# "couldn't find / pin / locate …" or "they don't post macros" — the search came up empty.
_DEAD_END_RE = re.compile(
    r"\b(?:couldn'?t|can'?t|could not|cannot|unable to|wasn'?t able to|not able to) "
    r"(?:find|pin(?: down)?|locate|get|track down|dig up|pull up|confirm)\b"
    r"|\b(?:doesn'?t|don'?t|does not|do not|didn'?t) (?:post|publish|list|have) (?:their |its |the )?"
    r"(?:macros|nutrition|calories|numbers|cals|info)\b",
    re.IGNORECASE,
)
# The line it appends offers to estimate a MEAL. Simulated 2026-12-05: "so I can't get you a room … — give me the
# size or send a pic and I'll log a solid estimate". It only belongs on a reply about a food's numbers.
_FOOD_NUMBERS_RE = re.compile(r"\b(?:macros?|nutrition\w*|calories?|cals?|protein|carbs|labels?|numbers?)\b", re.I)
_DEAD_END_FALLBACK = " — give me the size or send a pic and I'll log a solid estimate"


def _dead_end_fallback(text: str, user_id: int) -> str:
    """Backstop for the voice.md rule: a reply that says the lookup failed and offers neither a
    number nor a question gets the one next step appended. A number (an estimate was given) or
    a question (they were asked to tighten it) means the ladder was followed — untouched."""
    if not text or not config.SEARCH_DEAD_END_BACKSTOP_ENABLED:
        return text
    if not _DEAD_END_RE.search(text):
        return text
    if "?" in text or re.search(r"\d", text):
        return text
    if not _FOOD_NUMBERS_RE.search(text):
        return text                      # a room, a menu, a syllabus they couldn't find: not a meal to estimate
    logger.info("AGENT_LOOP_DEAD_END_BACKSTOP user=%s text=%r", user_id, text[:100])
    return text.rstrip().rstrip(".") + _DEAD_END_FALLBACK


# An explicit ask for a form video. Video words alone count (the moves can come from the coach's
# last texts — "reference vids pls" after a swap); a bare "link" counts only when the ask itself
# names a library move ("send me the link" is usually a calendar/card link).
_VIDEO_ASK_RE = re.compile(r"\b(?:vids?|videos?|clips?|demos?|tutorials?|youtube|yt)\b|\bshow me how\b", re.I)
_LINK_ASK_RE = re.compile(r"\blinks?\b", re.I)
_DEMO_ASK_LOOKBACK_MIN = 60
_DEMO_ASK_MAX_CLIPS = 4
_DEMO_ASK_SKIP_TYPES = ("water_reminder", "reaction")


def _demo_ask_block(user, combined_body: str, session) -> str | None:
    """They asked for a video of a move → the verified library clips for the moves named in the ask
    (first) and the coach's texts from the last hour (newest first), as a context block sent as-is.
    Seen doesn't filter (that only stops UNPROMPTED offers); what's listed is marked seen. None when
    it isn't a video ask, no library move is named, or the flag is off. Live 2026-10-28, user 77:
    "reference vids pls" → "my search didn't come back with anything" — wall angels was on file."""
    if not (config.DEMO_ASK_CONTEXT_ENABLED and config.EXERCISE_DEMOS_ENABLED):
        return None
    body = combined_body or ""
    video_ask = bool(_VIDEO_ASK_RE.search(body))
    if not (video_ask or _LINK_ASK_RE.search(body)):
        return None
    try:
        import exercise_demos
        keys = exercise_demos.demo_keys_in_text(body)
        if video_ask:
            since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=_DEMO_ASK_LOOKBACK_MIN)
            rows = (session.query(Message.body)
                    .filter(Message.user_id == user.id, Message.direction == "out",
                            Message.created_at >= since,
                            ~Message.message_type.in_(_DEMO_ASK_SKIP_TYPES))
                    .order_by(Message.created_at.desc(), Message.id.desc())
                    .limit(6).all())
            for (text,) in rows:
                keys += [k for k in exercise_demos.demo_keys_in_text(text) if k not in keys]
        keys = keys[:_DEMO_ASK_MAX_CLIPS]
        if not keys:
            return None
        def _line(k):
            shows = exercise_demos.DEMO_CLIP_SHOWS.get(k)
            return f"{k.replace('_', ' ')}: {exercise_demos.EXERCISE_DEMO_LINKS[k]}" + (f" (shows: {shows})" if shows else "")
        lines = "\n".join(_line(k) for k in keys)
        import turn_gate
        turn_gate.defer(lambda _uid=user.id, _k=list(keys): exercise_demos.mark_demos_seen(_uid, _k))
        logger.info("DEMO_ASK_CLIPS user=%s keys=%s", user.id, ",".join(keys))
        return (
            "## DEMO CLIPS ON FILE (they asked for a video — these are verified PT/coach clips, send them as-is)\n"
            f"{lines}\n"
            "Send the clip for each move they're asking about as its own bubble, one per line under a "
            "two-word label — no search needed for these. Skip any listed move they didn't ask about. "
            "A move they asked about that isn't listed: web_search it (a PT or coach, a short clip). "
            "A clip that shows a different version than the one you prescribed: say which version it "
            "shows, or web_search the one you prescribed. "
            "Never say you couldn't find a clip that's listed here."
        )
    except Exception as e:  # noqa: BLE001 — never break a turn over a hint
        logger.warning("DEMO_ASK_CONTEXT_FAILED user=%s err=%s", user.id, e)
        return None


def _morning_briefing_block(user, combined_body: str, session, *, now: datetime = None
                            ) -> tuple[str | None, dict | None]:
    """They texted first this morning → this reply IS the day's briefing. Live 2026-10-29
    (user 77): the late-wake hold kept the 07:34/08:20 ticks quiet, his "Good morning" at
    08:44 made the activity wake 08:44 and — being a text — also counted as "talked since
    they woke", so the heartbeat's morning open was never owed again and the reply was a
    plain "morning". The block is heartbeat._morning_open_signal in reactive mode: the same
    window, material and REQUIRED items as the tick, their own texts not counted as talking.
    Returns (block, parts); parts drive the send-time check (_finish_reactive_briefing).
    Only after setup (onboarding_step ≥ 3, not waitlisted). Fail-open → (None, None)."""
    if not getattr(config, "REACTIVE_MORNING_BRIEFING_ENABLED", True):
        return None, None
    try:
        if (getattr(user, "onboarding_step", 0) or 0) < 3 or getattr(user, "waitlist_status", None) == "pending":
            return None, None
        import heartbeat
        st: dict = {}
        block = heartbeat._morning_open_signal(user, session, now=now, state=st, reactive=True)
        if not block:
            return None, None
        parts = st.get("briefing")
        logger.info("AGENT_LOOP_MORNING_BRIEFING user=%s water=%s due_today=%d text=%r",
                    user.id, bool((parts or {}).get("water")), len((parts or {}).get("due_today") or []),
                    (combined_body or "")[:40])
        return block, parts
    except Exception as e:  # noqa: BLE001
        logger.warning("MORNING_BRIEFING_BLOCK_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None, None


def _finish_reactive_briefing(user, text: str, parts: dict | None) -> str:
    """The reply that carries the morning briefing gets the tick's send-time check
    (heartbeat._enforce_briefing: weather clause / degree sign / water line / due-today
    bubble when the model dropped them) and, when the water line is material, folds the
    day's first water-GIF slot — the briefing IS that ping (same as heartbeat_tick).
    Fail-open: any error → `text` unchanged."""
    if not parts or not text:
        return text
    try:
        import heartbeat
        out = heartbeat._enforce_briefing(text, parts, user.id)
        logger.info("AGENT_LOOP_MORNING_BRIEFING_SENT user=%s changed=%s", user.id, out != text)
        if ((parts.get("water") or (parts.get("water_state") == "on" and heartbeat.said_water(out)))
                and getattr(config, "BRIEFING_WATER_FOLDS_FIRST_PING_ENABLED", True)):
            try:
                from reminders import fold_first_water_slot
                fold_first_water_slot(user.id)
            except Exception as e:  # noqa: BLE001 — the briefing goes out; a fold failure is a log line
                logger.warning("WATER_FIRST_SLOT_FOLD_FAILED user=%s err=%s", user.id, e)
        return out
    except Exception as e:  # noqa: BLE001
        logger.warning("MORNING_BRIEFING_FINISH_FAILED user=%s err=%s", user.id, e)
        return text


def _week_asked(text: str) -> bool:
    return bool(text and _WEEK_ASK_RE.search(text))


def _week_ask_block(user, combined_body: str, session, *, card_queued: bool = False) -> str:
    """The code-built rundown for an outright schedule question, as a context block the
    model relays. '' when it isn't one, the flag is off, or the builder returns nothing.
    card_queued=True: the week stat card is going out after the reply, so the rundown
    rides as the model's reference, not as the thing to relay (one line + the card)."""
    if not (config.WEEK_ASK_RUNDOWN_IN_CONTEXT_ENABLED and config.SCHEDULE_RUNDOWN_ENABLED):
        return ""
    if not _week_asked(combined_body):
        return ""
    try:
        from schedule import build_rundown
        text = build_rundown(user.id, combined_body, session=session)
    except Exception as e:  # noqa: BLE001 — never break a turn over a hint
        logger.warning("WEEK_ASK_RUNDOWN_FAILED user=%s err=%s", user.id, e)
        return ""
    if not (text or "").strip():
        return ""
    logger.info("WEEK_ASK_RUNDOWN_PREBUILT user=%s chars=%d card=%s", user.id, len(text), card_queued)
    if card_queued:
        return (
            "\n\n## SCHEDULE RUNDOWN (built in code; the WEEK CARD is going out after your reply)\n"
            "They asked about their week and the week card — a 5-day grid of everything on their "
            "calendar and their training days — goes out right after your reply. So do NOT list the days: the "
            "card has them. Your reply is one or two short bubbles around it — call out the one or "
            "two items that matter (a midterm, a quiz, a packed day) and point at the card ('tues is "
            "the one'). Don't call schedule_rundown or send_stat_card again. The full rundown is "
            "below so you know what's on it — use it to pick the callout, not to relay. If they ask "
            "for the day-by-day or their classes after, THEN relay it all.\n" + text
        )
    return (
        "\n\n## SCHEDULE RUNDOWN (built in code for THIS question — relay it, don't rebuild it)\n"
        "They just asked about their schedule. This is the complete rundown for the window they "
        "named: every day, every class/meeting/event, every deadline. Relay ALL of it in your voice — "
        "do NOT trim it to deadlines or to the first few days, do NOT call schedule_rundown again, "
        "and never say \"that's it\" / \"that's the week\" unless this is all of it. Lightly reword "
        "the opening line if you like; keep every day and every item.\n" + text
    )


# An outright ask for one of the three stat cards. Live 2026-10-08 (user 48): "Ok send me
# my macros" → text, no card (the model ended the turn without a tool call); "What's my
# week look like" → a text re-list, no card. The send_stat_card tool existed; the model
# didn't reach for it. Now the ask itself queues the card in code (same guards as the tool:
# availability, the 20-min repeat window) and the model is told it's going out. The tool
# stays for everything these miss.
_STAT_CARD_ASK_RES = (
    ("rsf", re.compile(
        r"\b(?:how(?:'?s| is)?\s+(?:packed|busy|full|crowded|dead|empty)\s+(?:is\s+)?(?:the\s+)?(?:rsf|gym)\b"
        r"|(?:is|how'?s)\s+(?:the\s+)?(?:rsf|gym)\s+(?:packed|busy|dead|empty|crowded|full|looking|rn|right\s+now)\b"
        r"|\b(?:rsf|gym)\s+(?:capacity|crowd|occupancy|right\s+now|rn)\b"
        r"|\bsend\s+(?:me\s+)?(?:the\s+)?(?:rsf|gym)\s+(?:card|capacity|meter|numbers?)\b"
        r"|\brsf\s+card\b)", re.I)),
    ("macros", re.compile(
        r"\b(?:send\s+(?:me\s+)?(?:my\s+)?(?:macros|macro\s+card|numbers\s+(?:for\s+)?today)\b"
        r"|\bmy\s+macros\b|\bmacros\s+(?:today|so\s+far|rn|right\s+now|card)\b|\bmacros\?"
        r"|\bhow\s+am\s+i\s+doing\s+today\b"
        r"|\bhow(?:'?s|\s+is)\s+(?:my|today'?s)\s+(?:day|intake|eating|food|numbers|protein|cals?|calories)\b"
        r"|\bwhere\s+(?:am\s+i|i'?m)\s+(?:at\s+)?(?:today|on\s+(?:protein|cals?|calories))\b"
        r"|\bwhat'?s\s+left\s+(?:today|to\s+eat|on\s+(?:protein|cals?|calories))\b"
        r"|\b(?:protein|cals?|calories)\s+(?:so\s+far|today|left)\b"
        r"|\bhow\s+(?:much|many)\s+(?:protein|cals?|calories|grams)\s+(?:have\s+i|did\s+i|do\s+i\s+have|so\s+far|left)\b)", re.I)),
    ("week", re.compile(
        r"\b(?:send\s+(?:me\s+)?(?:my\s+)?week(?:\s+card)?\b"
        r"|(?:what(?:'?s|\s+does|\s+is)\s+)?(?:my|this|the|ur|your)\s+week\s+(?:look|looking)\b"
        r"|\bwhat'?s\s+(?:my|this|the)\s+week\b"
        r"|\brest\s+of\s+(?:the|my|this)\s+week\b"
        r"|\b(?:so\s+)?cooked\s+this\s+week\b"
        r"|\bwhat'?s\s+(?:coming|due)\s+(?:up\s+)?(?:this|next)\s+week\b"
        r"|\bweek\s+card\b)", re.I)),
)


def _stat_card_asked(text: str) -> str | None:
    """The card kind an inbound asks for outright, or None."""
    if not text:
        return None
    for kind, rx in _STAT_CARD_ASK_RES:
        if rx.search(text):
            return kind
    return None


def _stat_card_ask(user, combined_body: str) -> tuple[str | None, str]:
    """Decide the code-sent card for this turn: (kind to queue or None, context block).
    Runs during context assembly, BEFORE begin_turn — so it only decides; the caller
    queues the kind on the turn state after begin_turn. Same guards as the tool handler
    (availability); an unavailable card yields a block that says so,
    so the model answers in text and never promises a card."""
    if not (config.STAT_CARD_ASK_IN_CODE_ENABLED and config.STAT_CARD_TOOL_ENABLED):
        return None, ""
    kind = _stat_card_asked(combined_body)
    if not kind:
        return None, ""
    try:
        import stat_cards
        # They asked, so it goes, however recently the last one went (founder 2026-12-29: "send a fresh one").
        state = stat_cards.build_state(kind, user.id)
    except Exception as e:  # noqa: BLE001 — a card hint must never break a turn
        logger.warning("STAT_CARD_ASK_FAILED user=%s kind=%s err=%s", user.id, kind, e)
        return None, ""
    if not state.get("available"):
        why = state.get("subcaption") or "unavailable"
        logger.info("STAT_CARD_ASK_SKIPPED user=%s kind=%s why=%r", user.id, kind, why)
        return None, (
            f"\n\n## STAT CARD\nThey asked for the {kind} card but there's none right now ({why}). "
            "No card goes out — don't call send_stat_card and never say 'here's the card'. Answer in "
            "text, honestly, no numbers invented."
        )
    if kind == "week" and state.get("empty_note"):
        logger.info("STAT_CARD_ASK_SKIPPED user=%s kind=week why=empty_grid", user.id)
        return None, ""   # an empty grid isn't an answer; the schedule rundown block handles it
    says = " · ".join(x for x in (state.get("headline"), state.get("subline")) if x) or state.get("subcaption") or ""
    if kind == "week":
        # Day by day and chip by chip, so the line around it never names what the picture does not show.
        says = f"{state['subcaption']}. Each day as drawn (\"chip\" = what it holds):\n{stat_cards.week_says(state)}\n"
    return kind, (
        f"\n\n## STAT CARD (going out right after your reply — the {state['label']} card)\n"
        f"They asked for it, so code is sending the {kind} card after your text. It shows: {says}. "
        "Your reply is ONE short line around it — don't repeat the numbers, don't list what's on it, "
        "don't call send_stat_card for this kind (it's already going). Never say 'here's the card'; "
        "just talk like it's there."
    )


# A written-out workout plan: three or more lines like "1. incline db press - 3x10" /
# "- cable row 3 x 12". Only the shape; the nudge below checks the rest.
_PLAN_LINE_RE = re.compile(r"^\s*(?:\d+[.)]|[-•*])\s*[^\n]{2,70}?\b\d{1,2}\s*[x×]\s*\d{1,3}\b", re.I | re.M)


def _looks_like_plan(text: str) -> bool:
    return bool(text) and len(_PLAN_LINE_RE.findall(text)) >= 3


# A correction / callout: they're telling the coach it got something wrong or forgot
# something. Never answered with silence or a bare tapback.
_CALLOUT_RE = re.compile(
    r"\b(i (already )?(told|said|mentioned)( you| u)?\b|i literally\b|(second|third|3rd|fourth|4th|fifth|5th) time\b|"
    r"you should (know|remember)\b|u should (know|remember)\b|(you|u) forgot\b|that'?s (wrong|not (right|it|what i))\b|"
    r"(you|u)('re| are) wrong\b|why (are|did|do) (you|u)\b|(what|wym)\?? ?are you talking about|left on read|"
    r"atp\b|smh\b|bro (what|why)\b|not what i (said|meant|asked)\b|(you|u) didn'?t (listen|read|log|save)\b|"
    r"(you|u) (keep|always) (forgetting|asking)\b)", re.I)


def _is_callout(text: str) -> bool:
    return bool(text and _CALLOUT_RE.search(text))


_GYM_RE = re.compile(r"\b(gym|rsf|weight ?room|lift(?:ing)?|workout|train(?:ing)?|push|pull|legs|bench|squat|crowded|busy|packed|line)\b", re.I)


def _gym_mentioned(text: str, user) -> bool:
    if text and _GYM_RE.search(text):
        return True
    try:
        from workouts.session_ops import active_session_id
        return active_session_id(user.id) is not None
    except Exception:  # noqa: BLE001
        return False


# "240 cal", "27g", "27 g protein", "~1,250 kcal" — a stated macro number in a reply.
_MACRO_NUMBER_RE = re.compile(r"\b\d[\d,]{0,4}\s?(?:k?cal(?:ories)?|g\b|grams?\b)", re.IGNORECASE)

# U+FFFC OBJECT REPLACEMENT CHARACTER — what Photon leaves behind when an inline image
# is stripped upstream (attachments=0). A message that is ESSENTIALLY only these marks
# is a failed image, not text: the picture didn't come through.
_OBJ_REPLACEMENT = "￼"


def _persist_recent_photo(user_id: int, image_data, caption: str, reply: str) -> None:
    """Cross-turn image persistence: on an image turn, store a compact note of what the
    coach read off the photo (its caption + this turn's reply as the read), so a later
    turn can reference it. Meal/fact writes already persist on their own rows; this covers
    the ambiguous / conversational-only photo. Never breaks a turn."""
    if not (image_data and config.READ_IMAGE_ENABLED and config.RECENT_MEDIA_ENABLED):
        return
    try:
        from recent_media import record_photo
        record_photo(user_id, caption or "", reply or "")
    except Exception as e:  # noqa: BLE001 — persistence is best-effort, never fatal
        logger.warning("RECENT_MEDIA_PERSIST_FAILED user=%s err=%s", user_id, e)


# Inbound kinds step 5a: what the model is told in place of the stored VOICE_MARKER.
# Code-dated and plain: no transcription exists yet (5b), so the only honest move is
# to say so and ask for the words — never to guess, summarize or act on a memo unheard.
_VOICE_MEMO_NOTE = ("[they sent a voice memo. you can't listen to audio yet — tell them that in "
                    "plain words and ask them to type it out (or just the gist). never guess, "
                    "summarize or act on what it might have said.]")


_PDF_REJECTED_NOTE = ("[the PDF they attached could not be opened (it may be password-protected, "
                      "damaged, or too long). say that in plain words and ask for screenshots of "
                      "the pages that matter, or the text pasted in. never guess what it says.]")


def _split_voice_marker(text: str) -> tuple[str, str | None]:
    """(text without the marker, the note) when a voice memo rode in on this turn; else (text, None)."""
    from sms import VOICE_MARKER
    if not text or VOICE_MARKER not in text:
        return text, None
    return text.replace(VOICE_MARKER, "").strip(), _VOICE_MEMO_NOTE


def _is_failed_image_text(text: str) -> bool:
    """True when `text` is essentially just ￼ placeholder(s) with no real words — an
    image that didn't come through. Must contain at least one ￼ and, once ￼ and
    whitespace/punctuation are stripped, have no alphanumeric content left."""
    if not text or _OBJ_REPLACEMENT not in text:
        return False
    stripped = text.replace(_OBJ_REPLACEMENT, "")
    return not re.search(r"[A-Za-z0-9]", stripped)


# ─── Restatement guard (layer B of the text+photo double-reply fix) ─────────────
# Live 2026-10-02 13:16: texts "did not finish it / left like half / [image] / also log
# this banana" → the text turn replied "cut it to 450, banana's in · 555 cal, 20g protein
# so far"; the photo (it reached Flask after that flush) became a second turn that
# wrote nothing and replied "That banana's already in — logged it at 105 cal. Ur at 555
# for the day." Correct, and redundant. The send-time near-dup guard (0.85) misses it:
# same outcome, different words. This guard runs where the reply is finalized, with the
# one fact the sender can't see — whether the turn WROTE anything.

# Every integer in a reply ("1,250" → 1250): the figures it states.
_ANY_FIGURE_RE = re.compile(r"\d[\d,]*")
# A DAY-TOTAL figure: "ur at 555", "you're at 1,070", "sitting at 980", "puts u at 1400",
# "555 cal for the day", "137g so far", "1070 total", "1400 today". Item-level numbers
# ("logged it at 105 cal") deliberately do NOT match — in a no-write turn they are
# read-backs of rows that already exist, not new information.
_DAY_TOTAL_RE = re.compile(
    r"(?:\b(?:ur|u'?re|you'?re|you are|u are|now|sitting|that puts (?:u|you)|puts (?:u|you)|"
    r"brings (?:u|you) to|total(?:'?s| is|:)?)\s*(?:at\s+)?~?(\d[\d,]*)\b"
    r"|\b(\d[\d,]*)\s*(?:k?cal(?:ories|s)?|cals|g|grams?)?\s*(?:for the day|so far|today|"
    r"on the day|total|for today)\b)",
    re.IGNORECASE)
# A correction is never muted — the second line IS the point. ("fixed"/"updated" are
# NOT markers: in a turn that wrote nothing they are claims about the last turn's work.)
_CORRECTION_RE = re.compile(
    r"\b(?:actually|my bad|scratch that|correction|wait,?|wrong|not \d|should be)\b", re.IGNORECASE)
# The user asked something (no '?' needed): the reply is an answer, never an ack.
_INBOUND_QUESTION_RE = re.compile(
    r"\?|^\s*(?:what|whats|what's|how|when|where|why|which|who|did|do|does|is|are|am|can|could|"
    r"should|would|was|were|will|any|got)\b", re.IGNORECASE)


def _figures(text: str) -> set:
    out = set()
    for m in _ANY_FIGURE_RE.findall(text or ""):
        try:
            out.add(int(m.replace(",", "")))
        except ValueError:
            pass
    return out


def _day_totals(text: str) -> set:
    out = set()
    for a, b in _DAY_TOTAL_RE.findall(text or ""):
        raw = a or b
        try:
            n = int(raw.replace(",", ""))
        except ValueError:
            continue
        if n >= 100:   # a day total is calories- or grams-sized, never "2 eggs"
            out.add(n)
    return out


def _sent_since_latest_inbound(user_id: int) -> bool:
    """True when a text (not a reaction) went out after the user's newest inbound — i.e.
    a tool already replied this turn (a card + intro, a stat card, a link)."""
    session = get_session()
    try:
        last_in = (session.query(Message.created_at)
                   .filter(Message.user_id == user_id, Message.direction == "in")
                   .order_by(Message.id.desc()).first())
        if not last_in or not last_in[0]:
            return False
        row = (session.query(Message.id)
               .filter(Message.user_id == user_id, Message.direction == "out",
                       Message.created_at >= last_in[0], Message.message_type != "reaction")
               .first())
        return row is not None
    finally:
        session.close()


def _recent_outbound_text(user_id: int, window_s: int) -> str:
    """Bodies of the coach's text sends to this user inside the window (newest first),
    reactions excluded — the restatement candidate's reference. '' when none."""
    from datetime import timedelta
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=window_s)
    session = get_session()
    try:
        rows = (session.query(Message.body)
                .filter(Message.user_id == user_id, Message.direction == "out",
                        Message.created_at >= since,
                        Message.message_type != "reaction")
                .order_by(Message.id.desc()).limit(5).all())
    finally:
        session.close()
    return "\n".join(r[0] for r in rows if r[0] and not r[0].startswith("[reacted"))


_INBOUND_ACK_RE = re.compile(
    r"^\W*(?:ok(?:ay)?|k+|kk|yes|yep|yup|ya|yeah|yea|no|nah|nope|sure|bet|cool|nice|good|great|"
    r"thanks?|thank you|thx|ty|got it|sounds good|word|facts|fr|lol|lmao|haha|true|right|alr(?:ight)?|"
    r"will do|on it|done|same|ight|aight|👍|🙏|❤️|💯)\W*$", re.I)
_RESTATEMENT_STOP = {"a", "an", "the", "and", "or", "but", "so", "to", "of", "for", "in", "on", "at", "is",
                     "it", "its", "it's", "u", "ur", "you", "your", "you're", "i", "im", "i'm", "that", "this",
                     "with", "just", "like", "rn", "now", "today", "day", "lol", "tho", "if", "be", "do", "not"}


def _novel_words(reply: str, prev: str) -> int:
    """Content words in `reply` that `prev` never used — how much the reply SAYS that the
    previous send didn't. A restatement re-says; new content doesn't."""
    toks = lambda t: {w for w in re.findall(r"[a-z][a-z'-]*", (t or "").lower()) if w not in _RESTATEMENT_STOP}
    return len(toks(reply) - toks(prev))


def _restatement_figure(reply: str, inbound: str, prev: str):
    """The day-total figure (or 'neardup') that makes `reply` a restatement of `prev`,
    else None. Pure: no I/O, no state."""
    if not reply or not prev:
        return None
    if "?" in reply or _CORRECTION_RE.search(reply):
        return None
    if _INBOUND_QUESTION_RE.search(inbound or ""):
        return None
    if getattr(config, "OUTBOUND_RESTATEMENT_NOVELTY_GATE_ENABLED", True):
        # Live 2026-10-25 18:40 PT (user 51): "if you want extraordinary results you have to take
        # extraordinary actions" (about a steroid cycle) → the reply "extraordinary action is eating
        # enough and training hard for 2 yrs straight. u ha… 142…" re-cited his bodyweight, the
        # day-total regex read "ur 142" as a total already stated, and the pushback was swallowed
        # into a 👍 — which read as agreement. Two gates: (1) a SUBSTANTIVE inbound (a real
        # sentence, not an ack) earns a real reply; (2) a reply that says many things the previous
        # send never said is new content, whatever number it repeats.
        words = re.findall(r"[a-z][a-z'-]*", (inbound or "").lower())
        if len(words) >= getattr(config, "OUTBOUND_RESTATEMENT_SUBSTANTIVE_WORDS", 6) and not _INBOUND_ACK_RE.match(inbound or ""):
            return None
        if _novel_words(reply, prev) >= getattr(config, "OUTBOUND_RESTATEMENT_NOVEL_WORDS", 10):
            return None
    prev_figs = _figures(prev)
    totals = _day_totals(reply)
    if totals - prev_figs:
        return None          # a NEW day total is new information
    if totals:
        return sorted(totals)[-1]
    # No day total stated: fall back to the near-dup score, but only when the reply
    # brings no figure the previous one didn't.
    if _figures(reply) - prev_figs:
        return None
    from sms import _norm_body, _similarity
    try:
        score = _similarity(_norm_body(prev), _norm_body(reply))
    except Exception:  # noqa: BLE001 — fail open
        return None
    if score >= config.OUTBOUND_RESTATEMENT_NEAR_DUP_THRESHOLD:
        return "neardup"
    return None


_LOAD_LB_RE = re.compile(r"(\d[\d,]*)\s?(?:lb|lbs|pounds?)\b", re.I)


def _card_number_guard(user, text: str) -> str:
    """A card went out THIS turn; any load figure the model states that the card doesn't show
    is dropped, sentence by sentence (live 2026-10-22, user 40: card + plan text said leg press
    175, the model's extra line said 165 — two numbers in the thread, one of them wrong). The
    card's planned weights and reps are the only figures allowed; small counts (sets, "3x")
    are below the floor. Empty when nothing survives — the card already speaks."""
    if not text or not getattr(config, "CARD_NUMBER_CONFLICT_GUARD_ENABLED", True):
        return text
    try:
        from agent_tools import get_turn_note
        if not get_turn_note(user.id, "card_sent"):
            return text                     # no session went out this turn (none started, or it was parked)
        from workouts.session_ops import active_session_id
        from models import SetLog
        sid = active_session_id(user.id)
        if not sid:
            return text
        s = get_session()
        try:
            rows = (s.query(SetLog.planned_weight, SetLog.planned_reps, SetLog.exercise_label, SetLog.exercise,
                            SetLog.kind, SetLog.planned_seconds, SetLog.planned_distance_m, SetLog.detail)
                    .filter(SetLog.session_id == sid).all())
        finally:
            s.close()
        allowed, labels = set(), set()
        for w, r, label, slug, kind, secs, dist, detail in rows:
            if w:
                allowed.add(int(round(float(w))))
            if r:
                allowed.add(int(r))
            if kind:
                # A row with a kind of its own (workouts/kinds.py) shows more than a weight and reps: a hold's
                # seconds, an interval's distance and time, and the figures in the words under its name ("20 mm
                # edge"). Those are the card's numbers too, so a line that says them is not a conflict.
                from workouts import kinds as _kinds
                allowed |= _figures(_kinds.text(kind, w, r, secs, dist) + " " + (detail or ""))
            for name in (label, slug):
                if name:
                    labels.add(name.lower().replace("_", " ").strip())
        if not allowed:
            return text
        bad = {f for f in _figures(text) if f >= 20 and f not in allowed}
        if not bad:
            return text

        def _conflicts(piece: str) -> bool:
            # A LOAD claim: a bad figure in a sentence that names one of the card's exercises, or
            # a bad figure in pounds. "db up to 50" (equipment), "30 min", a date — not loads.
            figs = _figures(piece) & bad
            if not figs:
                return False
            low = piece.lower()
            if any(lb in low for lb in labels):
                return True
            return any(int(m.replace(",", "")) in bad for m in _LOAD_LB_RE.findall(piece))

        kept, removed = [], 0
        for line in text.split("\n"):
            if not line.strip():
                kept.append(line)                       # blank lines are layout, keep them
                continue
            pieces = re.split(r"(?<=[.!?])\s+", line)
            ok = [p for p in pieces if not _conflicts(p)]
            removed += len(pieces) - len(ok)
            if ok:
                kept.append(" ".join(ok).strip())
        if not removed:
            return text
        out = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
        out = "\n".join(k for k in kept if k).strip()
        logger.warning("AGENT_LOOP_CARD_NUMBER_CONFLICT user=%s session=%s bad=%s card=%s dropped=%r kept=%r",
                       user.id, sid, sorted(bad), sorted(allowed), text[:120], out[:80])
        return out
    except Exception as e:  # noqa: BLE001
        logger.warning("CARD_NUMBER_GUARD_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return text


def _apply_restatement_guard(user, text: str, combined_body: str, state: dict) -> str:
    """Final reply → the reply to send. When the turn wrote nothing and `text` restates
    the outbound sent inside OUTBOUND_RESTATEMENT_WINDOW_S, send a minimal ack instead:
    a 👍 tapback on iMessage (returns '' — the caller treats it as a reaction-only turn),
    else 'got it'. Anything that changed state, answers, asks, or corrects passes
    through untouched. Fail-open on any error."""
    if not config.OUTBOUND_RESTATEMENT_GUARD_ENABLED or not text:
        return text
    try:
        from agent_tools import turn_wrote
        if turn_wrote(user.id):
            return text
        prev = _recent_outbound_text(user.id, config.OUTBOUND_RESTATEMENT_WINDOW_S)
        figure = _restatement_figure(text, combined_body, prev)
        if figure is None:
            return text
        logger.info("AGENT_LOOP_RESTATEMENT_SUPPRESSED user=%s figure=%s reply=%r",
                    user.id, figure, text[:80])
        if state.get("reacted"):
            return ""        # a tapback already went up this turn — that IS the ack
        if config.IMESSAGE_REACTIONS_ENABLED:
            from agent_tools import latest_inbound_imessage_sid
            from sms import react_to_message, _resolve_channel
            if _resolve_channel(user.id) == "imessage":
                sid = latest_inbound_imessage_sid(user.id)
                if sid and react_to_message(user.id, sid, "like"):
                    state["reacted"] = True
                    return ""
        return "Got it"
    except Exception as e:  # noqa: BLE001 — the guard must never cost a reply
        logger.warning("AGENT_LOOP_RESTATEMENT_GUARD_FAILED user=%s err=%s", user.id, e)
        return text


# Image-path register. The photo turn's system ends with the long, analytical
# estimation block, and live replies on that path drifted to "That banana's already in —
# … Ur at 555 for the day." (sentence caps, support-rep register) while text turns stayed
# in voice. One line, after the estimation block (outside the cached prefix), restating
# the identity rule the text path already lives by. Register only — no behaviour change.
_IMAGE_REGISTER_REMINDER = (
    "Register check for this photo reply: it is still a text from a friend — lowercase "
    "default (capitalize for emphasis only), short, plain, no sentence-case paragraphs; "
    "the numbers exact, everything else loose. Same voice as your text replies."
)



def _tool_results_not_done(messages: list) -> list[str]:
    """Tool results in this turn that say something was not done: an 'error' result, or one that names what it
    did NOT do. Each as its tool's words, short. The tools' own contract ("Returns 'ok: …' or 'error: …' — only
    claim a change after 'ok'") is what this reads."""
    out = []
    for m in messages:
        if m.get("role") != "user" or not isinstance(m.get("content"), list):
            continue
        for b in m["content"]:
            if not isinstance(b, dict) or b.get("type") != "tool_result":
                continue
            c = b.get("content")
            c = c if isinstance(c, str) else " ".join(x.get("text", "") for x in (c or []) if isinstance(x, dict))
            c = " ".join(str(c or "").split())
            if c.lower().startswith("error") or re.search(r"\bNOT (?:saved|done|set|logged|sent|changed)\b", c):
                out.append(c[:220])
    return out


def reply_tools(user) -> list:
    """The tools a reply is offered, each behind its own switch. `user`: whose reply it is, for the ones that
    depend on the person (iMessage or not, their place, where they are in setup, an allowlist, the trial list).

    `user=None` gives the list EVERYONE is sent (shared_tools.py): the same code with each of those
    questions answered for the common case, so the two lists cannot drift apart. It reads no row."""
    everyone = user is None
    _uid = getattr(user, "id", None)
    tools = []
    if config.REMEMBER_TOOL_ENABLED:
        import person_facts as _person_facts
        tools.append(_person_facts.remember_tool())      # REMEMBER_TOOL itself unless unconfirmed facts are on
    import card_layout as _card_layout                   # a card row can say its kind, for the people that is on for
    if config.LOG_WORKOUT_TOOL_ENABLED:
        from agent_tools import LOG_WORKOUT_TOOL
        tools.append(_card_layout.card_tool(user, LOG_WORKOUT_TOOL))
    import meal_parts as _meal_parts
    if config.MANAGE_LOG_TOOL_ENABLED:
        from agent_tools import MANAGE_LOG_TOOL
        # theirs says how an amount is corrected, when their meals carry one (meal_parts.py)
        tools.append(_meal_parts.manage_log_tool(user, MANAGE_LOG_TOOL))
    if config.LOG_MEAL_TOOL_ENABLED:
        from agent_tools import LOG_MEAL_TOOL
        # the amount eaten and the numbers it is multiplied from, for the people that is on for
        tools.append(_meal_parts.tool(user, LOG_MEAL_TOOL))
    if config.SET_FOOD_LOGGER_TOOL_ENABLED:
        from agent_tools import SET_FOOD_LOGGER_TOOL
        tools.append(SET_FOOD_LOGGER_TOOL)
    if config.SET_TARGETS_TOOL_ENABLED:
        from agent_tools import SET_TARGETS_TOOL, set_targets_tool
        tools.append(set_targets_tool())                 # = SET_TARGETS_TOOL unless TARGETS_FIT_PERSON_ENABLED
    if config.LOG_WEIGHT_TOOL_ENABLED:
        from agent_tools import LOG_WEIGHT_TOOL
        tools.append(LOG_WEIGHT_TOOL)
    if config.SET_DAY_RESET_TOOL_ENABLED:
        from agent_tools import SET_DAY_RESET_TOOL
        tools.append(SET_DAY_RESET_TOOL)
    if config.LANGUAGE_SETTING_ENABLED:
        # The language they asked to be texted in, as one setting (language.py), not a pile of memory notes.
        from language import SET_LANGUAGE_TOOL
        tools.append(SET_LANGUAGE_TOOL)
    if config.SAVE_MENU_TOOL_ENABLED:
        from agent_tools import SAVE_MENU_TOOL
        tools.append(SAVE_MENU_TOOL)
    if config.STOCK_PANTRY_TOOL_ENABLED and config.RECEIPTS_ENABLED:
        # Food on hand, not eaten (a package photo) → a pantry row with the estimate attached,
        # so the later "ate it" logs from it. Live 2026-10-05: read, said, saved nowhere.
        from agent_tools import STOCK_PANTRY_TOOL
        tools.append(STOCK_PANTRY_TOOL)
    if config.WEATHER_ENABLED:
        # Reactive weather answer + correctable location. The morning-brief weather line
        # rides the heartbeat brief, not a tool. open-meteo, no key, fail-open.
        from agent_tools import GET_WEATHER_TOOL, SET_WEATHER_LOCATION_TOOL
        tools.extend([GET_WEATHER_TOOL, SET_WEATHER_LOCATION_TOOL])
    if config.START_WORKOUT_TOOL_ENABLED:
        from agent_tools import (START_WORKOUT_SESSION_TOOL, SAVE_ROUTINE_TOOL, SET_LIFT_ANCHORS_TOOL,
                                  RECONSTRUCT_ROUTINE_TOOL)
        import training_places as _places_start
        tools.extend([_places_start.start_tool(user, _card_layout.card_tool(user, START_WORKOUT_SESSION_TOOL)),
                      _card_layout.card_tool(user, SAVE_ROUTINE_TOOL), SET_LIFT_ANCHORS_TOOL,
                      RECONSTRUCT_ROUTINE_TOOL])
        if getattr(config, "PROGRAM_BUILDER_ENABLED", True):
            from agent_tools import ADJUST_PROGRAM_TOOL
            tools.append(ADJUST_PROGRAM_TOOL)
        if config.RESET_SESSION_TOOL_ENABLED:
            from agent_tools import RESET_WORKOUT_SESSION_TOOL
            tools.append(RESET_WORKOUT_SESSION_TOOL)
        if config.SWAP_CARD_EXERCISE_TOOL_ENABLED:
            from agent_tools import SWAP_CARD_EXERCISE_TOOL, ADD_CARD_EXERCISE_TOOL, EDIT_CARD_EXERCISE_TOOL
            tools.extend([_card_layout.card_tool(user, t) for t in
                          (SWAP_CARD_EXERCISE_TOOL, ADD_CARD_EXERCISE_TOOL, EDIT_CARD_EXERCISE_TOOL)])
        if config.CARD_LINK_FALLBACK_ENABLED:
            from agent_tools import SET_CARD_DELIVERY_TOOL
            tools.append(SET_CARD_DELIVERY_TOOL)
        if getattr(config, "FIX_EXERCISE_MATCH_TOOL_ENABLED", True):
            from agent_tools import FIX_EXERCISE_MATCH_TOOL      # which exercise a name is, for them (workouts/exercise_links.py)
            tools.append(FIX_EXERCISE_MATCH_TOOL)
    if config.LOG_EVENT_TOOL_ENABLED:
        from agent_tools import LOG_EVENT_TOOL
        tools.append(LOG_EVENT_TOOL)
    if config.LOOKUP_EVENTS_TOOL_ENABLED:
        from agent_tools import LOOKUP_EVENTS_TOOL
        tools.append(LOOKUP_EVENTS_TOOL)
    if config.SCHEDULE_RUNDOWN_ENABLED:
        # Deterministic, complete, deadline-safe rundown for range questions ("what's my
        # week / rest of the week / what's due") — completeness computed in code so the
        # model can't truncate the week and drop a Friday deadline (live 2026-09-28).
        from agent_tools import SCHEDULE_RUNDOWN_TOOL
        tools.append(SCHEDULE_RUNDOWN_TOOL)
    if config.CALENDAR_WRITE_ENABLED:
        # Google Calendar write-back: create / move / delete, each confirm-gated in code.
        # OFF by default — needs the write scope on the consent screen + a user re-consent
        # (readonly grants 403 on a write, which the tools surface as an honest reconnect
        # prompt). Delete/move only reach events the user can see in context (by [id N]
        # or title) — the model never passes a raw Google id.
        from agent_tools import (CREATE_CALENDAR_EVENT_TOOL, DELETE_CALENDAR_EVENT_TOOL, MOVE_CALENDAR_EVENT_TOOL,
                                 RSVP_CALENDAR_EVENT_TOOL)
        tools.extend([CREATE_CALENDAR_EVENT_TOOL, MOVE_CALENDAR_EVENT_TOOL, DELETE_CALENDAR_EVENT_TOOL,
                      RSVP_CALENDAR_EVENT_TOOL])
    if config.REMINDERS_ENABLED:
        from agent_tools import SET_REMINDER_TOOL, CANCEL_REMINDER_TOOL, set_reminder_tool  # noqa: F401
        # set_reminder_tool() = SET_REMINDER_TOOL, plus the every_hours (water) affordance
        # when WATER_REMINDERS_ENABLED.
        tools.extend([set_reminder_tool(user), CANCEL_REMINDER_TOOL])
        if config.UPDATE_REMINDER_TOOL_ENABLED:
            import ping_control as _ping_control
            if _ping_control.enabled():
                # move or skip one occurrence, change the standing time; and hold_texts for everything on a clock
                tools.append(_ping_control.UPDATE_REMINDER_TOOL_FULL)
                tools.extend(_ping_control.tools())
            else:
                from agent_tools import UPDATE_REMINDER_TOOL
                tools.append(UPDATE_REMINDER_TOOL)
    if config.SET_CHECKIN_LEVEL_TOOL_ENABLED:
        from agent_tools import SET_CHECKIN_LEVEL_TOOL
        tools.append(SET_CHECKIN_LEVEL_TOOL)
    if config.STOP_OPTOUT_ENABLED and getattr(config, "STOP_PLAIN_WORDS_ENABLED", True):
        from agent_tools import STOP_ALL_TEXTS_TOOL
        tools.append(STOP_ALL_TEXTS_TOOL)
    if getattr(config, "PAUSE_TRAINING_TOOL_ENABLED", True):
        from agent_tools import PAUSE_TRAINING_TOOL
        tools.append(PAUSE_TRAINING_TOOL)
    if config.GET_DINING_MENU_TOOL_ENABLED:
        from agent_tools import GET_DINING_MENU_TOOL
        tools.append(GET_DINING_MENU_TOOL)
    if config.MEAL_HISTORY_TOOL_ENABLED:
        from agent_tools import MATCH_MEAL_HISTORY_TOOL
        tools.append(MATCH_MEAL_HISTORY_TOOL)
    if config.DINING_MATCH_TOOL_ENABLED:
        from agent_tools import MATCH_DINING_ITEM_TOOL
        tools.append(MATCH_DINING_ITEM_TOOL)
    if config.USDA_LOOKUP_TOOL_ENABLED:
        from agent_tools import USDA_FOOD_LOOKUP_TOOL
        tools.append(USDA_FOOD_LOOKUP_TOOL)
    if config.IMESSAGE_REACTIONS_ENABLED:
        # Tapbacks + threaded replies exist only on iMessage: offered by the SAME
        # router the send uses (a tripped breaker = no tools), so an SMS user's
        # model never sees an affordance it can't deliver.
        from sms import _resolve_channel
        # everyone: on the shared list wherever an iMessage thread is possible at all (nearly every thread is one)
        if (bool(config.IMESSAGE_CHANNEL_ENABLED and config.SIDECAR_URL) if everyone
                else _resolve_channel(user.id) == "imessage"):
            from agent_tools import REACT_TOOL, THREAD_REPLY_TOOL
            tools.extend([REACT_TOOL, THREAD_REPLY_TOOL])
            import own_texts
            tools.extend(own_texts.tools("imessage"))    # its own bubbles: put one right, or send one with an effect
    if config.WEB_SEARCH_TOOL_ENABLED:
        # Server-side tool: Anthropic runs the search inline and returns results as
        # content blocks; no client handler. When-to-search + output/query hygiene
        # are prompt rules in identity.md / voice.md. One shared definition for
        # every surface lives in agent_tools (cap = WEB_SEARCH_MAX_USES per reply).
        from place_profiles import web_search_tool       # localized to Berkeley only for Berkeley
        from agent_tools import WEB_SEARCH_TOOL
        tools.append(WEB_SEARCH_TOOL if everyone else web_search_tool(user))
    if config.TASKS_ENABLED:
        # Deferred work ("find out and text me tonight") kept by code — agent_tasks.py.
        from agent_tools import SCHEDULE_TASK_TOOL, CANCEL_TASK_TOOL
        tools.extend([SCHEDULE_TASK_TOOL, CANCEL_TASK_TOOL])
        import computer
        if (computer.enabled_for_everyone() if everyone else computer.enabled_for(user)):
            # Its own machine and browser for work that is more than reading a page (computer.py).
            # The coaching jobs first for the trial list (trial.py); the list everyone is sent carries the
            # description everyone has, and theirs replaces it for them (shared_tools.py).
            tools.append(computer.tool_for(None if everyone else user))
    if config.FETCH_PAGE_TOOL_ENABLED:
        # Client-side page READ (web_search only finds). Course sites, syllabi, hours,
        # a link the user texted. Envelope in webfetch.py; per-turn cap on the turn state.
        from agent_tools import FETCH_PAGE_TOOL
        tools.append(FETCH_PAGE_TOOL)
    if config.SEND_IMAGE_TOOL_ENABLED:
        # Put a PICTURE from a public url in the thread (the menu it just read, a flyer,
        # a map) as its own bubble; transport + caps in outbound_images.py.
        from agent_tools import SEND_IMAGE_TOOL
        tools.append(SEND_IMAGE_TOOL)
    if config.SEND_POLL_TOOL_ENABLED:
        # A tappable iMessage poll for logistics / self-report (polls.py); gates in code.
        # Offered per user: SEND_POLL_USER_IDS narrows the flag for a staged rollout.
        from polls import send_poll_enabled_for
        if (not config.SEND_POLL_USER_IDS if everyone else send_poll_enabled_for(user.id)):
            from agent_tools import SEND_POLL_TOOL
            tools.append(SEND_POLL_TOOL)
    if config.SOURCES_ENABLED:
        # WHERE their stuff is posted, on file (sources.py) — and the routine that re-checks it.
        from agent_tools import SAVE_SOURCE_TOOL
        tools.append(SAVE_SOURCE_TOOL)
    if (not everyone and getattr(config, "MOVE_TO_IMESSAGE_TOOL_ENABLED", True) and config.IMESSAGE_CHANNEL_ENABLED
            and config.SIDECAR_URL):
        # An SMS user asking for blue bubbles: code texts the Photon invite; their first
        # blue text flips the channel. Offered only while they're NOT on iMessage.
        try:
            from sms import _resolve_channel as _chan
            if _chan(user.id) != "imessage":
                from agent_tools import MOVE_TO_IMESSAGE_TOOL
                tools.append(MOVE_TO_IMESSAGE_TOOL)
        except Exception as e:  # noqa: BLE001
            logger.warning("MOVE_TO_IMESSAGE_TOOL_GATE_FAILED user=%s err=%s", _uid, e)
    if config.SEND_CONNECT_LINK_TOOL_ENABLED:
        # Texts a one-tap OAuth connect link (gcal/strava). Reveal rule lives in
        # identity/voice.md; the link bubble is an allowed URL exception.
        from agent_tools import SEND_CONNECT_LINK_TOOL, SET_GOOGLE_ACCOUNT_TOOL
        tools.append(SEND_CONNECT_LINK_TOOL)
        if config.GOOGLE_OAUTH_TESTING_MODE:
            # The Google account first — ONLY while OAuth is in Testing. Live 2026-10-13 (OAuth
            # approved, testing mode off): "whats the google account ur calendar's on? i'll get
            # it working" to a 401 report — the tool's presence was the prompt for it.
            tools.append(SET_GOOGLE_ACCOUNT_TOOL)
    if config.SEND_GYM_LINE_LINK_TOOL_ENABLED:
        # On-demand RSF virtual-line JOIN link (the same Waitwell link the automatic
        # heading-out flow sends) so the coach never fakes 'here's the line link'.
        from agent_tools import SEND_GYM_LINE_LINK_TOOL
        tools.append(SEND_GYM_LINE_LINK_TOOL)
    if config.REFERRALS_ENABLED:
        # Their referral code + credited sign-ups (referrals.py) — the real capability
        # behind "what's my referral code", so the coach never invents one.
        from agent_tools import GET_REFERRAL_CODE_TOOL
        import invites as _invites
        if _invites.enabled():
            # The invite flow (invites.py): their personal link as its own bubble, a card they can
            # forward. Asks about sharing go there; the code tool keeps "what's my code" and the count.
            from agent_tools import GET_REFERRAL_CODE_WITH_LINK_TOOL, SEND_INVITE_LINK_TOOL
            tools.extend([GET_REFERRAL_CODE_WITH_LINK_TOOL, SEND_INVITE_LINK_TOOL])
        else:
            tools.append(GET_REFERRAL_CODE_TOOL)
    if config.PROFILE_CARD_ENABLED:
        # Their profile as its own bubble after the reply: an extension card that opens in the
        # thread when they have the extension on iMessage, else the link (profile_page.send_profile).
        from agent_tools import SEND_PROFILE_LINK_TOOL
        tools.append(SEND_PROFILE_LINK_TOOL)
    if config.FIND_STUDY_SPACE_TOOL_ENABLED:
        # Campus libraries: bookable study rooms (LibCal grid) + library hours/tags, and
        # the booking link as its own bubble (needs CalNet — we never book for them).
        from agent_tools import FIND_STUDY_SPACE_TOOL, SEND_STUDY_ROOM_LINK_TOOL
        tools.extend([FIND_STUDY_SPACE_TOOL, SEND_STUDY_ROOM_LINK_TOOL])
    import day_recap as _day_recap_tools
    tools.extend(_day_recap_tools.tools())              # [] unless DAY_RECAP_ENABLED
    if config.STAT_CARD_TOOL_ENABLED:
        # rsf / macros / week picture cards (stat_cards.py), queued on the turn and sent
        # by app.py right after the reply text.
        from agent_tools import SEND_STAT_CARD_TOOL
        tools.append(SEND_STAT_CARD_TOOL)
    # The goal on file (goals.py): work out the date, set it in their words, move the milestones.
    try:
        import goals as _goals_tools
        tools.extend(_goals_tools.tools())
        import where as _where_tools
        tools.extend(_where_tools.tools())
        import history_search as _history_search_tools
        tools.extend(_history_search_tools.tools())
        import commitments as _commitments_tools
        tools.extend(_commitments_tools.tools())
        import school_calendar as _school_calendar_tools
        tools.extend(_school_calendar_tools.tools())
        import goal_invite as _goal_invite_tools
        tools.extend(_goal_invite_tools.tools())
        import sunday_review as _sunday_review_tools
        tools.extend(_sunday_review_tools.tools())
        import handoffs as _handoffs_tools
        tools.extend(_handoffs_tools.tools())
        import setup_close as _setup_close_tools
        tools.extend(_setup_close_tools.tools(user))      # finish_setup on a setup turn, send_card_setup after
        import setup_sequence as _setup_sequence_tools
        tools.extend(_setup_sequence_tools.menu_tools(user))   # send_setup_menu while the menu is the coach's to send
        import coaching_scope as _coaching_scope_tools
        tools.extend(_coaching_scope_tools.tools())       # what they asked to be left out, in their words
        import what_they_train as _what_they_train_tools
        tools.extend(_what_they_train_tools.tools(user))  # what they train and where, in their words
        import calendar_use as _calendar_use_tools
        tools.extend(_calendar_use_tools.tools())         # which of their Google calendars are read
        import calendar_not_theirs as _calendar_not_theirs_tools
        tools.extend(_calendar_not_theirs_tools.tools())  # calendar entries they say are not theirs, in their words
        import day_one as _day_one_tools
        tools.extend(_day_one_tools.tools(user))          # set_plan: the plan, set together once they agree
        import pace as _pace_tools
        tools.extend(_pace_tools.tools(user))             # set_pace, pace_talk: the goal's date and the pace agreed
        import charts as _charts_tools
        tools.extend(_charts_tools.tools())               # days side by side, or a change over time, as a picture
        from workouts import share_send as _share_send_tools
        tools.extend(_share_send_tools.tools(user))       # a finished workout as a picture for their story
        if config.START_WORKOUT_TOOL_ENABLED:
            tools.extend(_card_layout.tools(user))            # set_card_layout: what sits on their card beside the rows
        import training_places as _training_places
        tools.extend(_training_places.tools(user))            # save_place: the places they train (founder first)
        # The meal builds (trial.py): for the list everyone is sent (user None) each answers by its switch alone,
        # so a build given to everyone is on the shared list, stored once, and not re-sent after each person's text.
        import food_reference as _food_reference
        tools = _food_reference.tools_for(user, tools)        # in the place of usda_food_lookup, where it is on
        if config.READ_IMAGE_ENABLED:
            import photo_keep as _photo_keep
            tools.extend(_photo_keep.tools(user))             # look again at a photo they texted in the last hours
    except Exception as e:  # noqa: BLE001 — never cost a turn
        logger.warning("GOAL_TOOLS_FAILED user=%s err=%s", _uid, e)
    return tools


def run_agent_loop(user, combined_body: str, message_type: str, image_data: dict = None,
                   message_id: str = None, image_data_list: list = None,
                   continuation: bool = False, commit_gate=None, late_texts=None,
                   documents: list = None, answering: list = None, clock_at: datetime = None) -> str:
    """One agentic turn → the reply text.
    documents — PDF blocks texted in on this turn (inbound_files.py): the model reads them
    beside the words, on this turn only.
    continuation — this text landed while the previous reply was being written (or seconds
    after it flushed) and the buffer waited for that reply: the CONTINUATION block tells
    the model, and a [silent] answer becomes a 👍 on the text. Raises only on genuine anomalies (caller
    falls back to legacy); truncation and the iteration bound degrade gracefully.
    commit_gate — no-wait replies (turn_gate.py): a callable asked ONCE, after the context is
    built and the first model call is back and before anything is written or sent. False
    means a newer text arrived: TurnSuperseded is raised and the caller re-runs the turn with
    it. (The receipt reader asks earlier, the moment it is about to stock a pantry in code.)
    late_texts — a callable asked when a reply is ready (config.LATE_TEXT_FOLD_ENABLED): the plain texts
    that arrived after this turn acted, taken out of the buffer. When there are any, the drafted reply
    is not returned; they go to the model in this same turn and one reply covers everything.
    answering — the ids of their stored messages this turn answers (app.py, from the buffer). They are left out of
    the cached context block, since `combined_body` carries them, so a restart reads that block from cache
    (config.RESTART_REUSES_CONTEXT_ENABLED). None: the window shows everything, as before.
    clock_at — a turn that can be thrown away builds its context against this moment (the arrival of its first
    text), so the throwaway and its restart render the same "(4m ago)" lines (timefmt.pinned_clock)."""
    if commit_gate is not None:
        import turn_gate
        if not turn_gate.is_open():
            # A gated turn: open the gate's scope on this thread, run this same function
            # inside it, and close it whatever happens (the body stays in this function —
            # the source-pinning tests read it here).
            turn_gate.begin(commit_gate)
            try:
                out = run_agent_loop(user, combined_body, message_type, image_data=image_data,
                                     message_id=message_id, image_data_list=image_data_list,
                                     continuation=continuation, commit_gate=commit_gate,
                                     late_texts=late_texts, documents=documents,
                                     answering=answering, clock_at=clock_at)
                turn_gate.pass_()                # a reply that never reached a model call still asks
                return out
            finally:
                turn_gate.end()
    # Multi-image: the user may have sent several photos (product + its label). The
    # model sees ALL of them; image_data stays the PRIMARY (first) for the single-image
    # signals below (estimation prompt, receipt pre-classifier, has_image marker).
    images = image_data_list if image_data_list else ([image_data] if image_data else [])
    image_data = images[0] if images else None
    _briefing_parts: dict | None = None   # set when this reply carries the morning briefing
    _t_enter = time.perf_counter()        # AGENT_LOOP_TIMING: context build vs model vs tools
    _reuse = bool(getattr(config, "RESTART_REUSES_CONTEXT_ENABLED", False))
    if not _reuse:
        answering, clock_at = None, None
    session = get_session()
    try:
        import timefmt as _timefmt
        with _timefmt.pinned_clock(clock_at):
            context = build_loop_context(user, session, answering=answering)
        # The person's context as it is cached (ends on a breakpoint when caching is on). Everything added below
        # depends on this turn's own words or the moment, so it goes after the breakpoint, in a block of its own.
        _context_base = context
        _tt = turn_texts_block(session, user, answering) if answering else None
        if _tt:
            context += "\n\n" + _tt
        # The day's totals are the macros card's to show (data_layout.CLOSING_DAY_CARD): reply turns only, the
        # one path that can send a card. It sits right under the shape pointer the context ends on.
        try:
            import data_layout as _dl
            _day_card = _dl.day_card_line()
            if _day_card:
                context = f"{context}\n{_day_card}"
        except Exception as e:  # noqa: BLE001
            logger.warning("DAY_CARD_LINE_FAILED user=%s err=%s", user.id, e)
        # The breakdown before any look-up or computer job (ask_breakdown.py): reply turns only, for the people
        # it is on for.
        try:
            import ask_breakdown as _ask_breakdown
            _ab = _ask_breakdown.context_block(user)
            if _ab:
                context = f"{context}\n\n{_ab}"
        except Exception as e:  # noqa: BLE001
            logger.warning("ASK_BREAKDOWN_BLOCK_FAILED user=%s err=%s", user.id, e)
        # Their own protein pick, two weeks on (adaptive_targets.protein_pick_note): reply turns only.
        if not continuation and (getattr(user, "onboarding_step", 0) or 0) >= 3:
            try:
                from adaptive_targets import protein_pick_note as _protein_pick_note
                _pp = _protein_pick_note(user, session)
                if _pp:
                    context += "\n\n" + _pp
            except Exception:  # noqa: BLE001
                pass
        # The goal conversation for someone already signed up (goal_invite.py): on a reply turn
        # that opens a conversation, never on a background tick, never mid-setup.
        if not continuation and (getattr(user, "onboarding_step", 0) or 0) >= 3:
            try:
                import goal_invite as _goal_invite
                _gi = _goal_invite.for_reply_turn(user, session)
                if _gi:
                    context += "\n\n" + _gi
            except Exception:  # noqa: BLE001
                pass
            # The Sunday sit-down's ask is open (sunday_review.py): how to take their answer.
            try:
                import sunday_review as _sunday_review
                _sr = _sunday_review.for_reply_turn(user, session)
                if _sr:
                    context += "\n\n" + _sr
            except Exception:  # noqa: BLE001
                pass
            # A reminder is due within minutes and they are here (reminders.due_soon_line): the coach can say it in
            # this reply and drop that one occurrence, instead of a second text right after its answer.
            try:
                import reminders as _reminders
                _ds = _reminders.due_soon_line(user, session)
                if _ds:
                    context += "\n\n" + _ds
            except Exception:  # noqa: BLE001
                pass
        # Words in a text of theirs that can mean an injury, a condition, an allergy or a diet (safety_mentions.py):
        # code only spotted them, so the coach is shown the text and decides what to keep. Reply turns only, in
        # the part of the turn that is not cached. The ids are marked shown once the first model call is back.
        try:
            import safety_mentions as _safety_mentions
            _sm, _sm_ids = _safety_mentions.for_reply_turn(user)
            if _sm:
                context += "\n\n" + _sm
        except Exception as e:  # noqa: BLE001 - never cost a turn
            _sm_ids = []
            logger.warning("SAFETY_MENTIONS_BLOCK_FAILED user=%s err=%s", user.id, e)
        # A continuation: the previous reply already went out AFTER this text was in the
        # thread (live 2026-10-10 02:35: "it's late. go sleep" to a 58s-old "look at the
        # time rn", right after the rundown). The model is told, and may stay silent.
        if continuation and config.CONTINUATION_LOOP_BLOCK_ENABLED:
            _cb = _continuation_block(user, combined_body, session)
            if _cb:
                context += "\n\n" + _cb
        # An outright ask for a stat card ("send me my macros", "how packed is rsf", "what's
        # my week look like") → the card is queued in code and sent after the reply, instead
        # of hoping the model calls send_stat_card (live 2026-10-08: two asks, no card).
        _card_kind, _card_block = _stat_card_ask(user, combined_body)
        # A schedule question asked outright → the complete rundown is built in code now
        # and relayed, instead of hoping the model calls schedule_rundown (live 2026-10-06
        # 05:44: "Send me my week" → two deadlines, ten classes missing). When the week
        # CARD is going out, the rundown is the model's reference, not the thing to relay.
        context += _week_ask_block(user, combined_body, session, card_queued=(_card_kind == "week"))
        context += _card_block
        # An academic task without a course → this week's classes + the code's own match.
        _wc = _which_class_block(user, combined_body, session)
        if _wc:
            context += "\n\n" + _wc
        # A deliverable they named that no calendar carries → log it (or ask when), never forget it.
        _dl = _deliverable_block(user, combined_body, session)
        if _dl:
            context += "\n\n" + _dl
        # A repeat meal they named ("same overnight oats") → their own prior + the stated change,
        # so the estimate starts from history, not from scratch (live 2026-10-22: whey dropped).
        _rm = _repeat_meal_block(user, combined_body, session)
        if _rm:
            context += "\n\n" + _rm
        # What they eat from (their bowl, their scoop), kept once known, for the people the portions build is on for.
        try:
            import meal_portions as _meal_portions_note
            _pn = _meal_portions_note.note(user)
            if _pn:
                context += "\n\n" + _pn
        except Exception as e:  # noqa: BLE001 — never cost a turn
            logger.warning("MEAL_PORTIONS_NOTE_FAILED user=%s err=%s", user.id, e)
        # An explicit ask for a form video → the verified library clips for the moves named, as-is
        # (live 2026-10-28: "reference vids pls" → a broken search, wall angels was on file).
        _da = _demo_ask_block(user, combined_body, session)
        if _da:
            context += "\n\n" + _da
        # Their first text of the morning, before any morning text went out → this reply is
        # the day's briefing (live 2026-10-29, user 77: "Good morning" at 08:44 got "morning").
        # Not on a continuation: the reply it rides behind already answered the morning.
        if not continuation:
            _mb, _briefing_parts = _morning_briefing_block(user, combined_body, session)
            if _mb:
                context += "\n\n" + _mb
        # Series §2.4: when a workout is discussed or the gym comes up, the coach
        # gets the meter as ONE code line — it phrases it, never invents a number.
        if config.RSF_METER_ENABLED and _gym_mentioned(combined_body, user):
            try:
                import occupancy as _occ
                from gym_beats import rsf_context_block
                context += rsf_context_block(_occ.now())   # '' when no fresh reading
            except Exception as e:  # noqa: BLE001
                logger.warning("RSF_CONTEXT_FAILED user=%s err=%s", user.id, e)
        # …and the RSF's hours, so a time it proposes or agrees to is one the doors are open
        # for (live Sat 2026-10-31, user 51: a 6pm pull on a 6pm-close day).
        if _gym_mentioned(combined_body, user):
            try:
                from gym_beats import rsf_hours_line
                from timefmt import resolve_tz
                hl = rsf_hours_line(user, datetime.now(timezone.utc).astimezone(resolve_tz(user)))
                if hl:
                    context += "\n\n" + hl
            except Exception as e:  # noqa: BLE001
                logger.warning("RSF_HOURS_CONTEXT_FAILED user=%s err=%s", user.id, e)
    finally:
        session.close()

    voice = _voice_prompt(getattr(user, "id", None))

    # Macro-accuracy Phase A: portion/label estimation guidance rides ONLY on turns
    # where the model can actually see an image — a separate block, never a voice.md
    # edit (voice.md is the heartbeat's shared cached prefix), appended after the
    # cache breakpoint so the voice prefix cache is unaffected.
    estimation = None
    if image_data and config.READ_IMAGE_ENABLED and config.MEAL_ESTIMATION_PROMPT_ENABLED:
        import meal_portions as _meal_portions
        estimation = _meal_portions.estimation_prompt(user, _meal_estimation_prompt())   # the same text, for everyone the meal builds are off for

    # Phase E routing (label → history → dining → USDA → web → ask) rides EVERY
    # reactive turn: meals arrive mostly as text and there's no pre-classifier. It's
    # stable text, so it extends the CACHED prefix — [voice, routing] — keeping the
    # per-turn cost at cache-read rates. Heartbeat composes its own system; unaffected.
    routing = _meal_routing_prompt() if config.MEAL_ROUTING_PROMPT_ENABLED else None

    # Photo turns end with a one-line register reminder (_IMAGE_REGISTER_REMINDER) — the
    # text path's lowercase friend voice, restated. It rides the tail of the Phase A
    # block (which stays the LAST, uncached segment), or stands alone when that's off.
    if image_data and config.READ_IMAGE_ENABLED:
        estimation = (f"{estimation}\n\n{_IMAGE_REGISTER_REMINDER}" if estimation
                      else _IMAGE_REGISTER_REMINDER)

    if config.PROMPT_CACHING_ENABLED:
        system = [{"type": "text", "text": voice, "cache_control": stable_cache_control()}]
        if routing:
            system.append({"type": "text", "text": routing,
                           "cache_control": stable_cache_control()})
        system.extend(place_blocks(user))            # their campus's own rules, after the prefix everyone shares
        if _reuse:
            # The person's context ends on a breakpoint, so a reply restarted by a second text reads it from cache
            # instead of storing its ~17k tokens again; what this turn added goes after it, uncached.
            system.append({"type": "text", "text": _context_base, "cache_control": context_cache_control()})
            _turn_part = context[len(_context_base):].strip("\n")
            if _turn_part:
                system.append({"type": "text", "text": _turn_part})
            fit_breakpoints(system, reserve=1)       # room for the turn's own (turn_tail_cache): never a fifth
        else:
            system.append({"type": "text", "text": context})
        if estimation:
            system.append({"type": "text", "text": estimation})
    else:
        _place = "".join("\n\n" + b["text"] for b in place_blocks(user))
        system = (f"{voice}\n\n{routing}{_place}\n\n{context}" if routing else f"{voice}{_place}\n\n{context}")
        if estimation:
            system += f"\n\n{estimation}"

    receipt_note = None
    if image_data and config.READ_IMAGE_ENABLED and config.RECEIPTS_ENABLED:
        # Series §1.2: a cheap pre-classifier. A receipt is itemized and answered in
        # code — grocery → pantry, restaurant → one grouped meal, unsure → one question
        # (the caption is a kind signal). The meal path never sees it. meal/other → unchanged.
        import receipts as _receipts
        if _receipts.to_coach_enabled():
            # RECEIPT_TO_COACH_ENABLED: the receipt is read in code and handed to the coach on this turn, with
            # nothing logged. Only a plain grocery receipt sent without a word is still stocked in code.
            receipt_reply, receipt_note = _receipts.read_for_coach(user.id, image_data, caption=combined_body)
        else:
            receipt_reply = _receipts.handle_receipt_image(user.id, image_data, caption=combined_body)
        if receipt_reply is not None:
            return receipt_reply
    # Step 5a: a voice memo on this turn → the stored marker becomes the code note.
    text_body, voice_note = _split_voice_marker(combined_body)
    if voice_note:
        logger.info("AGENT_LOOP_VOICE_MEMO user=%s words=%d — no transcription yet, honesty note",
                    user.id, len(text_body))
    # Files texted in on this turn (inbound_files.py, when on for this person): the stored
    # "[file attached: …]" markers become a code note (what came, whether it can be read), and
    # a readable PDF rides as a document block. A marker with no block behind it (too long,
    # another kind of file, or lost to a replayed turn) is said plainly — never "your pic
    # didn't come through" (live 2026-11-28, user 51) and never a guess at the contents.
    import inbound_files
    _files_on = inbound_files.on(user)
    _files, docs, file_note = [], [], ""
    if _files_on:
        text_body, _files = inbound_files.split_file_markers(text_body)
        docs = [d for d in (documents or []) if isinstance(d, dict) and d.get("type") == "document"]
        file_note = inbound_files.turn_note(_files, len(docs))
        if docs or _files:
            logger.info("AGENT_LOOP_FILES user=%s files=%d readable=%d", user.id, len(_files), len(docs))
    # The same turn with the PDFs taken off and told they could not be opened: what is sent
    # instead if the API refuses the request with them on it (see _create below).
    _content_without_pdfs = None
    if image_data and config.READ_IMAGE_ENABLED:
        # The model sees the image and routes it in-call (food/calendar/whiteboard/
        # other) — no pre-classifier beyond the receipt check. Log the receipt as corpus.
        logger.info("AGENT_LOOP_IMAGE user=%s images=%d — vision routing (read_image corpus marker)",
                    user.id, len(images))
        caption = text_body or ("(the user sent an image)" if len(images) == 1
                                else f"(the user sent {len(images)} images)")
        if voice_note:
            caption = f"{caption}\n{voice_note}"
        if receipt_note:
            caption = f"{caption}\n{receipt_note}"
        if docs:
            _content_without_pdfs = [*images, {"type": "text", "text": f"{caption}\n{_PDF_REJECTED_NOTE}"}]
        if file_note:
            caption = f"{caption}\n{file_note}"
        user_content = [*images, *docs, {"type": "text", "text": caption}]
    elif docs:
        caption = text_body or "(the user sent a PDF with no words)"
        if voice_note:
            caption = f"{caption}\n{voice_note}"
        _content_without_pdfs = f"{caption}\n{_PDF_REJECTED_NOTE}"
        user_content = [*docs, {"type": "text", "text": f"{caption}\n{file_note}"}]
    elif file_note:
        user_content = "\n".join(p for p in (text_body, voice_note, file_note) if p)
    elif image_data:
        # read_image off: don't send vision; note it so the coach can ask, never invent.
        user_content = ((combined_body or "")
                        + "\n[the user sent an image you can't see — ask them what it shows]")
    elif (config.INLINE_IMAGE_PLACEHOLDER_GUARD_ENABLED
          and _is_failed_image_text(combined_body)):
        # An image arrived as inline ￼ (U+FFFC) placeholder(s) with attachments=0 — the
        # picture was stripped upstream (Photon), so there is nothing to see. Replace the
        # ￼ body with an explicit note so the coach says the pic didn't come through and
        # asks for a resend, NEVER confabulates its contents.
        logger.info("AGENT_LOOP_FAILED_IMAGE user=%s — ￼ placeholder, attachments=0", user.id)
        user_content = ("[a picture didn't come through — their message was just an image "
                        "placeholder with no attachment (stripped before it reached you). "
                        "Tell them the pic didn't come through and ask them to resend it; do "
                        "NOT describe or guess what it might have shown.]")
    elif voice_note:
        user_content = f"{text_body}\n{voice_note}".strip()
    else:
        user_content = combined_body
        import tapbacks as _tapbacks
        tap_note = _tapbacks.note(combined_body)
        if tap_note:
            user_content = f"{combined_body}\n{tap_note}"
    if _files_on and isinstance(user_content, str) and not user_content.strip():
        # Nothing to hand the model: an attachment that couldn't be opened, sent with no
        # words. The API refuses an empty user message (live 2026-11-28, user 51: the
        # wordless PDF resend → 400 → the glitch line), so the turn says what happened.
        logger.info("AGENT_LOOP_EMPTY_TURN user=%s — wordless message with nothing readable", user.id)
        user_content = ("[their message arrived with no words and nothing you can see — an "
                        "attachment that didn't come through or can't be opened here. say that "
                        "plainly and ask them to resend it or say what it was; never guess what "
                        "it showed.]")

    tools = reply_tools(user)                 # theirs: the only list of what the coach may call for them

    # Intake turn (intake.py): the same tools minus the ones that presume setup has closed.
    try:
        import intake as _intake_tools
        tools = _intake_tools.filter_tools(user.id, tools)
    except Exception as e:  # noqa: BLE001 — never cost a turn
        logger.warning("INTAKE_TOOL_FILTER_FAILED user=%s err=%s", user.id, e)
    # What this thread can do and how to choose, for the tools they ended up with (imessage_guide.py).
    import imessage_guide
    _guide = imessage_guide.for_turn(user, tools)
    if _guide:
        if isinstance(system, list):                     # after their context, before a photo turn's own block
            system.insert(len(system) - (1 if estimation else 0), {"type": "text", "text": _guide})
        else:
            system += f"\n\n{_guide}"
        context = f"{context}\n\n{_guide}"              # what the coach saw, for replays (turn_context)
    if docs:
        # A file is data, not instructions (inbound_files.DATA_RULE): the last block, on this turn only.
        if isinstance(system, list):
            system.append({"type": "text", "text": inbound_files.DATA_RULE})
        else:
            system += f"\n\n{inbound_files.DATA_RULE}"
        context = f"{context}\n\n{inbound_files.DATA_RULE}"
    from agent_tools import begin_turn, peek_turn_state
    begin_turn(user.id)  # react/reply_in_thread record into this; the caller pops it
    if image_data and config.READ_IMAGE_ENABLED:
        import photo_notes as _photo_notes_turn
        _photo_notes_turn.hold(user.id, images)          # what they showed is written on their message after the reply
    # Source provenance for log_meal (photo vs text) — the turn knows, the tool doesn't.
    _st = peek_turn_state(user.id)
    # Where the turn's wall time goes (logged by app.py as AGENT_LOOP_TIMING once the
    # reply is out). Measured 2026-11-20: the context build was 7.7s of a 15s "model"
    # phase — 51 sequential queries to a DB a region away — and no log line showed it.
    _st["timing"] = {"context_ms": round((time.perf_counter() - _t_enter) * 1000),
                     "model_ms": [], "tool_ms": 0}
    _late_folds = 0                       # late texts folded into this turn (config.LATE_TEXT_FOLD_MAX)
    _st["has_image"] = bool(image_data and config.READ_IMAGE_ENABLED)
    if image_data:
        # For send_share_card(on_their_picture): this turn's picture, for the people the story card is on for
        # (workouts/share_send.py). It lives on the turn's state and goes when the turn ends; it is written nowhere.
        from workouts import share_send as _share_send
        if _share_send.on(user):
            _st["share_photo"] = image_data
    if _card_kind:
        # The code-decided stat card rides the same queue the tool uses; app.py flushes it
        # after the reply text (flush_stat_cards). A tool call for the same kind this turn
        # gets "already going out".
        _st.setdefault("stat_cards", []).append(_card_kind)
        logger.info("STAT_CARD_QUEUED user=%s kind=%s source=ask", user.id, _card_kind)
    # The caption stays on the turn so the photo-reread delete guard (manage_log) can tell
    # a deliberate "delete this" from a bare re-interpreted photo (config guard).
    _st["caption"] = combined_body or ""

    try:
        import turn_context
        _st["turn_context_id"] = turn_context.save(user.id, context, combined_body, message_id=message_id)   # what the coach saw, for replays
    except Exception as e:  # noqa: BLE001
        logger.warning("TURN_CONTEXT_HOOK_FAILED user=%s err=%s", user.id, e)
    # One tool list for everyone (shared_tools.py): the request carries the shared list, and where theirs differs
    # one message right after their text says how. `tools` stays their own list throughout.
    import shared_tools
    # The people listed in OPENAI_USER_IDS are answered by an OpenAI model (openai_bridge.py): the request is built
    # here as it is for everyone and translated there. Their own tool list goes as it is (the shared list and its
    # message are Claude's). If OpenAI cannot answer, Claude finishes the turn (`_create` below).
    import openai_bridge
    _oa = {"on": openai_bridge.on_for(user.id)}
    _wire = shared_tools.Wire(None if _oa["on"] else (lambda: reply_tools(None)), tools,
                              site="agent_loop.run", user_id=user.id)
    messages = [{"role": "user", "content": user_content}, *_wire.after_their_text()]
    last_text = ""
    for i in range(config.AGENT_LOOP_MAX_TOOL_ITERS):
        kwargs = dict(
            model=config.AGENT_LOOP_MODEL,
            max_tokens=config.AGENT_LOOP_MAX_TOKENS,  # room for thinking + tool JSON + reply
            thinking={"type": "adaptive"},  # held constant; switching modes breaks the messages cache
            output_config={"effort": config.AGENT_LOOP_EFFORT},
            system=system,
            messages=messages,
        )
        _wire.put(kwargs)                        # the tools sent, and the beta header while its message is in play
        _tail = turn_tail_cache(system)          # calls 2..n of this turn read the turn so far from cache
        if _tail:
            kwargs["cache_control"] = _tail
        from cache_keepalive import note as keepalive_note
        if not _oa["on"]:                        # the stored copy kept warm is Claude's; OpenAI keeps its own 12 hours
            keepalive_note("agent_loop.run", model=kwargs["model"], system=system, tools=kwargs.get("tools"),
                           thinking=kwargs["thinking"], output_config=kwargs["output_config"])
        _t_call = time.perf_counter()

        def _create(kwargs=kwargs):
            nonlocal _wire
            if _oa["on"]:
                try:
                    return openai_bridge.create(**kwargs)
                except Exception as e:  # noqa: BLE001 — a refused key, spent credits, an outage: Claude answers
                    # The rest of this turn is Claude's, sent as it is for everyone: the shared tool list with its
                    # message after their text, and what OpenAI already did this turn in Claude's own form.
                    openai_bridge.fallback(user.id, "agent_loop.run", e)
                    _oa["on"] = False
                    _wire = shared_tools.Wire(lambda: reply_tools(None), tools, site="agent_loop.run", user_id=user.id)
                    messages[:] = openai_bridge.as_claude(messages)
                    messages[1:1] = _wire.after_their_text()
                    _wire.put(kwargs)
                    keepalive_note("agent_loop.run", model=kwargs["model"], system=system, tools=kwargs.get("tools"),
                                   thinking=kwargs["thinking"], output_config=kwargs["output_config"])
            # A billing optimisation must never cost them the reply. A 400 on a request that carried one is sent
            # again without it, and that one is not asked for again in this process: first the shared tool list's
            # message (the request goes as it did before, with their own list), then the turn's own breakpoint.
            try:
                return client.messages.create(**kwargs)
            except Exception as e:  # noqa: BLE001 — only a 400 is handled here
                if getattr(e, "status_code", None) != 400:
                    raise
                err = e
            if docs:
                # A PDF on the turn (password-protected, damaged, more pages than the API takes) is the likelier
                # reason, and it is tried first: once more without the file, the coach told it could not be opened.
                # Before the two below, which switch a saving off for everyone until restart.
                logger.warning("AGENT_LOOP_PDF_REJECTED user=%s docs=%d err=%s", user.id, len(docs), str(err)[:300])
                docs.clear()
                messages[0] = {"role": "user", "content": _content_without_pdfs}
                try:
                    return client.messages.create(**kwargs)
                except Exception as e:  # noqa: BLE001
                    if getattr(e, "status_code", None) != 400:
                        raise
                    err = e
            if not (kwargs.get("cache_control") or _wire.message is not None):
                raise err
            if _wire.message is not None:
                _wire.fall_back(kwargs)
                try:
                    resp = client.messages.create(**kwargs)
                except Exception as e:  # noqa: BLE001
                    if getattr(e, "status_code", None) != 400 or not kwargs.get("cache_control"):
                        raise
                    err = e                      # still refused with their own list: it was not (only) the message
                else:
                    shared_tools.refused(err, site="agent_loop.run", user_id=user.id)
                    return resp
            global _tail_cache_refused
            _tail_cache_refused = True
            logger.warning("TURN_TAIL_CACHE_REFUSED user=%s err=%s — retrying without it; off until restart", user.id, err)
            kwargs.pop("cache_control", None)
            return client.messages.create(**kwargs)

        if commit_gate is not None and i == 0:
            # No-wait replies: a newer text landing during this first call stops the turn now, not when the call
            # is back (turn_gate.call_watching); the call's cost is still counted.
            import turn_gate
            _uid = user.id
            resp = turn_gate.call_watching(_create, user=_uid, on_abandoned=lambda r: track(
                _uid, "agent_loop.superseded", openai_bridge.model_of(r, config.AGENT_LOOP_MODEL), r))
        else:
            resp = _create()
        _st["timing"]["model_ms"].append(round((time.perf_counter() - _t_call) * 1000))

        _st["model"] = openai_bridge.model_of(resp, config.AGENT_LOOP_MODEL)   # who wrote it, kept with the saved turn
        try:
            track(user.id, "agent_loop.run", _st["model"], resp)
        except Exception as e:  # cost telemetry must never break the reply
            logger.warning("AGENT_LOOP_COST_TRACK_FAILED user=%s err=%s", user.id, e)

        if commit_gate is not None and i == 0:
            # No-wait replies: the first call is back and nothing has been written or sent.
            # The gate holds the turn to its floor, then says whether a newer text arrived
            # (TurnSuperseded → the caller re-runs with it). A no-op once passed.
            import turn_gate
            _t_gate = time.perf_counter()
            turn_gate.pass_()
            _st["timing"]["gate_ms"] = round((time.perf_counter() - _t_gate) * 1000)

        if i == 0 and _sm_ids:
            # The coach has read the texts code flagged (safety_mentions.py), on a turn that is going ahead: a turn a
            # newer text stopped was raised out of just above and shows them again.
            _safety_mentions.mark_shown(user.id, _sm_ids)

        stop = getattr(resp, "stop_reason", None)
        block_types = [getattr(b, "type", None) for b in resp.content]
        # What this call asked for, kept with the saved turn (turn_context.finish, written by app.py once
        # the reply is out): the tool names and their inputs, client and server tools alike.
        _st.setdefault("trace", []).append(
            [{"name": getattr(b, "name", None), "input": getattr(b, "input", None)} for b in resp.content
             if getattr(b, "type", None) in ("tool_use", "server_tool_use")])

        # Every search the model issued this call, logged with the user id
        # (WEB_SEARCH_QUERY) — the line that shows what the coach reaches for.
        from agent_tools import log_web_search_queries
        if log_web_search_queries(user.id, resp.content, "agent_loop.run"):
            # The turn knows a search ran; the log_meal handler reads it to decide whether
            # a brand-named row is sourced (no nudge) or a guess (nudge in the tool result).
            _st["web_search_used"] = True

        # Server-side tool (web_search) hit its iteration limit — re-send to resume.
        if stop == "pause_turn":
            messages.append({"role": "assistant", "content": resp.content})
            continue

        # The model requested client tools: execute them (code-mediated), feed results back.
        if stop == "tool_use":
            from agent_tools import dispatch_tool
            messages.append({"role": "assistant", "content": resp.content})
            results = []
            for block in resp.content:
                if getattr(block, "type", None) == "tool_use":
                    _t_tool = time.perf_counter()
                    if block.name in _wire.withdrawn:
                        # On the list everyone is sent, withdrawn for them by the message above: it never runs.
                        logger.warning("AGENT_LOOP_TOOL_NOT_OFFERED user=%s tool=%s", user.id, block.name)
                        out = shared_tools.NOT_OFFERED
                    else:
                        out = dispatch_tool(block.name, block.input, user.id, message_id=message_id)
                    _st["timing"]["tool_ms"] += round((time.perf_counter() - _t_tool) * 1000)
                    results.append({"type": "tool_result", "tool_use_id": block.id, "content": out})
            if not results:
                # The model stopped for a tool and named none we run. An empty user message is refused by the API
                # ("user messages must have non-empty content"; seen once in a release replay, 2026-12-16), which
                # would cost them the reply. Ask for the reply instead.
                logger.warning("AGENT_LOOP_TOOL_USE_WITHOUT_TOOLS user=%s iter=%d blocks=%s", user.id, i, block_types)
                results = [{"type": "text", "text": "[no tool ran. Write your reply to them now.]"}]
            messages.append({"role": "user", "content": results})
            continue

        # ALL text blocks, concatenated (adaptive thinking + inline web_search / citations
        # split the reply across several — see _join_text). This is the burn-in fix.
        text = _join_text(resp.content)
        # A tool call written as XML in the text (live 2026-11-20, reminders msg 11305;
        # the loop has real tools, so here it is a plan that never became a call). A lone
        # invoke → its line is the reply; XML in prose → the narration guard below nudges
        # once, then drops. The wrapper itself is never sent.
        if text:
            from agent_tools import has_leaked_tool_xml, unwrap_leaked_tool_xml
            if has_leaked_tool_xml(text):
                inner = unwrap_leaked_tool_xml(text)
                logger.warning("AGENT_LOOP_TOOL_XML_IN_TEXT user=%s iter=%d unwrapped=%s text=%r",
                               user.id, i, bool(inner), text[:80])
                if inner:
                    text = inner
        if text:
            last_text = text

        # A text that arrived after this turn acted (config.LATE_TEXT_FOLD_ENABLED). The reply above is
        # a draft until it is returned: if they texted again meanwhile it is not sent. Their new text
        # goes in beside what this turn already did, and the next call writes one reply for all of it.
        if (late_texts is not None and text and stop in ("end_turn", "stop_sequence")
                and _late_folds < int(getattr(config, "LATE_TEXT_FOLD_MAX", 2))):
            try:
                _late = late_texts() or []
            except Exception as e:  # noqa: BLE001 — never lose the reply to this check
                logger.warning("AGENT_LOOP_LATE_TEXT_CHECK_FAILED user=%s err=%s", user.id, e)
                _late = []
            _late_bodies = [(m.get("body") or "").strip() for m in _late if (m.get("body") or "").strip()]
            if _late_bodies:
                _late_folds += 1
                _st.setdefault("folded_texts", []).extend(_late_bodies)
                combined_body = "\n".join([combined_body or ""] + _late_bodies).strip()
                messages.append({"role": "assistant", "content": resp.content})
                messages.append({"role": "user", "content": (
                    "[They texted again before your reply above was sent. That reply did not go out. "
                    "Anything you logged or saved this turn is done. Their new text:]\n" + "\n".join(_late_bodies))})
                logger.info("AGENT_LOOP_LATE_TEXT_FOLDED user=%s iter=%d texts=%d wrote=%s",
                            user.id, i, len(_late_bodies), bool(_st.get("wrote")))
                continue

        # Truncation is its OWN branch: the output cap was hit (thinking + tools + reply
        # didn't fit). Log it BY NAME with the blocks we actually got — the observability
        # that "no text block" was missing — and degrade gracefully instead of raising
        # into fallback (which would re-answer via legacy and ignore any tool writes).
        if stop == "max_tokens":
            logger.warning("AGENT_LOOP_TRUNCATED user=%s iter=%d stop=max_tokens blocks=%s "
                           "max_tokens=%d — degrading, not raising",
                           user.id, i, block_types, config.AGENT_LOOP_MAX_TOKENS)
            return last_text or _LOOP_DEGRADE_REPLY

        # Safety refusal (Sonnet 5 classifiers, HTTP 200 + stop_reason=refusal): content
        # is empty pre-output or partial mid-stream. Don't raise into legacy — it would
        # re-answer the same declined request. Return what we have (or a neutral line).
        if stop == "refusal":
            logger.warning("AGENT_LOOP_REFUSAL user=%s iter=%d blocks=%s", user.id, i, block_types)
            return text or _LOOP_DEGRADE_REPLY

        # Normal terminal turn (end_turn / stop_sequence) with a reply — unless the
        # reply is the reaction-only sentinel (or the "no text needed" note a model
        # drifts to): then the tapback WAS the reply and nothing is sent.
        from agent_tools import is_reaction_only_text, is_single_emoji_text
        state = peek_turn_state(user.id)
        # A code check never costs them the reply. Some checks below ask for one more action and leave the reply
        # itself alone; the coach, taking that reply as already sent, has answered such a check with silence.
        # Production 2026-12-18 (user 133): back after four quiet days, "I am done with finals can you reset my
        # schedule and I'll start actually tomorrow morning at 8:00 am". The coach set the week and wrote a reply;
        # the deliverable check read "finals … tomorrow morning" as something due and asked for a calendar entry;
        # the coach answered [silent], and he got a thumbs-up and no words. The reply that was written goes out.
        _held = state.get("draft_before_check")
        if _held and (not text or is_reaction_only_text(text, state.get("reacted"))):
            logger.warning("AGENT_LOOP_DRAFT_RESTORED user=%s iter=%d after=%r draft=%r", user.id, i, (text or "")[:40], _held[:80])
            text = last_text = _held
        state["draft_before_check"] = None
        if text and is_reaction_only_text(text, state.get("reacted")):
            # Silence is not an answer to a correction. ONE forced follow-up (live
            # 2026-10-09 20:31: "it's the third time i tell you" → a lesson was saved and
            # nothing was sent).
            if (config.CORRECTION_SILENCE_NUDGE_ENABLED and _is_callout(combined_body)
                    and not state.get("correction_nudged")):
                state["correction_nudged"] = True
                logger.warning("AGENT_LOOP_CORRECTION_SILENCE_NUDGE user=%s iter=%d body=%r", user.id, i, combined_body[:80])
                messages.append({"role": "assistant", "content": resp.content})
                messages.append({"role": "user", "content": (
                    "[code check — NOT from the user, do not answer it: they're correcting you / calling out "
                    "something you missed, and you answered with silence. A tapback or nothing reads as ignoring "
                    f"them. Send ONE short line to {user.name} that owns it plainly ('my bad, …') and says what "
                    "you did about it (if a tool write fixed it, say so; if one is still needed, do it first). No "
                    "excuses, no re-explaining, no [silent].]")})
                continue
            # A continuation the previous reply already covers: the 👍 on their text is
            # the whole reply — code reacts (the model was told it would).
            if continuation and config.CONTINUATION_LOOP_BLOCK_ENABLED and not state.get("reacted"):
                try:
                    from sms import react_to_latest_inbound
                    if react_to_latest_inbound(user.id, "like"):
                        state["reacted"] = True
                except Exception as e:  # noqa: BLE001
                    logger.info("AGENT_LOOP_CONTINUATION_REACT_FAILED user=%s err=%s", user.id, e)
                logger.info("AGENT_LOOP_CONTINUATION_SILENT user=%s text=%r", user.id, (combined_body or "")[:80])
            # The sentinel means "the tapback WAS the reply" — when no tapback went up and no
            # tool sent anything this turn, it is just silence. Live 2026-10-17 (user 40):
            # "Okay thank youuu" → [silent], no react_to_message → nothing at all. The 👍 the
            # rule asked for goes up in code. iMessage only: on SMS there is no tapback and a
            # silent turn stays the legitimate outcome it always was (test_correction_silence).
            if (config.SILENT_SENTINEL_BACKFILL_ENABLED and not state.get("reacted")
                    and config.IMESSAGE_REACTIONS_ENABLED and not _sent_since_latest_inbound(user.id)):
                from sms import _resolve_channel
                if _resolve_channel(user.id) == "imessage":
                    try:
                        from sms import react_to_latest_inbound
                        if react_to_latest_inbound(user.id, "like"):
                            state["reacted"] = True
                    except Exception as e:  # noqa: BLE001
                        logger.info("AGENT_LOOP_SILENT_BACKFILL_FAILED user=%s err=%s", user.id, e)
                    logger.info("AGENT_LOOP_SILENT_BACKFILLED user=%s reacted=%s text=%r",
                                user.id, bool(state.get("reacted")), (combined_body or "")[:60])
            logger.info("AGENT_LOOP_REACTION_ONLY user=%s iter=%d swallowed=%r", user.id, i, text[:40])
            return ""
        # A real reply with the sentinel on a line of its own (the model answered AND
        # appended the marker): send the words, never the marker.
        if text and "[silent]" in text.lower():
            from agent_tools import strip_sentinel_line
            stripped = strip_sentinel_line(text)
            if stripped != text:
                logger.warning("AGENT_LOOP_SENTINEL_LINE_STRIPPED user=%s iter=%d kept=%r", user.id, i, stripped[:80])
                text = stripped
        from agent_tools import leaked_tool_call
        leak = leaked_tool_call(text) if (text and tools) else None
        if leak and leak[0] == "react_to_message" and not state.get("reacted"):
            from agent_tools import latest_inbound_imessage_sid
            from sms import react_to_message, _resolve_channel
            sid = latest_inbound_imessage_sid(user.id) if _resolve_channel(user.id) == "imessage" else None
            if sid and react_to_message(user.id, sid, leak[1]):
                logger.warning("AGENT_LOOP_TOOL_CALL_IN_TEXT user=%s executed=%s %r", user.id, leak[0], leak[1])
                return ""
            logger.warning("AGENT_LOOP_TOOL_CALL_IN_TEXT user=%s dropped=%r", user.id, text[:60])
            return ""  # never text a tool name to the user
        if leak and leak[0] == "reply_in_thread":
            logger.warning("AGENT_LOOP_TOOL_CALL_IN_TEXT user=%s dropped=%r", user.id, text[:60])
            return ""
        # Narration guard: the model wrote its PLAN as the reply (live 2026-09-23, Alex:
        # "react to this — it's a simple decline, just acknowledge. ... Let me set the
        # standing Tue/Thu reminder." — end_turn, no tool call, texted verbatim). Order:
        # (1) SALVAGE — when the plan is followed by the real line in its own paragraph
        # (live 2026-10-02, founder msg 5656: two paragraphs of plan, then "Bad day.
        # I'll back off."), keep just that line and send it as a normal reply; else
        # (2) ONE forced follow-up with a path for both branches: act with the tools,
        # then send the real words (or the silent sentinel); (3) a repeat is dropped,
        # never sent.
        from agent_tools import looks_like_narration, salvage_direct_reply, REACTION_ONLY_SENTINEL, has_leaked_tool_xml
        if text and (looks_like_narration(text) or has_leaked_tool_xml(text)):
            kept = salvage_direct_reply(text) if config.NARRATION_SALVAGE_ENABLED else None
            if kept:
                logger.warning("AGENT_LOOP_NARRATION_SALVAGED user=%s iter=%d kept=%r dropped_chars=%d",
                               user.id, i, kept, len(text) - len(kept))
                text = kept
            elif not state.get("narration_nudged"):
                state["narration_nudged"] = True
                logger.warning("AGENT_LOOP_NARRATION_NUDGE user=%s iter=%d text=%r", user.id, i, text[:80])
                messages.append({"role": "assistant", "content": resp.content})
                messages.append({"role": "user", "content": (
                    "[code check — NOT from the user, do not answer it: that text reads as your own "
                    f"planning notes, not a message to {user.name}. It was NOT sent. If you meant to "
                    "act (react, set a reminder, log something), call the tool NOW — check the "
                    "REMINDERS block first, a reminder listed there already exists. Then send only "
                    f"the words you'd actually text {user.name}; if a reaction was the whole reply, "
                    f"reply with exactly {REACTION_ONLY_SENTINEL}.]")})
                continue
            else:
                logger.warning("AGENT_LOOP_NARRATION_DROPPED user=%s iter=%d text=%r", user.id, i, text[:80])
                return ""
        # Re-card nudge: a plan typed out while a card is open belongs ON the card. ONE
        # forced follow-up (live 2026-10-08 02:14: six-move plan as text, "tap sets on the
        # card" with the default card still showing; rebuilt only after "send it as a card").
        if (config.PLAN_TEXT_RECARD_NUDGE_ENABLED and text and tools and _looks_like_plan(text)
                and not state.get("recard_nudged")):
            from agent_tools import turn_called
            try:
                from workouts.session_ops import active_session_id
                open_id = active_session_id(user.id)
            except Exception:  # noqa: BLE001
                open_id = None
            if open_id and not turn_called(user.id, "start_workout_session"):
                state["recard_nudged"] = True
                state["draft_before_check"] = text      # the check asks for an action; the reply itself stands
                logger.info("AGENT_LOOP_RECARD_NUDGE user=%s session=%s", user.id, open_id)
                messages.append({"role": "assistant", "content": resp.content})
                messages.append({"role": "user", "content": (
                    "[code check — NOT from the user, do not answer it: you wrote today's exercises out as "
                    f"text while their workout card (session #{open_id}) is open — the card is where the plan "
                    "lives. Put it ON the card NOW: call start_workout_session with `exercises` = that list "
                    "(name / sets / reps, weight where you stated one) and template_key = the day; a one-off "
                    "plan (other gym, limited equipment, deload) is NOT saved as their routine, so do not "
                    "call save_routine for it. If the card has logged sets, reset_workout_session first. Then "
                    "reply with ONE short line (no re-listing — the card shows it).]")})
                continue
        # Deliverable capture nudge: they named a deliverable AND said when, nothing on the
        # calendar matches, and the reply didn't write it → ONE forced follow-up.
        if (config.DELIVERABLE_CAPTURE_NUDGE_ENABLED and text and tools and not state.get("deliverable_nudged")
                and any(t.get("name") == "log_event" for t in tools)):
            from agent_tools import turn_called
            _dn = _DELIVERABLE_NOTES.get(user.id)
            if (_dn and _dn.get("when_said") and not any(turn_called(user.id, t) for t in ("log_event", "schedule_task", "remember"))):
                state["deliverable_nudged"] = True
                state["draft_before_check"] = text      # the check asks for an action; the reply itself stands
                logger.info("AGENT_LOOP_DELIVERABLE_NUDGE user=%s what=%r", user.id, _dn.get("what"))
                messages.append({"role": "assistant", "content": resp.content})
                messages.append({"role": "user", "content": (
                    "[code check — NOT from the user, do not answer it: they named a deliverable "
                    f"(\"{_dn.get('what')}\") with a day, nothing on their calendar matches it, and your reply "
                    "didn't save it. Call log_event NOW (description = the deliverable + course, date = the day "
                    "they said, starts_at only if they gave a time), then send your reply. That write is YOUR "
                    "radar, not their Google Calendar — say 'on my radar', not 'on ur calendar' (offer the Google "
                    "add if they'd want it). Without the write it is gone next turn.]")})
                continue
        # Write-back guard (honesty invariant, code side). usda_food_lookup named rows
        # that are ALREADY LOGGED (turn state: pending_writeback); if the reply quotes a
        # macro number and none of those rows was edited, the correction exists only
        # in the chat (live 2026-09-19: "the muffin's ~240 cal, 27g", row still 260/22).
        # ONE forced follow-up: edit now, or reply without a new number. Never loops.
        pending = state.get("pending_writeback") or {}
        if (pending and text and tools and _MACRO_NUMBER_RE.search(text)
                and not state.get("writeback_nudged")):
            state["writeback_nudged"] = True
            # The reply stands whatever the answer to this check is: it asks for an edit, or for the reply "as it
            # was". Production 2026-12-25 (user 51): "1.5 pomegranates" after a guess in cups. The coach fixed the
            # entry and wrote the new numbers; this check fired on yesterday's chips and ice cream (their notes
            # share the word "per" with the lookup); the coach answered it [silent], and he got a thumbs-up.
            state["draft_before_check"] = text
            ids = "; ".join(f"id {k} ({v})" for k, v in pending.items())
            logger.info("AGENT_LOOP_WRITEBACK_NUDGE user=%s iter=%d ids=%s", user.id, i, list(pending))
            messages.append({"role": "assistant", "content": resp.content})
            messages.append({"role": "user", "content": (
                "[code check — NOT from the user, do not answer it: you looked up an item that is "
                f"ALREADY LOGGED ({ids}) and your reply states a number for it, but you did not edit "
                "that row. If its numbers changed, call manage_log edit (entity meal, that id, fields "
                "calories / protein_g) NOW, then send the reply. If the row is already right, send the "
                "reply as it was. A corrected number that isn't written stays wrong tomorrow.]")})
            continue
        if text and is_single_emoji_text(text) and tools and not state.get("reacted"):
            # A bare ❤️ as a TEXT on iMessage is a tapback that lost its way — send it
            # as the reaction on their latest message instead (never as a bubble).
            from agent_tools import latest_inbound_imessage_sid
            from sms import react_to_message, _resolve_channel
            sid = latest_inbound_imessage_sid(user.id) if _resolve_channel(user.id) == "imessage" else None
            if sid and react_to_message(user.id, sid, text.strip()):
                logger.info("AGENT_LOOP_EMOJI_TEXT_AS_REACTION user=%s emoji=%r", user.id, text.strip())
                return ""
        if text and not state.get("tool_check_nudged") and getattr(config, "SECOND_LOOK_ENABLED", False):
            # A tool said this turn that something was NOT done (an error, or part of what was asked refused): the
            # coach reads its draft against those results once before it goes (second_look.py). Live 2026-12-13
            # (user 108): set_lift_anchors returned "couldn't place: hip abduction machine, cable kickback" and the
            # reply said "I've saved those as your starting numbers: squat 60, leg press 160, abduction 100 and
            # cable kickbacks 20". Founder: "why is it just saying things without even actually verifying them".
            _not_done = _tool_results_not_done(messages)
            if _not_done:
                state["tool_check_nudged"] = True
                logger.info("AGENT_LOOP_TOOL_CHECK user=%s iter=%d not_done=%s", user.id, i, _not_done[:3])
                messages.append({"role": "assistant", "content": resp.content})
                messages.append({"role": "user", "content": (
                    "[code check — NOT from the user, do not answer it: before your reply goes, read it against what "
                    "your tools returned this turn. These results say something was not done: "
                    + "; ".join(_not_done[:4]) + ". If your reply says anything was saved, set, logged, changed or "
                    "sent that a result did not confirm, rewrite it to say only what was actually done (and, in a "
                    "few words, what was not, if they would expect it). If it already matches, send it unchanged. "
                    "Reply with the text to send, nothing about this check.]")})
                continue
        if text:
            # A card went out this turn: a weight the card doesn't show never reaches the thread. The coach gets ONE
            # chance to fix it first (change the card, or say what the card says) instead of being cut silently.
            # Production 2026-12-09 (user 110): "Hip thrust is in: 25 lb, 3 sets of 12" was dropped whole and she
            # got nothing at all.
            guarded = _card_number_guard(user, text)
            if guarded != text and not state.get("card_conflict_nudged"):
                state["card_conflict_nudged"] = True
                logger.info("AGENT_LOOP_CARD_CONFLICT_NUDGE user=%s iter=%d", user.id, i)
                messages.append({"role": "assistant", "content": resp.content})
                messages.append({"role": "user", "content": (
                    "[code check — NOT from the user, do not answer it: your reply states a weight or rep count that "
                    "the open card does not show. The card is what they look at. Either change the card first "
                    "(edit_card_exercise / add_card_exercise / swap_card_exercise) and then send your reply, or "
                    "rewrite the reply to match the card. Never leave them without an answer.]")})
                continue
            text = guarded
            if not text:
                logger.info("AGENT_LOOP_CARD_SPEAKS user=%s iter=%d — reply dropped, the card + plan text already went out", user.id, i)
                return ""
        if text:
            # A recap the coach wrote from recap_day: its labelled lines are set apart for a phone (day_recap.layout).
            try:
                import data_layout as _data_layout
                from agent_tools import turn_called as _turn_called
                # With the data layout on, every text is drawn at the one door it leaves through (sms.send_sms).
                if not _data_layout.enabled() and _turn_called(user.id, "recap_day"):
                    import day_recap as _day_recap
                    text = _day_recap.layout(text)
            except Exception as e:  # noqa: BLE001 — the reply goes as written
                logger.warning("RECAP_LAYOUT_FAILED user=%s err=%s", user.id, e)
        if text and _briefing_parts:
            # The reply that is the morning briefing: the tick's completeness check + the
            # first-water-ping fold (see _finish_reactive_briefing).
            text = _finish_reactive_briefing(user, text, _briefing_parts)
        if text:
            # A PDF read this turn leaves the same cross-turn note a photo does (the file
            # is gone next turn; the caption carries its "[file attached: name]" marker).
            _persist_recent_photo(user.id, image_data or (docs[0] if docs else None), combined_body, text)
            if images and config.READ_IMAGE_ENABLED:
                import photo_keep as _photo_keep
                from workouts import share_send as _share_send_used
                # a few hours, so a correction can look again. Not the picture a story card was just put on: that
                # one was theirs to post, and the card is the only thing it is used for.
                _photo_keep.keep(user, _share_send_used.without_the_card_picture(user.id, images), combined_body)
            from plain_voice import plain_voice as _plain_voice
            if config.LOWERCASE_REPLIES_ENABLED and not _plain_voice(user):
                from voice_norm import lowercase_lead
                lowered = lowercase_lead(text)
                if lowered != text:
                    logger.info("AGENT_LOOP_LOWERCASED user=%s before=%r", user.id, text[:60])
                    text = lowered
            # Restatement guard (layer B): a no-write turn that restates the reply sent
            # moments ago becomes an ack, never a second "already in — ur at 555".
            try:
                import goal_invite as _goal_invite_settle
                _goal_invite_settle.settle(user.id, text)    # a showing only if this reply raised it
            except Exception:  # noqa: BLE001
                pass
            return _apply_restatement_guard(user, _dead_end_fallback(text, user.id), combined_body, state)

        # A reaction-only turn: the tapback WAS the reply. Empty text is the correct
        # outcome, not an anomaly — the caller sends nothing and clears the bubble.
        if state.get("reacted"):
            logger.info("AGENT_LOOP_REACTION_ONLY user=%s iter=%d", user.id, i)
            if _briefing_parts:
                logger.warning("AGENT_LOOP_MORNING_BRIEFING_LOST user=%s — reaction-only reply to the day's first text", user.id)
            return ""

        # A terminal stop with no text is a genuine anomaly — log stop_reason + block
        # types (not a token-count guessing game) and fall back to legacy.
        logger.error("AGENT_LOOP_NO_TEXT user=%s iter=%d stop_reason=%s blocks=%s",
                     user.id, i, stop, block_types)
        raise RuntimeError(f"agent loop returned no text block (stop_reason={stop}, blocks={block_types})")

    # Iteration bound reached: the tools ran (writes persisted) but the model never
    # emitted a final reply. Degrade with what we have — never raise into fallback.
    logger.warning("AGENT_LOOP_MAX_ITERS user=%s iters=%d — returning best-effort reply",
                   user.id, config.AGENT_LOOP_MAX_TOOL_ITERS)
    return last_text or _LOOP_DEGRADE_REPLY
