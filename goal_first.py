"""
The first conversation is about their goal (build plan step 3.1).

Founder, 2026-12-04: "we also want clear goals for each person, so that should be something
established and talked well through early on." From prod the same day: of 25 people since Oct 15
who texted at least twice and never finished setup, most still had about five things unknown
(what they eat, sleep, cooking, injuries, steps). Setup asked for too much before giving anything.

For the people the one loop is on for (intake.in_cohort), with goals on and GOAL_FIRST_ENABLED:

  - the first text asks what they are going for, using what the form said
  - the coach works out the date (goal_dates), says why, and puts the goal on file with a
    one-month milestone and a small week one (set_goal)
  - setup then needs only what week one needs (WEEK_ONE_FIELDS: their stats, days and time, what
    they train with, anything that hurts, and roughly what they eat now so the first number lands
    near it); everything else is learned later, and still stored whenever they mention it
  - setup is done when the goal is on file and those are in

Everything here is a filter or a piece of text over the existing setup machinery (absorb_turn,
maybe_complete, the SETUP block, the week-one close). Off = today's setup, untouched.
"""
from __future__ import annotations

import config

GOAL_FIELD = ("goal_talk", "what they want out of this, in their own words, a few months out — once they say it: "
                           "goal_dates, propose the date with the reason, then set_goal")
# What week one cannot be planned without. The form usually has the first three already.
# current_intake is here because of the numbers, not the week: without what they eat now the first
# calorie target is the full computed one (sim 2026-12-04: "3950 cal a day to start" → "3950 is way
# too much for me"), and with it the target starts near where they are and steps up.
WEEK_ONE_FIELDS = frozenset({"goal", "experience", "gender", "equipment", "height_weight", "workout_days",
                             "workout_time", "split_days", "injuries", "current_intake"})
HOOK_WITH_GOAL = ("hey {name}, it's cued. ur in. u put down {goal_label} on the form. what does that actually look "
                  "like for u a few months from now?")
HOOK_PLAIN = "hey {name}, it's cued. ur in. first thing: what are u actually going for, a few months from now?"


def enabled_for(user) -> bool:
    if not getattr(config, "GOAL_FIRST_ENABLED", False):
        return False
    import goals
    import intake
    return goals.enabled() and intake.in_cohort(user)


def filter_missing(user, missing: list) -> list:
    """Today's still-unknown list, cut down to what week one needs, with the goal first."""
    import goals
    out = [f for f in missing if f[0] in WEEK_ONE_FIELDS]
    return ([GOAL_FIELD] if goals.get(user) is None else []) + out


def hook_text(user, goal_label: str | None) -> str:
    name = (getattr(user, "name", None) or "").split()[0] if getattr(user, "name", None) else "there"
    if getattr(user, "goal", None) and goal_label:
        return HOOK_WITH_GOAL.format(name=name, goal_label=goal_label.replace(",", " and ").replace("_", " "))
    return HOOK_PLAIN.format(name=name)


def setup_rules(user, *, goal_on_file: bool, assume_rule: str, card: str) -> tuple[str, str]:
    """(the opening paragraph, the HOW block) of the SETUP block for this conversation."""
    opening = (
        "Your first text asked what they are going for. This first conversation is: their goal, the date it aims "
        "at, and week one. Nothing is computed yet: NO calorie or protein targets (no 'remaining', no daily number, "
        "no 'on track'), no card, no program. Code sends their numbers and their week the moment setup closes, and "
        "code decides when that is: when the goal is on file and STILL UNKNOWN is empty.")
    if goal_on_file:
        goal_part = (
            "- Their goal is on file (the GOAL block above). Don't re-ask it and don't re-announce it. What is left "
            "is only what week one needs.\n")
    else:
        goal_part = (
            "- THE GOAL COMES FIRST. When they say what they want, engage with it like a coach who has heard it "
            "before and has a take. Then call goal_dates and propose the date in ONE line with the reasoning out "
            "loud in a clause (\"fall's basically over, so i'd aim at end of spring, may 14, gives us 23 weeks\"), "
            "and ask if that's the right target. If they named their own date or event, use theirs.\n"
            "- A vague answer (\"get in shape\", \"idk\") gets ONE sharpening question that makes it concrete "
            "(\"what would u wanna see or be able to do by then\"). If it's still vague, take what they said as the "
            "destination and move on. Never ask it a third time.\n"
            "- When they agree to the date (or gave it), call set_goal in that same turn: the destination in their "
            "words, quoted in their_words; a one-month milestone you choose, sized for what sits before it "
            "(goal_dates tells you: finals, a break); and week one small enough to be nearly impossible to miss. "
            "Tell them the goal, the one-month mark and week one in your own words, short. If set_goal errors, "
            "do what the error says; never say a goal is saved when it isn't.\n")
    how = (
        "HOW THIS CONVERSATION WORKS\n"
        + goal_part +
        "- Then ask ONLY what is on STILL UNKNOWN, one thing per reply, the way a friend asks it and for a reason "
        "(\"what days can u actually make it, so week one fits ur schedule\"). While STILL UNKNOWN has entries, "
        "every reply ends with ONE question from it. Two only when they're about the same thing and joined with "
        "'and'. Never a list, never fields / profiles / forms / what you 'need'.\n"
        "- Steps, sleep, cooking, diet, apps and watches are learned later, on the job. Do NOT ask for them now. "
        "If they mention one, it's saved by code; just use it.\n"
        "- When set_goal has succeeded and STILL UNKNOWN has nothing left, ask NOTHING: code sends their numbers and "
        "their week right after your line, with its own question.\n"
        f"- {assume_rule}\n"
        "- If they ask you something, answer it first, fully. Never ask the same thing twice: RECENT CONVERSATION "
        "shows what you asked; a vague answer IS the answer.\n"
        "- Everything you can normally DO works right now and you do it in the same reply: a meal they mention or a "
        "photo → log_meal and say what it was with ~cal and protein (no targets to compare against), 'remind me' → "
        "set_reminder, a link / a menu / the calendar connect link / a search → the tool. Their stats, a pasted "
        "routine and a stated lift are saved by code before you see this: don't re-save them, don't ask again.\n"
        "- Never set targets, never send or start a workout card, never build or change a program during setup: "
        f"code does those. If they ask for a workout, say it's coming once u have {card}, in your words. Never say "
        "a card is loading, glitching, should pop up, or already went; never write a workout out as text.\n"
        "- 1-3 short sentences, one paragraph, no `---`, no greeting. Decide your ONE question before you write, "
        "then write the reply once.")
    return opening, how
