"""
What the coach does before it knows how someone talks (HOW_THEY_TALK_ENABLED).

Production 2026-12-14 (user 51), the afternoon of a final:
  coach  "How'd 61C go?" (poll)
  him    "That was so fun!" / "I think ima sign up again for this class just so I can do it again next semester"
  coach  "Most people don't come out of a final wanting to take it again. So it went well." / "What made it fun?"
  him    "I was being sarcastic dumbass"
The coach said "My bad, I missed that" and saved nothing: two months in, nothing on file says how he talks.

The founder: "im also thinking about in the case where it doesnt have prior info on the user or how they are?"

So everyone starts as "not known yet", and the coach is told so, with the default that fits not knowing: a message
that could be read two ways gets an answer that works either way, or a light check, and nothing that cannot be
undone is done on the literal reading. What it learns goes where facts about them already go (remember,
communication_preferences), and once something is there this block steps aside: WHAT YOU REMEMBER shows it.

The other half is learning from the correction itself. lessons.py's background writer used to wake only on a fixed
list of correction phrases, and "I was being sarcastic" was not on it. With LESSONS_MODEL_GATE_ENABLED it reads
every exchange and the model decides.
"""
from __future__ import annotations

import config

CATEGORY = "communication_preferences"

NOT_KNOWN = (
    "## HOW THEY TALK\n"
    "Not known yet: you have not learned how they joke, vent or exaggerate. Until you have, when a message could "
    "be read two ways (sarcasm, a joke, venting), answer so it works either way, or check lightly; do nothing you "
    "cannot undo (delete, cancel, change a plan) on the literal reading. When they correct how you read them "
    "(\"I was being sarcastic\", \"I was joking\", \"not literally\"), save what you learned in that same turn: "
    "remember, category communication_preferences, as how they talk (\"jokes with sarcasm about school; an oddly "
    "cheerful line about something hard is probably a joke\").")


def enabled() -> bool:
    return bool(getattr(config, "HOW_THEY_TALK_ENABLED", False))


def known(user) -> list[str]:
    mem = getattr(user, "user_profile_memory", None)
    rows = mem.get(CATEGORY) if isinstance(mem, dict) else None
    return [str(r.get("text")) for r in (rows or []) if isinstance(r, dict) and r.get("text")]


def context_block(user) -> str | None:
    """The not-known-yet default, or None (switch off, or something is known and WHAT YOU REMEMBER shows it)."""
    if not enabled() or known(user):
        return None
    return NOT_KNOWN
