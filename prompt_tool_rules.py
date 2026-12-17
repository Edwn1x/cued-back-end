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
]


def enabled() -> bool:
    return bool(getattr(config, "TOOL_RULES_ON_TOOLS_ENABLED", False))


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
