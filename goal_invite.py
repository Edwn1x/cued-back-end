"""
The goal conversation for people who are already signed up (build plan step 3.5).

Founder, 2026-12-04: "for users that are already signed up it should bring up the convo at some
point or if they dont want to have that convo at the beginning it can be pushed back to another
time or something. convenience is also key".

Someone past setup with no goal RECORD on file is invited by the coach, once, at the start of a
conversation THEY opened: the block below rides on that reply turn and tells the coach to deal
with what they texted first, then ask if they have a couple of minutes now or later. They did
say what they are going for (the sign-up form has it). The invite is about making that specific:
what it looks like for them, by when, and a plan around it.

  - now    → the coach runs the goal conversation right there (goal_dates, a normal day, what
             to start with, set_goal)
  - later  → goal_invite_answer(later, when): it comes back at that time (their next text after
             it, and a line in the heartbeat's context so a check-in can raise it)
  - no     → goal_invite_answer(no): two weeks of rest; a second no stops it for good

Shown twice with no answer, it rests for two weeks. Never while a workout is open, never on a
background tick, never for someone still in setup. State is in users.features_introduced under
"goal_invite". GOAL_INVITE_ENABLED off (or goals off) = nothing here runs.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger("cued.goal_invite")

KEY = "goal_invite"
REST_DAYS = 14
SHOWS_PER_ROUND = 2
MAX_NOS = 2
NEW_CONVERSATION_GAP = timedelta(minutes=60)     # their previous text is at least this old
PENDING_MAX_AGE = timedelta(minutes=5)           # a showing is settled by the reply to that same turn, or not at all
SKIPS_PER_ROUND = 6                              # turns it was shown and the coach kept quiet, before it rests
CARRY_DAYS = 7                                   # a yes from setup is carried this long
CARRY_SHOWS = 3                                  # … and shown on this many reply turns at most


def enabled() -> bool:
    if not getattr(config, "GOAL_INVITE_ENABLED", False):
        return False
    import goals
    return goals.enabled()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def state(user) -> dict:
    f = getattr(user, "features_introduced", None)
    s = (f or {}).get(KEY) if isinstance(f, dict) else None
    return dict(s) if isinstance(s, dict) else {}


def _save(user_id: int, new_state: dict) -> None:
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        u = session.get(User, user_id)
        if not u:
            return
        f = dict(u.features_introduced) if isinstance(u.features_introduced, dict) else {}
        f[KEY] = new_state
        u.features_introduced = f
        flag_modified(u, "features_introduced")
        session.commit()
    finally:
        session.close()


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def _times(values) -> list[datetime]:
    out = []
    for v in values or []:
        try:
            out.append(datetime.fromisoformat(v))
        except Exception:  # noqa: BLE001
            continue
    return out


def _eligible(user) -> bool:
    import goals
    return (enabled() and (user.onboarding_step or 0) >= 3 and bool(user.active)
            and not getattr(user, "opted_out", False) and goals.get(user) is None)


def _resting(st: dict, now: datetime) -> bool:
    """A 'no', or two showings with no answer, in the last REST_DAYS."""
    if st.get("nos", 0) >= MAX_NOS:
        return True
    rest_at = _times([st.get("rest_at")] if st.get("rest_at") else [])
    if rest_at and now - rest_at[0] < timedelta(days=REST_DAYS):
        return True                              # shown SKIPS_PER_ROUND times without a moment for it
    no_at = _times([st.get("no_at")] if st.get("no_at") else [])
    if no_at and now - no_at[0] < timedelta(days=REST_DAYS):
        return True
    shown = sorted(t for t in _times(st.get("shown")) if not no_at or t > no_at[0])
    if len(shown) < SHOWS_PER_ROUND:
        return False
    # The rest runs from the round's LAST showing: two showings close together, then two weeks off.
    last, before = shown[-1], shown[-SHOWS_PER_ROUND]
    return last - before < timedelta(days=REST_DAYS) and now - last < timedelta(days=REST_DAYS)


def due(session, user, now: datetime) -> bool:
    """This reply turn may carry the invite."""
    if not _eligible(user):
        return False
    st = state(user)
    if st.get("status") == "later":
        later = _times([st.get("later_at")])
        if later and now < later[0]:
            return False
    elif _resting(st, now):
        return False
    from workouts.session_ops import active_session_id
    if active_session_id(user.id) is not None:
        return False
    # The start of a conversation they opened: the text before this one is old (or there is none).
    from models import Message
    last_two = (session.query(Message.created_at)
                .filter(Message.user_id == user.id, Message.direction == "in", Message.created_at <= now)
                .order_by(Message.created_at.desc(), Message.id.desc()).limit(2).all())
    if not last_two:
        return False
    if len(last_two) == 2 and last_two[0][0] - last_two[1][0] < NEW_CONVERSATION_GAP:
        return False
    return True


def context_block(user, session, now: datetime | None = None) -> str | None:
    now = now or _utcnow()
    if not due(session, user, now):
        return None
    back = state(user).get("status") == "later"
    # They DID say what they are going for: the sign-up form has it. What is missing is what that
    # looks like for them and a plan built around it (founder, 2026-12-05: "its not that it doesnt
    # know what their goal is, because they did put one down on the form, but its more about
    # understanding what that looks like for them and setting up a plan around it").
    label = _form_goal(user)
    if label:
        known = (f"They put down {label} on the sign-up form and you have been coaching toward that. What is not on "
                 "file is what that looks like for THEM (in their words, by when) and a plan built around it.")
        example = (f"\"Btw, you put down {label} when you signed up. I want to get specific about what that looks like "
                   "for you and build the plan around it. Got a couple of minutes now, or should I check back later?\"")
        first_ask = f"what {label} actually looks like for them a few months from now, in their words"
    else:
        known = ("The sign-up form has no goal for them. What you need is what they are going for, in their words and "
                 "by when, and a plan built around it.")
        example = ("\"Btw, I want to get specific about what you're going for and build the plan around it. Got a "
                   "couple of minutes now, or should I check back later?\"")
        first_ask = "what they are going for a few months from now, in their words"
    lead = "They asked you to come back to this around now. " if back else ""
    return (
        "## THEIR GOAL, MADE SPECIFIC (not on file yet)\n"
        f"{lead}{known} Deal with what they just texted FIRST. Then, once, if this is a natural moment (not if they "
        "are upset, in a rush, or asked something that still needs a real answer), ask whether they have a couple of "
        f"minutes for it, now or later. Your words, one line, along the lines of: {example}\n"
        "Never say or imply you don't know their goal or never asked.\n"
        f"- now → run it right here: {first_ask}; goal_dates and the date with its reason; then what to start with "
        "(food, movement, sleep or training: not training by default). You already know a lot about their days from "
        "what they have logged and told you: use it, and ask about a normal day only for what you don't know. Then "
        "set_goal.\n"
        "- later → ask when, then goal_invite_answer(answer='later', when_local='YYYY-MM-DD HH:MM'). You come back then.\n"
        "- not interested → goal_invite_answer(answer='no') and drop it. Don't sell it.\n"
        "If this is not the moment, say nothing about it; it will come up again.")


def _form_goal(user) -> str | None:
    """What they ticked on the sign-up form, in plain words ('building muscle and getting stronger')."""
    raw = (getattr(user, "goal", None) or "").strip()
    if not raw:
        return None
    try:
        from onboarding_agent import GOAL_LABELS
    except Exception:  # noqa: BLE001
        GOAL_LABELS = {}
    if raw in GOAL_LABELS:
        return GOAL_LABELS[raw]
    parts = [GOAL_LABELS.get(p.strip(), p.strip().replace("_", " ")) for p in raw.split(",") if p.strip()]
    if not parts:
        return None
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]


def mark_shown(user_id: int, at: datetime | None = None) -> None:
    from models import get_session, User
    session = get_session()
    try:
        u = session.get(User, user_id)
        st = state(u) if u else {}
    finally:
        session.close()
    st["shown"] = ([_iso(t) for t in _times(st.get("shown"))] + [_iso(at or _utcnow())])[-6:]
    if st.get("status") == "later":
        st["status"] = None                      # they were brought back to it; from here it is a normal round
        st["later_at"] = None
    _save(user_id, st)


def keeps() -> bool:
    return enabled() and bool(getattr(config, "GOAL_NOT_LOST_ENABLED", False))


# Reply turns that carried the invite and have not been settled yet: user id → when it was shown.
_PENDING: dict[int, datetime] = {}
# The reply puts the invite to them. The block's own example is "Got a couple of minutes now, or should I check
# back later?"; these are the ways that gets said.
_RAISED_RE = re.compile(
    r"couple of minutes|few minutes|got (?:a|two|2) (?:minute|min|sec)|have (?:a|two|2) (?:minute|min)s?\b|get specific|"
    r"check back|come back to (?:it|this)|what (?:that|it|this) (?:actually |really )?looks like|\b(?:your|the|a) goals?\b|"
    r"a few months from now|when you signed up|on the (?:sign-?up )?form|going for", re.I)


def raised(reply: str | None) -> bool:
    """The coach actually put the goal conversation to them in this reply: a question, about that."""
    return bool(reply) and "?" in reply and bool(_RAISED_RE.search(reply))


def for_reply_turn(user, session) -> str | None:
    """The block for this reply turn. Never raises.

    As it was: every turn that carried the block counted as a showing, and two showings rest it for two weeks.
    Simulated 2026-12-05: both showings fell on "write me a launch video script" and "wait sorry got busy", the
    coach rightly said nothing about a goal, and the invite was spent without ever being made.
    With GOAL_NOT_LOST_ENABLED the showing is counted after the reply (settle), and only when the coach raised it."""
    try:
        if keeps():
            carried = carry_block(user)
            if carried:
                logger.info("GOAL_CARRY_SHOWN user=%s", user.id)
                return carried
        block = context_block(user, session)
        if block:
            if keeps():
                _PENDING[user.id] = _utcnow()
            else:
                # Counted at the turn's gate when this turn can still be thrown away (turn_gate.py).
                import turn_gate
                turn_gate.defer(lambda _uid=user.id: mark_shown(_uid))
            logger.info("GOAL_INVITE_SHOWN user=%s", user.id)
        return block
    except Exception as e:  # noqa: BLE001 — never cost a turn
        logger.warning("GOAL_INVITE_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None


def settle(user_id: int, reply: str | None) -> None:
    """After the reply to a turn that carried the invite: a showing if the coach raised it, a skip if it kept
    quiet. SKIPS_PER_ROUND skips in a row rest it like a round does. Never raises."""
    try:
        at = _PENDING.pop(user_id, None)
        if at is None or _utcnow() - at > PENDING_MAX_AGE:
            return                               # not this turn's: a turn that sent no text left it behind
        from models import get_session, User
        session = get_session()
        try:
            u = session.get(User, user_id)
            st = state(u) if u else None
        finally:
            session.close()
        if st is None:
            return
        # They answered in this same turn and the tool recorded it (later: a time still ahead; no: just now).
        later = _times([st.get("later_at")]) if st.get("status") == "later" else []
        said_no = _times([st.get("no_at")]) if st.get("status") == "no" else []
        if (later and later[0] > at) or (said_no and said_no[0] >= at - timedelta(seconds=5)):
            return
        if raised(reply):
            st["skipped"] = 0
            _save(user_id, st)
            mark_shown(user_id, at)
            logger.info("GOAL_INVITE_RAISED user=%s", user_id)
            return
        st["skipped"] = int(st.get("skipped", 0)) + 1
        if st["skipped"] >= SKIPS_PER_ROUND:
            st["rest_at"], st["skipped"] = _iso(_utcnow()), 0
        _save(user_id, st)
        logger.info("GOAL_INVITE_NOT_THE_MOMENT user=%s skipped=%s", user_id, st["skipped"])
    except Exception as e:  # noqa: BLE001
        logger.warning("GOAL_INVITE_SETTLE_FAILED user=%s err=%s", user_id, e)


# ── a yes from setup that was never saved ─────────────────────────────────────
# The coach's last text proposed a target and asked for a yes …
_PROPOSAL_RE = re.compile(
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.? \d{1,2}\b|\b\d{1,2} (?:weeks|months)\b|"
    r"\bend of (?:the )?(?:semester|quarter|term|year|summer|spring|fall|winter|[a-z]+)\b|\bby (?:spring|summer|fall|winter) break\b|"
    r"\bas the target\b|\btarget date\b", re.I)
# … and their text opens with one.
_YES_RE = re.compile(
    r"^\W*(?:yes|yea|yeah|yep|yup|ya|sure|ok|okay|k|kk|bet|sounds good|that works|works(?: for me)?|perfect|"
    r"let'?s do (?:it|that)|i'?m down|down|fine|cool|alright|aight|for sure|def(?:initely)?)\b", re.I)


def carry_from_setup(user_id: int, coach_said: str | None, they_said: str | None) -> bool:
    """Setup is ending early (they asked for a workout) with the goal talk unfinished. If the coach had just
    proposed a target and their text opens with a yes, keep both so the next reply turn can save the goal.
    Simulated 2026-12-05: "I'd aim at the end of April, April 30. … Does that work as the target?" → "yeah sure /
    wait can i get a workout card tho" → setup closed in code, nothing saved, never raised again."""
    if not keeps():
        return False
    coach_said, they_said = (coach_said or "").strip(), (they_said or "").strip()
    if not coach_said or not they_said or "?" not in coach_said:
        return False
    if not _PROPOSAL_RE.search(coach_said) or not _YES_RE.search(they_said):
        return False
    from models import get_session, User
    session = get_session()
    try:
        u = session.get(User, user_id)
        if not u:
            return False
        import goals
        if goals.get(u) is not None:
            return False
        st = state(u)
    finally:
        session.close()
    st["carry"] = {"coach": coach_said[:700], "them": they_said[:300], "at": _iso(_utcnow()), "shown": 0}
    _save(user_id, st)
    logger.info("GOAL_CARRY_KEPT user=%s", user_id)
    return True


