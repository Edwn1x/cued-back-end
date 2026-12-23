"""A tool's how-to lives on the tool (TOOL_RULES_ON_TOOLS_ENABLED).

prompts/voice.md carries a routing list of thirty bullets (3,783 words, under "Images (MMS)") that tells the coach
which tool to call for what. The 58 tools carry the same instructions in their own descriptions, which the coach
reads on every turn anyway. Two copies of one rule is how they come to disagree, and the list is the largest
single block the coach reads before every reply.

The founder, 2026-12-17, after reading how another assistant's standing instructions say of tools only that "each
tool's description says when to use it": go on the build. So the list is retired in batches. A bullet goes only
when its tool's description says the same thing; a sentence the description lacked is added to the description
first. The general rule above the list stays, said once: a fact only read into a reply is not saved.

This module names the bullets that have gone, without editing voice.md (the same way prompt_places.py names the
campus passages):

  DROPS            each bullet, from the first character of `start` through the last of `end`, and the tool whose
                   description now carries it
  without(src)     voice.md with those bullets taken out
  problems(src)    every bullet must be found exactly once; an edit to voice.md that loses one shows up here (and
                   fails tests/tier1/test_prompt_tool_rules.py)

Batch 1 (four food and weight rules): the time said with a meal, food they have but have not eaten, a menu to log
from later, a body-weight number.
Batch 2 (seven card and training rules): an invite link, a lift swapped on the open card, what they did on a
previous day, a working weight they state, a run or ride screenshot, a card that won't send, pushback on the
extension.

Not every bullet can go. A comparison of all thirty on 2026-12-17 found one pure copy, fifteen mostly covered, and
eight that carry something no single tool holds (a choice between tools, a sequence across tools, what to say).
Three bullets disagree with their tool and wait on the founder's call: a one-off plan ("your reply is one line"
against the tool's "[silent]"), a pasted routine ("code sets the starting weights" against "weights start as
placeholders"), and the referral code against the invite link for "how do i refer someone".
"""
from __future__ import annotations

import config

DROPS: list[dict] = [
    {"tool": "log_meal", "title": "A time cue with the food",
     "start": "- **A time cue with the food** —",
     "end": "but the hint is the record of when).\n"},
    {"tool": "stock_pantry", "title": "Food not eaten yet",
     "start": "- **Food NOT eaten yet** —",
     "end": "without stock_pantry the estimate is gone next turn.\n"},
    {"tool": "save_menu", "title": "A menu or meal plan",
     "start": "- **A menu / meal-plan / list of options** —",
     "end": "Put `week_of` on any menu that names its week.\n"},
    {"tool": "log_weight", "title": "A scale or a body-weight number",
     "start": "- **A scale or a body-weight number**",
     "end": "→ log_weight with no_scale=true, then drop it for good.\n"},
    # Batch 2: seven more whose tool says the same (a sentence or two added to five of the tools first).
    {"tool": "send_invite_link", "title": "A way to bring a friend in",
     "start": "- **A way to bring a friend in**",
     "end": "never mention a limit, a count or a reward.\n"},
    {"tool": "swap_card_exercise", "title": "A lift swapped on the open card",
     "start": "- **A lift swapped on the open card** —",
     "end": "the card was finalized with 3 sets, then two new cards).\n"},
    {"tool": "reconstruct_routine_from_history", "title": "What they did on a previous day",
     "start": "- **They ask what they did on a previous day / for the exercises off an old card**",
     "end": "corrections, don't claim it's saved until it is.\n"},
    {"tool": "set_lift_anchors", "title": "A working weight they state",
     "start": "- **A working weight they state**",
     "end": "A goal (\"wanna hit 225\") is not an anchor.\n"},
    {"tool": "log_workout", "title": "A run, ride or swim screenshot",
     "start": "- **A run / ride / swim screenshot**",
     "end": "and it never moves their split pointer.\n"},
    {"tool": "reset_workout_session", "title": "A card won't send because a session is open",
     "start": "- **A card won't send because a session is already open / you're stuck mid-routine**",
     "end": "say so plainly instead of\n  stalling.\n"},
    {"tool": "set_card_delivery", "title": "They push back on the extension",
     "start": "- **They push back on the extension**",
     "end": "that's the exact thing that needs it.\n"},
]


def enabled(user_id=None) -> bool:
    """On for everyone (the switch), or for this person (the trial list, config.PERSON_FIRST_TRIAL_USER_IDS)."""
    if bool(getattr(config, "TOOL_RULES_ON_TOOLS_ENABLED", False)):
        return True
    return user_id is not None and user_id in (getattr(config, "PERSON_FIRST_TRIAL_USER_IDS", None) or ())


def _span(src: str, drop: dict) -> tuple[int, int] | None:
    if src.count(drop["start"]) != 1:
        return None
    a = src.index(drop["start"])
    b = src.find(drop["end"], a)
    if b < 0:
        return None
    return a, b + len(drop["end"])


def problems(src: str) -> list[str]:
    out, spans = [], []
    for d in DROPS:
        sp = _span(src, d)
        if sp is None:
            out.append(f"bullet not found exactly once: {d['title']}")
            continue
        if src[sp[0] + 2:sp[1]].count("\n- **"):
            out.append(f"the span runs into the next bullet: {d['title']}")
        spans.append(sp)
    spans.sort()
    if any(spans[i][1] > spans[i + 1][0] for i in range(len(spans) - 1)):
        out.append("two bullets overlap")
    return out


def without(src: str) -> str:
    """voice.md without the retired bullets. Raises when one is missing: better no deploy than half a cut."""
    bad = problems(src)
    if bad:
        raise ValueError("prompt_tool_rules: " + "; ".join(bad))
    out = src
    for d in DROPS:
        a, b = _span(out, d)
        out = out[:a] + out[b:]
    return out
