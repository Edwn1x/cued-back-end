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
    "CHECKIN_READS_PERSON_ENABLED",             # 544  the check-in reads who it is texting
    "TOOL_RULES_ON_TOOLS_ENABLED",              # 544  eleven tool rules leave the voice file
    "CALENDAR_CONNECT_OFFER_ENABLED",           # 545  calendar file wording and name, and the one-time connect offer
    "LESSONS_FROM_CORRECTIONS_ENABLED",         # 546  the lesson writer saves only on a correction, once
    "LESSONS_NIGHTLY_MERGE_ENABLED",            # 546  nightly, a lesson that repeats one written the same hour goes
    # 2026-12-24, the same way: merged off, on for the list.
    "COMPUTER_FOR_COACHING_ENABLED",            # the computer's tool leads with the jobs that serve the coaching
    "COPYABLE_OWN_TEXT_ENABLED",                # a link, a code or an address goes alone in its own text
    "INBOUND_PDF_ENABLED",                      #      a PDF texted in is read as a document (inbound_files.py)
    "SUNDAY_REVIEW_REMINDERS_ENABLED",          #      (2026-12-27) the sit-down looks at their standing reminders
    # 2026-12-26, the same way.
    "ASK_BREAKDOWN_ENABLED",                    #      an ask is broken down before any look-up; computer jobs are sized
    # 2026-12-27, the same way.
    "REMINDER_FOLLOWS_ENABLED",                 #      a reminder can follow a logged meal or workout, not only a clock
    "REMINDERS_ONE_TEXT_ENABLED",               #      reminders due close together go out as one text
    # 2026-12-26, better meal estimates, the same way: merged off, on for the list.
    "MEAL_AMOUNTS_ENABLED",                     #      amount eaten and the numbers it is multiplied from; code multiplies
    "FOOD_REFERENCE_ENABLED",                   #      USDA's tables and saved look-ups, held here; compared after a log
    "MEAL_PORTIONS_ENABLED",                    #      guessed amounts by what rests on them; cooking fat; their own dishes
    "MEAL_PHOTO_KEPT_ENABLED",                  #      a texted photo is kept a few hours and can be looked at again
    # 2026-12-27, the same way.
    "SHARE_CARD_ENABLED",                       #      a finished workout as a picture for an Instagram story
    # 2026-12-27, the flexible workout card, the same way: merged off, on for the list.
    "CARD_ROW_KINDS_ENABLED",                   #      a card row has a kind (added weight, a timed hold); the goal line
    "CARD_COACH_LAYOUT_ENABLED",                #      the coach's card tools take the kind; set_card_layout
    "CARD_INTERVALS_ENABLED",                   #      distance-and-time rows and the hold timer
    # 2026-12-28, the same way.
    "CARD_WARMUPS_ENABLED",                     #      a set can be a warm-up, left out of PRs, totals and progression
    "CARD_UNITS_ENABLED",                       #      a person can have their card in kilograms (workouts/units.py)
    "PLAN_FROM_FACTS_ENABLED",                  #      the plan step hands the coach facts, not a number (day_one.py)
    # 2026-12-28, the same way.
    "PACE_WITH_PERSON_ENABLED",                 #      a goal weight and date, three paces, held to it (pace.py)
    "TRAINING_PLACES_ENABLED",                  #      the places they train; each card is for one (training_places.py)
    # 2026-12-29, the same way.
    "PLAN_CARD_ENABLED",                        #      their week as a card at the end of setup; the page's next workout
    "WEARABLE_FULL_ENABLED",                    #      everything the watch sends, kept and shown (wearable_full.py)
    "CARD_THEME_ENABLED",                       #      card pictures in the phone's light or dark (card_theme.py)
    # 2026-12-30, the same way.
    "SENT_VIEW_GATES_ENABLED",                  #      the "should we text now?" checks read one view of what went out
    "CONVERSATION_WHO_SENT_ENABLED",            #      the conversation says which part sent each text, and when
    "RECAP_FROM_COACH_ENABLED",                 #      the nightly recap is written by the coach (coach_recap.py)
)