def carry_block(user, now: datetime | None = None) -> str | None:
    """The block for a reply turn while a yes from setup is waiting to be saved; counts the showing."""
    import goals
    if not keeps() or (user.onboarding_step or 0) < 3 or goals.get(user) is not None:
        return None
    st = state(user)
    c = st.get("carry")
    if not isinstance(c, dict) or not c.get("coach"):
        return None
    now = now or _utcnow()
    at = _times([c.get("at")])
    if not at or now - at[0] > timedelta(days=CARRY_DAYS) or int(c.get("shown", 0)) >= CARRY_SHOWS:
        return None
    c["shown"] = int(c.get("shown", 0)) + 1
    st["carry"] = c
    _save(user.id, st)
    return (
        "## THEIR GOAL: AGREED IN SETUP, NOT SAVED YET\n"
        "Setup ended early because they asked for a workout, in the middle of the goal conversation.\n"
        f"You had just said: \"{c['coach']}\"\n"
        f"They answered: \"{c['them']}\"\n"
        "If that reads as a yes to the target you proposed, call set_goal NOW with it: the destination in their own "
        "words (from what they told you earlier in the thread), the date you proposed, and a first week small enough "
        "to be nearly impossible to miss. Do not ask them again. Deal with what they just texted first, then tell "
        "them in one short line that it is set.\n"
        "If it was not really a yes, leave it: the goal conversation will come up again on its own.\n"
        "Never say or imply you don't know their goal or never asked.")


