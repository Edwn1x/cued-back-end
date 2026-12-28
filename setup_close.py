"""
The coach can close setup itself and send the card setup step (FOCUS_HONOURED_ENABLED).

Production 2026-12-12 (user 120), mid-setup: "im just here to track my workouts". The coach answered "Got it, I'll
stop asking about food" and could do nothing else about it. Code decided when setup was done, wrote the close,
and chose the next step (a "want to connect any of these?" poll). The founder: "the coach shouldve ran with that,
told him to download the extension for the card, and finished the rest of the set up for now. the coach should be
able to do this".

Two tools, both the coach's to use:

  finish_setup      on a setup turn. Setup closes right after the coach's reply with what is on file; code sends
                    only what fits them (goals.food_now / trains_now), and what they asked to be left out can be
                    recorded in the same call (coaching_scope.py). What was not asked is kept as
                    "left for later" and shown to the coach afterwards, to pick up when it comes up, not to run
                    through. It needs a goal on file and the four basics the numbers and the first card are built
                    from (goal_first.ALWAYS_FIELDS); anything else can wait.
  send_card_setup   after setup. The workout card's setup step (the extension line, their first card, the tour
                    offer), once, on iMessage, right after the coach's reply. The setup sequence already sends it
                    on its own to someone who trains and asked for food to be left out; this is for everyone else, when
                    the coach judges the moment is right.

State: users.features_introduced["setup_finished_by_coach"] = {"at": iso, "why": their words, "left": [field names]}.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger(__name__)

KEY = "setup_finished_by_coach"
LEFT_SHOWN_DAYS = 21


def enabled() -> bool:
    return bool(getattr(config, "FOCUS_HONOURED_ENABLED", False))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def state(user) -> dict | None:
    feats = getattr(user, "features_introduced", None)
    st = feats.get(KEY) if isinstance(feats, dict) else None
    return st if isinstance(st, dict) and st.get("at") else None


def finished(user) -> bool:
    """The coach closed setup for them: nothing more is required of the conversation."""
    return enabled() and state(user) is not None


# ── finish_setup ──────────────────────────────────────────────────────────────

FINISH_SETUP_TOOL = {
    "name": "finish_setup",
    "description": (
        "Close setup now, with what you have. Use it when they have told you what they are here for and you have "
        "what that needs, or when they have had enough of questions (\"im just here to track my workouts\", "
        "\"can we do the rest later\", \"just send me the workout\"). Run with what they said: set the goal and its "
        "focus first if it is not on file (set_goal), then call this. Setup closes right after your reply and "
        "code sends only what fits them: their week when they train, their numbers unless they asked for food to "
        "be left out (say so here with leave_out). What you did not ask is kept for later; you will see it listed and can pick one up when it "
        "comes up on its own. Your reply this turn is the last word on setup: one or two sentences, no setup "
        "question in it. It will not close without a goal on file and their basics (experience, sex, height and "
        "weight); the result tells you which one to ask for."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "their_words": {"type": "string", "description": "What they said that makes this the moment, verbatim and short."},
            "leave_out": {"type": "array", "items": {"type": "string", "enum": ["food", "training"]},
                          "description": "What they just asked you to leave out, if anything: \"im just here to track my "
                                         "workouts\" → [\"food\"]. Recorded with their_words, the same as "
                                         "set_coaching_scope. Leave it out when they only wanted setup to end."}},
        "required": ["their_words"],
    },
}


def handle_finish_setup(user_id: int, tool_input: dict, *, message_id=None) -> str:
    if not enabled():
        return "error: not available"
    words = " ".join(str((tool_input or {}).get("their_words") or "").split())[:200]
    if len(words) < 2:
        return "error: their_words is what they said that makes this the moment"
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    import goal_first
    import goals
    import onboarding_agent as oa
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return "error: user not found"
        if (user.onboarding_step or 0) >= 3:
            return "error: setup is already closed; there is nothing to finish"
        if goals.get(user) is None:
            return ("error: their goal is not on file yet. Put it there with set_goal (their words, a date, and the "
                    "focus they just told you), then call finish_setup again")
        missing = oa._get_missing_fields(user)
        basics = [f for f in missing if f[0] in goal_first.ALWAYS_FIELDS]
        if basics:
            return (f"error: one thing is still needed before setup can close: {oa._plain(basics[0], user)}. Ask only "
                    "that, in a few words, and finish when it is answered")
        left = [f[0] for f in missing if f[0] != "goal_talk"]
        feats = dict(user.features_introduced) if isinstance(user.features_introduced, dict) else {}
        feats[KEY] = {"at": _utcnow().replace(microsecond=0).isoformat(), "why": words, "left": left}
        user.features_introduced = feats
        flag_modified(user, "features_introduced")
        session.commit()
    finally:
        session.close()
    import coaching_scope
    asked_out = [a for a in ((tool_input or {}).get("leave_out") or []) if a in coaching_scope.AREAS]
    for area in asked_out:
        coaching_scope.set_scope(user_id, area, False, words)
    session = get_session()
    try:
        user = session.get(User, user_id)
        trains, food = goals.trains_now(user), goals.food_now(user)
    finally:
        session.close()
    logger.info("SETUP_FINISHED_BY_COACH user=%s left=%s leave_out=%s why=%r", user_id, left, asked_out, words[:80])
    sends = []
    if trains:
        sends.append("their week")
    if food:
        sends.append("their numbers")
    return ("ok: setup closes right after your reply. Code sends " + (" and ".join(sends) if sends else "nothing more")
            + ". Your reply is the last word on setup: one or two sentences, no setup question."
            + (f" Left for later, not to ask now: {', '.join(left)}." if left else ""))


def context_block(user, now: datetime | None = None) -> str | None:
    """After the close: what was left unasked, so the coach can pick it up when it comes up."""
    st = state(user) if enabled() else None
    if not st or not st.get("left") or (getattr(user, "onboarding_step", 0) or 0) < 3:
        return None
    try:
        at = datetime.fromisoformat(str(st["at"]))
    except (TypeError, ValueError):
        return None
    if (now or _utcnow()) - at > timedelta(days=LEFT_SHOWN_DAYS):
        return None
    return ("## SETUP WAS CLOSED EARLY, AT THEIR ASK\n"
            f"They said: \"{st.get('why')}\". You closed setup then. Not asked yet: "
            f"{', '.join(str(x).replace('_', ' ') for x in st['left'])}.\n"
            "Do not run through these. When one comes up on its own, or you need it for something they just asked "
            "for, ask that one thing in a few words.")


# ── send_card_setup ───────────────────────────────────────────────────────────

SEND_CARD_SETUP_TOOL = {
    "name": "send_card_setup",
    "description": (
        "Send the workout card's setup step: the line about the iMessage extension (one tap to add, like "
        "GamePigeon), their first card to tap, and the offer to walk them through it. It goes out right after "
        "your reply, once ever. Use it when tracking workouts is what they came for, when they ask how logging a "
        "workout works, or when they are about to train for the first time and have never seen the card. If they "
        "are heading to the gym right now, start_workout_session is the one to use: it sends the same extension "
        "line with a live card. iMessage only; the result tells you when it cannot go, and then you describe "
        "logging by text instead. Your reply is one short line; do not describe the card yourself."
    ),
    "input_schema": {"type": "object", "properties": {}},
}


# The same step when a first card goes out by itself (config.FIRST_CARD_ALONE_ENABLED): no extension line, no tour
# offer, nothing from code around the card. The coach's own line is all that goes with it.
SEND_CARD_SETUP_ALONE_TOOL = {
    "name": "send_card_setup",
    "description": (
        "Send the workout card's setup step, once ever: their first card, to open at home before they next lift. "
        "It goes out right after your reply, by itself: nothing else is texted with it, so your reply is the only "
        "words they get. The card is an iMessage add-on (one tap on the card adds it, like GamePigeon; nothing goes "
        "on their home screen and they never leave Messages), and it is planned for their next session, not "
        "started. When nothing is known about what they lift, a question about that goes out instead and the card "
        "follows their answer; the result says which. Use it when tracking workouts is what they came for, when "
        "they ask how logging a workout works, or when they are about to train for the first time and have never "
        "seen the card. If they are heading to the gym right now, start_workout_session is the one to use: it "
        "sends a live card. iMessage only; the result tells you when it cannot go, and then you describe logging "
        "by text instead."
    ),
    "input_schema": {"type": "object", "properties": {}},
}


def card_setup_possible(user) -> str | None:
    """None when the step can go, else why not (for the tool result)."""
    if not (getattr(config, "CARD_SETUP_ENABLED", False) and getattr(config, "START_WORKOUT_TOOL_ENABLED", False)):
        return "the card is not switched on"
    if (getattr(user, "onboarding_step", 0) or 0) < 3:
        return "setup is still open: finish it first (finish_setup), the card step follows on its own when training is their focus"
    if getattr(user, "card_setup_at", None):
        return "they have already had the card setup step"
    from sms import _resolve_channel
    if _resolve_channel(user.id) != "imessage":
        return "they are on SMS, where there is no card: workouts are logged by text"
    from workouts.session_ops import active_session_id
    if active_session_id(user.id) is not None:
        return "a workout is open right now: the card is already in front of them"
    return None


def handle_send_card_setup(user_id: int, tool_input: dict, *, message_id=None) -> str:
    if not enabled():
        return "error: not available"
    from models import get_session, User
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return "error: user not found"
        why_not = card_setup_possible(user)
    finally:
        session.close()
    if why_not:
        return f"error: {why_not}"
    from agent_tools import _TURN_STATE
    st = _TURN_STATE.setdefault(user_id, {"reacted": False, "reply_to": None})
    st["card_setup_after_reply"] = True
    logger.info("CARD_SETUP_QUEUED_BY_COACH user=%s", user_id)
    try:
        from workouts.card_setup import first_card_goes_alone
        alone = first_card_goes_alone(user_id)
    except Exception as e:  # noqa: BLE001
        logger.warning("CARD_SETUP_ALONE_CHECK_FAILED user=%s err=%s", user_id, e)
        alone = False
    if alone:
        from workouts.start import first_card_would_ask
        from workouts.card_setup import ask_text
        if first_card_would_ask(user_id):
            return (f"ok: nothing is known about what they lift, so this question goes out right after your reply: "
                    f"\"{ask_text(user)}\" Their card follows their answer. Do not ask it yourself.")
        return ("ok: their first card goes out right after your reply, by itself: nothing else is texted with it, so "
                "your reply is the only words they get.")
    return ("ok: the card setup step goes out right after your reply (the extension line, their first card, the "
            "offer to walk them through it). One short line from you; do not describe the card.")


def flush_card_setup(user_id: int, turn: dict) -> str | None:
    """Called by app.py after the reply text. Never raises."""
    if not (turn or {}).pop("card_setup_after_reply", None):
        return None
    try:
        from workouts.card_setup import run_onboarding_setup
        result = run_onboarding_setup(user_id, by_coach=True)
        logger.info("CARD_SETUP_BY_COACH user=%s result=%s", user_id, result)
        return result
    except Exception as e:  # noqa: BLE001
        logger.warning("CARD_SETUP_BY_COACH_FAILED user=%s err=%s", user_id, e)
        return None


def tools(user) -> list[dict]:
    """finish_setup on a setup turn; send_card_setup once setup is closed and the step can still go."""
    if not enabled() or user is None:
        return []
    if (getattr(user, "onboarding_step", 0) or 0) < 3:
        return [FINISH_SETUP_TOOL]
    try:
        if card_setup_possible(user) is not None:
            return []
        return [SEND_CARD_SETUP_ALONE_TOOL if getattr(config, "FIRST_CARD_ALONE_ENABLED", False)
                else SEND_CARD_SETUP_TOOL]
    except Exception as e:  # noqa: BLE001
        logger.warning("SETUP_CLOSE_TOOLS_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return []


def card_first(user) -> bool:
    """For the setup sequence: the card step comes before the connect menu for someone who trains and asked for
    food to be left out. Workouts are what they came for."""
    if not enabled():
        return False
    try:
        import goals
        return goals.trains_now(user) and not goals.food_now(user)
    except Exception:  # noqa: BLE001
        return False
