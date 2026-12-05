"""
Place facts out of the shared prompt (build plan step 1.4).

prompts/voice.md is one prompt for every user, and it names one campus. This module says which
passages are Berkeley's, without editing the file:

  SWAPS   a phrase that names the campus inside a rule everyone needs → the same phrase without it
  MOVES   a whole rule for a tool that only has data at Berkeley (dining hall menus, the gym line,
          study rooms) → taken out of the shared prompt and given, word for word, to people whose
          place is Berkeley as their own block
  ONLY    a line the Berkeley block needs because a swap took it out of a shared sentence

shared(src)            the prompt with no campus in it: one cached prefix for everyone
place_doc(src, place)  the block for someone at that place
problems(src)          every passage must be found exactly once; an edit to voice.md that loses one
                       shows up here (and fails tests/tier1/test_prompt_place_facts.py)

Away from Berkeley the tools themselves already refuse in code and say what to do instead
(agent_tools.BERKELEY_ONLY_TOOLS), so the shared prompt does not need their rules.
"""
from __future__ import annotations

# (the text as it is in voice.md, the text for the shared prompt)
SWAPS: list[tuple[str, str]] = [
    ("(Berkeley peer: lowercase/warm)", "(peer: lowercase/warm)"),
    ("Course deadlines from bCourses/\n  Canvas aren't theirs to change",
     "Course deadlines from Canvas\n  (their school's course site) aren't theirs to change"),
    ("a packed week, or bcourses /\n  canvas / what's due",
     "a packed week, or canvas /\n  their course site / what's due"),
    ("bCourses is them pasting their\n  calendar feed link (bcourses → calendar",
     "Canvas is them pasting their\n  calendar feed link (canvas → calendar"),
    ("the fuller option is a bcourses access", "the fuller option is a canvas access"),
    ("code already\n  pings on training days when the RSF is quiet (the gym_quiet capability) — say that, don't\n  say \"i can't\".",
     "where there is live\n  crowd data for their gym, code already pings on training days when it is quiet (the gym_quiet\n"
     "  capability) — say that, don't say \"i can't\". With no live data for their gym, say that plainly."),
    ("**send_stat_card**: `rsf` when they ask how packed the gym\n  is or are deciding whether to go, `macros`",
     "**send_stat_card**: `macros`"),
    ("\"the RSF closes at 11 tonight,\"", "\"the gym closes at 11 tonight,\""),
    ("\"go to\n  the RSF\"", "\"go to\n  the gym\""),
    ("(\"rsf's dead rn but it closes at 11", "(\"gym's dead rn but it closes at 11"),
    ("check the RSF site.\"", "check their site.\""),
    ("\"what's at crossroads for dinner, text", "\"what's at the dining hall for dinner, text"),
    ("bCourses, CalCentral, Gradescope", "Canvas, a school portal, Gradescope"),
]

# Whole rules that move: from the first character of `start` through the last character of `end`.
MOVES: list[dict] = [
    {"place": "berkeley", "title": "Dining halls: a menu question gets the menu",
     "start": "**Dining halls — a menu question gets the menu.**",
     "end": "the only thing that changes is what comes first.\n\n"},
    {"place": "berkeley", "title": "The gym's virtual line",
     "start": "- **The RSF virtual-line link**",
     "end": "never fake it, never\n  paste a link from memory.\n"},
    {"place": "berkeley", "title": "Somewhere to study",
     "start": "- **Somewhere to study**",
     "end": "Never cheerfully send someone to a 2am study session.\n"},
    {"place": "berkeley", "title": "A dining hall named on a meal",
     "start": "- **A named venue on an already-logged meal is a refine, not a shrug.**",
     "end": "a reasonable guess beats forcing a wrong menu row.\n"},
]

ONLY: dict[str, list[tuple[str, str]]] = {
    "berkeley": [
        ("The gym card",
         "- **send_stat_card** also takes `rsf`: when they ask how packed the gym is or are deciding whether to "
         "go. Same rule as the other cards: one line around it, never the numbers again.\n"),
        ("Words for this campus",
         "- In the rules above, the gym means the RSF, the dining hall means Crossroads, Cafe 3, Foothill or Clark "
         "Kerr, and Canvas means bCourses (same steps: bcourses → calendar → calendar feed; the access token is "
         "under account → settings). CalCentral is behind a login like the rest. When they ask to be told once the "
         "gym is under some percent full: code already pings on training days when the RSF is quiet (the gym_quiet "
         "capability), so say that.\n"),
    ],
}

NAMES = {"berkeley": "UC Berkeley"}
_cache: dict = {}


def reset() -> None:
    _cache.clear()


def _span(src: str, move: dict) -> tuple[int, int] | None:
    if src.count(move["start"]) != 1:
        return None
    a = src.index(move["start"])
    b = src.find(move["end"], a)
    if b < 0 or src.count(move["end"]) != 1:
        return None
    return a, b + len(move["end"])


def problems(src: str) -> list[str]:
    out = []
    for old, _new in SWAPS:
        if src.count(old) != 1:
            out.append(f"swap found {src.count(old)} times: {old[:60]!r}")
    spans = []
    for m in MOVES:
        sp = _span(src, m)
        if sp is None:
            out.append(f"move not found exactly once: {m['title']}")
        else:
            spans.append(sp)
            if any(old in src[sp[0]:sp[1]] for old, _n in SWAPS):
                out.append(f"a swap sits inside a moved rule: {m['title']}")
    spans.sort()
    if any(spans[i][1] > spans[i + 1][0] for i in range(len(spans) - 1)):
        out.append("two moved rules overlap")
    return out


def shared(src: str) -> str:
    """voice.md with no campus in it. Raises when a passage is missing: better no deploy than half a split."""
    bad = problems(src)
    if bad:
        raise ValueError("prompt_places: " + "; ".join(bad))
    out = src
    for m in MOVES:
        a, b = _span(out, m)
        out = out[:a] + out[b:]
    for old, new in SWAPS:
        out = out.replace(old, new)
    return out


def place_doc(src: str, place: str) -> str:
    """The rules that only apply at this place, word for word from voice.md, under their own heading."""
    parts = [f"## Their campus: {NAMES.get(place, place)}\n\n"
             f"This person is at {NAMES.get(place, place)} right now, so these rules apply too. They are the part of "
             f"the tool rules above that only this campus has data for.\n"]
    for m in MOVES:
        if m["place"] != place:
            continue
        sp = _span(src, m)
        if sp is None:
            raise ValueError(f"prompt_places: move not found: {m['title']}")
        parts.append(f"### {m['title']}\n\n{src[sp[0]:sp[1]].rstrip()}\n")
    for title, text in ONLY.get(place, []):
        parts.append(f"### {title}\n\n{text}")
    return "\n".join(parts)