LEDGER_SOURCE = "goal_invite"


def answer(user_id: int, what: str, *, when_utc: datetime | None = None) -> dict:
    from models import get_session, User
    what = (what or "").strip().lower()
    if what not in ("later", "no"):
        return {"ok": False, "error": "answer must be 'later' or 'no' (for 'now', just run the goal conversation)"}
    session = get_session()
    try:
        u = session.get(User, user_id)
        if not u:
            return {"ok": False, "error": "user not found"}
        st = state(u)
        tz_name = getattr(u, "user_timezone", None)
    finally:
        session.close()
    now = _utcnow()
    if what == "no":
        st.update(status="no", no_at=_iso(now), nos=int(st.get("nos", 0)) + 1, later_at=None)
    else:
        if when_utc is None or when_utc <= now:
            # no time given: tomorrow evening, their time
            from zoneinfo import ZoneInfo
            try:
                tz = ZoneInfo(tz_name or "America/Los_Angeles")
            except Exception:  # noqa: BLE001
                tz = ZoneInfo("America/Los_Angeles")
            local = now.replace(tzinfo=timezone.utc).astimezone(tz) + timedelta(days=1)
            when_utc = local.replace(hour=19, minute=0, second=0, microsecond=0).astimezone(timezone.utc).replace(tzinfo=None)
        st.update(status="later", later_at=_iso(when_utc))
    _save(user_id, st)
    # "Later" is a promise to come back: it goes on the ledger when there is one (commitments.py).
    import commitments
    if what == "later":
        commitments.promise(user_id, LEDGER_SOURCE, "come back to the goal talk they put off: ask if now works for the "
                            "couple of minutes it takes", when_utc)
    else:
        commitments.close_by_source(user_id, LEDGER_SOURCE, "they said no to the goal talk")
    logger.info("GOAL_INVITE_ANSWER user=%s answer=%s later_at=%s nos=%s", user_id, what, st.get("later_at"), st.get("nos"))
    return {"ok": True, "state": st}


