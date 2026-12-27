"""
The capability index (build plan steps 6.1 and 6.2).

capabilities.py is the list of what the coach can do, written for the post-setup rundown. This adds
what the coach itself needs: for every capability a GROUP, a short LABEL and a TIER, and for one
person a STATUS with the reason.

  tier     free      the coach just does it
           confirm   their yes comes first (a change to their calendar, their goal, their targets,
                     their program, something saved in their name)
           enforced  code decides, the coach cannot (none yet; quiet hours and caps live in code)
  status   ready | needs_connection | not_ready | not_here, with why and the next real option

block(user, session) is the index for the coach's context: the same lines in the same order for
everyone, with a note in [brackets] only where this person's status is not "ready". So the coach
knows before it answers that the dining tool has nothing at NYU, that the calendar is not connected,
and that Google Health is not live, and what to do instead.

tool_info(name) gives the group and tier of any tool. tests/tier1/test_capability_registry.py fails
when the reply loop offers a tool that has no row here.

CAPABILITY_INDEX_ENABLED gates only the context block.
"""
from __future__ import annotations

import logging

import config

logger = logging.getLogger("cued.capability_index")

GROUPS = ("food", "training", "progress", "week", "reminders", "campus", "lookup", "memory", "account", "talk")
TIERS = ("free", "confirm", "enforced")
STATUS_LABELS = {"needs_connection": "NEEDS CONNECTION", "not_ready": "NOT READY YET", "not_here": "NOT HERE"}


def _r(id, group, label, tier="free", needs=None, tools=None, flag=None):
    return {"id": id, "group": group, "label": label, "tier": tier, "needs": needs, "tools": tools, "flag": flag}


# One row per capability, in the order the index shows them. `tools` is given only for rows that are
# not in capabilities.CAPABILITIES; the others take their tools from the registry entry of the same id.
ROWS: list[dict] = [
    _r("log_meals", "food", "log meals"),
    _r("food_photos", "food", "read food photos"),
    _r("app_screenshot", "food", "read a food-app screenshot"),
    _r("app_screenshot_logging", "food", "log a day from their food app"),
    _r("food_logger_state", "food", "note which food app they use"),
    _r("fix_a_log", "food", "fix or delete a log"),
    _r("saved_menus", "food", "save a menu they send", tier="confirm"),
    _r("receipts", "food", "receipt to pantry"),
    _r("cook_from_fridge", "food", "meals from what they have"),
    _r("day_reset", "food", "when their day rolls over"),
    _r("adjust_targets", "food", "change calorie and protein targets", tier="confirm"),
    _r("log_workouts", "training", "workouts, cards and the program"),
    _r("training_pause", "training", "pause training"),
    _r("weigh_ins", "progress", "log a weigh-in"),
    _r("stat_cards", "progress", "progress, food and week cards"),
    _r("charts", "progress", "charts of their numbers over days"),
    _r("goal", "progress", "their goal and its milestones", tools=("goal_dates", "set_goal", "update_goal_milestones"),
       flag="GOAL_RECORD_ENABLED"),
    _r("term_dates", "week", "their school's term dates", tier="confirm", tools=("save_term_dates",),
       flag="SCHOOL_CALENDAR_ENABLED"),
    _r("goal_talk", "progress", "the goal talk and the Sunday sit-down", tools=("goal_invite_answer", "sunday_review_answer")),
    _r("commitments", "progress", "what they and you said you'd do", tools=("open_commitment", "close_commitment"),
       flag="COMMITMENTS_ENABLED"),
    _r("history_search", "memory", "look back through past texts", tools=("search_history",),
       flag="SEARCH_HISTORY_TOOL_ENABLED"),
    _r("hold_texts", "talk", "hold scheduled texts until a time", tools=("hold_texts",), flag="COACH_MOVES_PINGS_ENABLED"),
    _r("setup_close", "talk", "close setup and send the card step",
       tools=("finish_setup", "send_card_setup", "send_setup_menu"),     # the last is setup_sequence's, same family
       flag="FOCUS_HONOURED_ENABLED"),
    _r("coaching_scope", "talk", "what they asked to be left out", tools=("set_coaching_scope",),
       flag="FOCUS_HONOURED_ENABLED"),
    _r("calendar_use", "week", "which Google calendars are read", tools=("set_calendar_use",),
       flag="GCAL_SHOWN_CALENDARS_ONLY_ENABLED"),
    _r("calendar_not_theirs", "week", "calendar entries that aren't theirs", tools=("mark_calendar_entry",),
       flag="CALENDAR_NOT_THEIRS_ENABLED"),
    _r("first_plan", "food", "set their plan together after watching", tier="confirm", tools=("set_plan",),
       flag="FIRST_PLAN_ENABLED"),
    _r("day_recap", "progress", "a full recap of their day", tools=("recap_day",), flag="DAY_RECAP_ENABLED"),
    _r("calendar", "week", "their events and deadlines"),
    _r("schedule_rundown", "week", "run down their week"),
    _r("block_time", "week", "write to their Google calendar", tier="confirm", needs="gcal"),
    _r("reminders", "reminders", "set a reminder"),
    _r("water_reminders", "reminders", "water reminders"),
    _r("checkin_level", "reminders", "how often to check in"),
    _r("stop_texts", "account", "stop every text (they confirm)"),
    _r("check_ins", "reminders", "check-ins through the day"),
    _r("dining_halls", "campus", "dining hall menus", needs="berkeley"),
    _r("rsf_line", "campus", "the gym's virtual line", needs="berkeley"),
    _r("gym_quiet", "campus", "ping when the gym is quiet", needs="berkeley"),
    _r("study_rooms", "campus", "study rooms and library hours", needs="berkeley"),
    _r("campus_lookup", "lookup", "search the web"),
    _r("fetch_page", "lookup", "read a page they send"),
    _r("tasks", "lookup", "find out and text back"),
    _r("computer", "lookup", "its own computer and browser", flag="COMPUTER_ENABLED"),
    _r("sources", "lookup", "keep where things are posted"),
    _r("send_image", "lookup", "send a picture"),
    _r("weather", "lookup", "weather"),
    _r("pages", "talk", "a long answer as a page", tools=("make_page",), flag="HANDOFFS_ENABLED"),
    _r("email_drafts", "talk", "an email draft they send", tools=("draft_email",), flag="HANDOFFS_ENABLED"),
    _r("calendar_links", "week", "dates they tap to add to their calendar", tools=("calendar_link",), flag="HANDOFFS_ENABLED"),
    _r("remembers", "memory", "remember things about them"),
    _r("connect_accounts", "account", "connect calendar or course site"),
    _r("move_to_imessage", "account", "move this thread to iMessage", tools=("move_to_imessage",),
       flag="MOVE_TO_IMESSAGE_TOOL_ENABLED"),
    _r("place_and_role", "account", "where they are and what they do", tier="confirm",
       tools=("set_current_place", "set_role"), flag="CURRENT_PLACE_ENABLED"),
    _r("wearable", "account", "sleep and steps from a watch", needs="wearable", tools=()),
    _r("referral_code", "account", "their referral code"),
    _r("profile_page", "account", "their profile page"),
    _r("talk", "talk", "tapbacks, polls, text edits, effects",
       tools=("react_to_message", "reply_in_thread", "send_poll", "edit_my_text", "send_with_effect")),
]

