"""Merged, and on for the founder's own account first.

Founder, 2026-12-23, on the ten builds waiting on a merge: "test them and then merge them and turn on switches only
for me". So each build has one switch in config.py, off by default, and the trial list
(config.PERSON_FIRST_TRIAL_USER_IDS, the founder's account) gets all of them whatever the switches say. Everyone else
is sent what they were sent before the merge, byte for byte, until a switch's default is turned on in a daily-batch
pull request (CLAUDE.md), which is the only step left to give a build to everyone.

on(switch, user) is the one question code asks: is this on for everyone, or is this person on the list?
"""
from __future__ import annotations

import config

# The switches of the 2026-12-23 merge, by pull request. tests/conftest.py turns them on for the suite, which was
# written against the builds; tests/tier1/test_founder_first.py checks what each does off, and for the list.
SWITCHES = (
    "GUESS_AS_OPTIONS_ENABLED",                 # 535  guesses offered as the options of a poll
    "WHAT_THEY_TRAIN_ENABLED",                  # 536  what they train and where, in their words
    "EATEN_BEFORE_NOT_ON_HAND_ENABLED",         # 539  the summary keeps food numbers as "eaten before", not "on hand"
    "SUPERSEDE_STOPS_FIRST_CALL_ENABLED",       # 540  a newer text stops the first model call at once
    "LIFT_ANSWER_MODEL_READ_ENABLED",           # 541  the first-card lift answer is read by a model
    "TEAM_TEXTS_AND_WATCH_STATUS_ENABLED",      # 542  team-typed texts are marked; a connected watch reads as ready
    "CHECKIN_READS_PERSON_ENABLED",             # 544  the check-in reads who it is texting
    "TOOL_RULES_ON_TOOLS_ENABLED",              # 544  eleven tool rules leave the voice file
    "CALENDAR_CONNECT_OFFER_ENABLED",           # 545  calendar file wording and name, and the one-time connect offer
    "LESSONS_FROM_CORRECTIONS_ENABLED",         # 546  the lesson writer saves only on a correction, once
    "LESSONS_NIGHTLY_MERGE_ENABLED",            # 546  nightly, a lesson that repeats one written the same hour goes
)

# The switches above whose default in config.py has since gone to on for everyone, each in a daily-batch pull request.
# In production on 2026-12-23, the day of the merge, the old lesson writer wrote two lessons for one person within
# twelve minutes of texts that corrected nothing ("homeweight is 2lbs each", "can u remind me and motivate me"), and
# the first pushed a real lesson from 12-09 off her list.
FOR_EVERYONE = (
    "LESSONS_FROM_CORRECTIONS_ENABLED",
    "LESSONS_NIGHTLY_MERGE_ENABLED",
)


def listed(user) -> bool:
    """On the trial list. Takes a user or an id."""
    uid = getattr(user, "id", user)
    return isinstance(uid, int) and uid in (getattr(config, "PERSON_FIRST_TRIAL_USER_IDS", None) or ())


def on(switch: str, user=None) -> bool:
    """On for everyone (the switch), or for this person (the trial list)."""
    return bool(getattr(config, switch, False)) or (user is not None and listed(user))