# The suite was written before these builds and pins what the coach is sent without them, so tests/conftest.py
# leaves them off; their own tests (tests/tier1/test_meal_builds.py) and the live runs switch them on.
# The story card is here for what it sends: five pictures and two texts after a finished workout, and dozens of
# tests finish one and count what went out (its own: tests/tier1/test_share_send.py).
SUITE_PREDATES = (
    "MEAL_AMOUNTS_ENABLED", "FOOD_REFERENCE_ENABLED", "MEAL_PORTIONS_ENABLED", "MEAL_PHOTO_KEPT_ENABLED",
    "SHARE_CARD_ENABLED",
    # The same for the flexible card: its tests (tests/tier1/test_card_kinds.py and beside it) switch it on.
    "CARD_ROW_KINDS_ENABLED", "CARD_COACH_LAYOUT_ENABLED", "CARD_INTERVALS_ENABLED", "CARD_WARMUPS_ENABLED",
    # The same for the card in kilograms (tests/tier1/test_card_units.py).
    "CARD_UNITS_ENABLED",
    "PACE_WITH_PERSON_ENABLED",                 # the suite pins the range set_targets takes, under-18s included
    "TRAINING_PLACES_ENABLED",                  # the suite pins the Equipment and Gym lines and the tool list
    "PLAN_CARD_ENABLED",                        # the suite counts what the close sends
    "WEARABLE_FULL_ENABLED",                    # the suite pins the WEARABLE block (tests/tier1/test_wearable_full.py)
    "SENT_VIEW_GATES_ENABLED",                  # the suite pins each check's old count (tests/tier1/test_went_out.py)
    "CONVERSATION_WHO_SENT_ENABLED",            # the suite pins "Coach: …" lines (tests/tier1/test_who_sent_each_text.py)
    "RECAP_FROM_COACH_ENABLED",                 # the suite pins the recap's own writer (tests/tier1/test_coach_recap.py)
)

# Builds from that merge that have since gone on for everyone (their default in config.py is on). They stay in
# SWITCHES so the questions code asks keep working; the list no longer makes a difference for them.
ON_FOR_EVERYONE = (
    "CHECKIN_READS_PERSON_ENABLED",             # 2026-12-24 batch
    "TOOL_RULES_ON_TOOLS_ENABLED",              # 2026-12-24 batch
    "LESSONS_FROM_CORRECTIONS_ENABLED",         # with it, a full list of lessons gives up its oldest (memory._evict_one)
    "LESSONS_NIGHTLY_MERGE_ENABLED",
    "EATEN_BEFORE_NOT_ON_HAND_ENABLED",         # the summary keeps food numbers as "eaten before", not "on hand"
    "GUESS_AS_OPTIONS_ENABLED",                 # likely answers offered as a poll's options
    "SUPERSEDE_STOPS_FIRST_CALL_ENABLED",       # a newer text stops the reply in progress at once
    "WHAT_THEY_TRAIN_ENABLED",                  # what they train and where, in their words; the form's answer shown as the form's
    # 2026-12-29, founder: "yes" (for everyone).
    "COPYABLE_OWN_TEXT_ENABLED",                # a link, a code or an address goes alone in its own text
    # 2026-12-28, founder 12-27: "do these for everyone".
    "REMINDER_FOLLOWS_ENABLED",                 # a reminder can follow a logged meal or workout, not only a clock
    "REMINDERS_ONE_TEXT_ENABLED",               # reminders due close together go out as one text
    "SUNDAY_REVIEW_REMINDERS_ENABLED",          # the sit-down looks at their standing reminders
    # 2026-12-28, founder: "lets make this open to everyone" (the flexible card).
    "CARD_ROW_KINDS_ENABLED",                   # rows that are not weight x reps; the goal line on top
    "CARD_COACH_LAYOUT_ENABLED",                # the coach's card tools take the kind; set_card_layout
    "CARD_INTERVALS_ENABLED",                   # distance rows and the hold timer
    "CARD_WARMUPS_ENABLED",                     # warm-up sets, left out of PRs and totals
    "CARD_UNITS_ENABLED",                       # the lb/kg switch on the card
    # 2026-12-29 batch, founder 12-28: the plan step "yes, in tonight's batch".
    "PLAN_FROM_FACTS_ENABLED",                  # the plan step hands the coach facts, not a number (day_one.py)
    # 2026-12-29, founder: "yes", once a number set by hand stands (#617).
    "PACE_WITH_PERSON_ENABLED",                 # a goal weight and date, three paces, held to it
    "PLAN_CARD_ENABLED",                        # 2026-12-29: their week as a card at the end of setup; the page's next workout
)


def listed(user) -> bool:
    """On the trial list. Takes a user or an id."""
    uid = getattr(user, "id", user)
    return isinstance(uid, int) and uid in (getattr(config, "PERSON_FIRST_TRIAL_USER_IDS", None) or ())


def on(switch: str, user=None) -> bool:
    """On for everyone (the switch), or for this person (the trial list)."""
    return bool(getattr(config, switch, False)) or (user is not None and listed(user))