# A tool whose tier differs from its row's.
TOOL_TIER = {
    "set_goal": "confirm",
    "adjust_program": "confirm",          # training days, split and times (check 23, item 5)
}

_REASONS = {
    "berkeley": ("not_here", "search instead"),
    "gcal": ("needs_connection", "send_connect_link"),
    "wearable": ("not_ready", "Google Health isn't live, only the calendar connects; say so, send no link"),
}


def _registry() -> dict:
    from capabilities import CAPABILITIES
    return {c.id: c for c in CAPABILITIES}


def _tools_of(row: dict, reg: dict) -> tuple:
    if row["tools"] is not None:
        return tuple(row["tools"])
    cap = reg.get(row["id"])
    return tuple(cap.tools) if cap is not None else ()


def tool_info(name: str) -> dict | None:
    """{"group", "tier", "capability"} for a tool name, or None when no row claims it."""
    reg = _registry()
    for row in ROWS:
        if name in _tools_of(row, reg):
            return {"group": row["group"], "tier": TOOL_TIER.get(name, row["tier"]), "capability": row["id"]}
    return None


def _connected(user, session, provider: str) -> bool:
    from models import Integration
    return (session.query(Integration.id)
            .filter(Integration.user_id == user.id, Integration.provider == provider, Integration.status == "connected")
            .first()) is not None


def _gcal_connected(user, session) -> bool:
    from models import Integration
    return (session.query(Integration.id)
            .filter(Integration.user_id == user.id, Integration.provider == "gcal", Integration.status == "connected")
            .first()) is not None


def _switched_on(cap, user) -> bool:
    return bool(cap.enabled(user))


def status(row: dict, user, session) -> tuple[str, str]:
    """(status, why) for one capability and one person. Never raises: unknown reads as ready."""
    try:
        cap = _registry().get(row["id"])
        if cap is not None and not _switched_on(cap, user):
            return "not_ready", "switched off for now; say it isn't available yet"
        need = row.get("needs")
        if need == "berkeley":
            import place_profiles
            if not place_profiles.uses_berkeley(user):
                return _REASONS["berkeley"]
        elif need == "gcal":
            if not _gcal_connected(user, session):
                return _REASONS["gcal"]
        elif need == "wearable":
            # Someone already connected reads as ready: the offer switch is about offering it to new people.
            if (__import__("trial").on("TEAM_TEXTS_AND_WATCH_STATUS_ENABLED", user)
                    and getattr(config, "GOOGLE_HEALTH_ENABLED", False) and _connected(user, session, "google_health")):
                return "ready", ""
            if not (getattr(config, "GOOGLE_HEALTH_ENABLED", False) and getattr(config, "GOOGLE_HEALTH_OFFER_ENABLED", False)):
                return _REASONS["wearable"]
    except Exception as e:  # noqa: BLE001
        logger.warning("CAPABILITY_STATUS_FAILED id=%s user=%s err=%s", row.get("id"), getattr(user, "id", None), e)
    return "ready", ""


def block(user, session) -> str | None:
    """The index for the coach's context. Same lines for everyone; the [notes] are this person's."""
    if not getattr(config, "CAPABILITY_INDEX_ENABLED", False) or user is None:
        return None
    try:
        lines = ["## WHAT YOU CAN DO (the same list for everyone; a note in [brackets] is this person's status)"]
        for g in GROUPS:
            items = []
            for row in ROWS:
                if row["group"] != g:
                    continue
                if row.get("flag") and not getattr(config, row["flag"], False):
                    continue                           # a capability that is switched off for everyone is not listed
                st, why = status(row, user, session)
                note = f" [{STATUS_LABELS[st]}: {why}]" if st != "ready" else ""
                items.append(row["label"] + (" (confirm first)" if row["tier"] == "confirm" else "") + note)
            lines.append(f"{g}: " + "; ".join(items))
        lines.append("No note means ready. A note is not a dead end: say what is missing in a few words and do the "
                     "next real thing in the same turn. Never offer something marked NOT READY YET.")
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001 — a block must never break a turn
        logger.warning("CAPABILITY_INDEX_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None
