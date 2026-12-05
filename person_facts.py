"""
Facts the coach worked out are unconfirmed until it has checked once (build plan step 5.4).

A fact the person said is a fact. A fact the coach inferred (from their calendar, a photo, a pattern,
a passing remark) is a guess until they have agreed to it: "saw 61B on your calendar, that right?".
The memory entry carries `unconfirmed: True`; the coach's context shows it that way; the coach checks
it ONCE, in passing, and then confirms it (remember action=confirm), drops it (invalidate), or, with
no answer, keeps using it lightly without asking again (action=asked).

Held in code: once `asked` is set the label says not to ask again, and an entry that has been shown
ASK_WINDOW_USES times without the coach reporting an ask stops prompting for one.

UNCONFIRMED_FACTS_ENABLED off = the memory tool and its block are exactly as before.
"""
from __future__ import annotations

import copy

import config

ASK_WINDOW_USES = 15


def enabled() -> bool:
    return bool(getattr(config, "UNCONFIRMED_FACTS_ENABLED", False))


def label(entry: dict) -> str:
    """The suffix for one fact line in WHAT YOU REMEMBER. '' for a fact they said, or when switched off."""
    if not enabled() or not entry.get("unconfirmed"):
        return ""
    if entry.get("asked") or (entry.get("uses") or 0) >= ASK_WINDOW_USES:
        return " (worked out; you asked once and got no answer: use it lightly, do not ask again)"
    return (" (worked out, not confirmed: check it with them once, in passing, before you rely on it, "
            "then remember action=confirm, or invalidate if it is wrong)")


_cached_tool: dict | None = None


def remember_tool() -> dict:
    """The memory tool, with the worked-out flag and the confirm / asked actions when switched on."""
    from agent_tools import REMEMBER_TOOL
    if not enabled():
        return REMEMBER_TOOL
    global _cached_tool
    if _cached_tool is None:
        t = copy.deepcopy(REMEMBER_TOOL)
        t["description"] += (
            " WORKED-OUT FACTS: when the fact is something you inferred (from their calendar, a photo, a pattern, "
            "a passing remark) and not something they told you, pass worked_out=true. It is shown to you as "
            "unconfirmed. Check it with them once, in passing ('saw 61B on your calendar, that right?'), and call "
            "action=asked with its entry_id in that turn. When they agree, action=confirm; when it is wrong, "
            "invalidate. Never ask about the same one twice.")
        props = t["input_schema"]["properties"]
        props["action"] = dict(props["action"], enum=list(props["action"]["enum"]) + ["confirm", "asked"])
        props["worked_out"] = {"type": "boolean",
                               "description": "true when you inferred this and they have not said it themselves"}
        _cached_tool = t
    return _cached_tool


def mark_worked_out(profile: dict, category: str, text: str) -> bool:
    """Flag the entry just written for this text. False when it cannot be found (deduped into another)."""
    for e in reversed((profile or {}).get(category) or []):
        if (e.get("text") or "").strip() == (text or "").strip():
            e["unconfirmed"] = True
            e.pop("asked", None)
            return True
    return False


def set_state(profile: dict, entry_id: str, action: str, *, now_iso: str) -> bool:
    """confirm: the flags go. asked: remember that the one question was put."""
    for cat, entries in (profile or {}).items():
        if not isinstance(entries, list):
            continue
        for e in entries:
            if isinstance(e, dict) and e.get("id") == entry_id:
                if action == "confirm":
                    e.pop("unconfirmed", None)
                    e.pop("asked", None)
                    return True
                if action == "asked" and e.get("unconfirmed"):
                    e["asked"] = now_iso
                    return True
                return False
    return False