def heartbeat_signal(user, now: datetime | None = None) -> str | None:
    """For a check-in: they said 'later' and that time has come."""
    if not _eligible(user):
        return None
    import commitments
    if commitments.enabled():
        return None                      # the ledger comes back at the time; the check-in must not do it as well
    st = state(user)
    later = _times([st.get("later_at")]) if st.get("status") == "later" else []
    now = now or _utcnow()
    if not later or now < later[0] or now - later[0] > timedelta(days=2):
        return None
    return ("## GOAL TALK THEY ASKED YOU TO COME BACK TO\nThey said to come back about their goal around now. If you "
            "speak on this tick, this is what to raise: one line asking if now works for the couple of minutes it takes.")


GOAL_INVITE_ANSWER_TOOL = {
    "name": "goal_invite_answer",
    "description": (
        "Record their answer when you asked whether they have a couple of minutes to set their goal: 'later' (with "
        "when_local if they named a time; you will be brought back to it then) or 'no' (not interested; it rests). "
        "If they said now, don't call this: run the goal conversation and set_goal."),
    "input_schema": {"type": "object", "properties": {
        "answer": {"type": "string", "enum": ["later", "no"]},
        "when_local": {"type": "string", "description": "'YYYY-MM-DD HH:MM' in their local time, when they named one"}},
        "required": ["answer"]},
}


def tools() -> list[dict]:
    return [GOAL_INVITE_ANSWER_TOOL] if enabled() else []


def handle_goal_invite_answer(user_id: int, tool_input: dict, *, message_id=None) -> str:
    if not enabled():
        return "error: not switched on"
    when = None
    raw = (tool_input.get("when_local") or "").strip()
    if raw:
        try:
            from zoneinfo import ZoneInfo
            from models import get_session, User
            session = get_session()
            try:
                u = session.get(User, user_id)
                tz = ZoneInfo((u.user_timezone if u else None) or "America/Los_Angeles")
            finally:
                session.close()
            when = datetime.strptime(raw, "%Y-%m-%d %H:%M").replace(tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
        except Exception:  # noqa: BLE001
            return "error: when_local must look like 2026-12-06 19:00"
    r = answer(user_id, tool_input.get("answer"), when_utc=when)
    if not r["ok"]:
        return f"error: {r['error']}"
    if r["state"].get("status") == "later":
        return "noted: you'll be brought back to it then. Tell them when, in a few words, and move on."
    return "noted: it won't come up again for a while. Don't mention it further."
