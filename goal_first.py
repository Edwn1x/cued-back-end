"""
The first conversation is about their goal (build plan step 3.1).

Founder, 2026-12-04: "we also want clear goals for each person, so that should be something
established and talked well through early on." From prod the same day: of 25 people since Oct 15
who texted at least twice and never finished setup, most still had about five things unknown
(what they eat, sleep, cooking, injuries, steps). Setup asked for too much before giving anything.

For the people the one loop is on for (intake.in_cohort), with goals on and GOAL_FIRST_ENABLED:

  - the first two texts are a hello and the question of what they are going for, using what
    the form said
  - the coach works out the date (goal_dates) and says why
  - it asks them to walk through a normal day, reasons about what to start with (food, movement,
    sleep or training: not training by default) and records that with the goal
  - setup then needs only what that start needs (needed_fields); everything else is learned
    later, and still stored whenever they mention it
  - setup is done when the goal is on file and those are in

Everything here is a filter or a piece of text over the existing setup machinery (absorb_turn,
maybe_complete, the SETUP block, the week-one close). Off = today's setup, untouched.
"""
from __future__ import annotations

import config

GOAL_FIELD = ("goal_talk", "their goal on file: what they want in their own words, the date, where they are starting "
                           "from (a normal day), and what week one starts with — set_goal closes this")
# What setup still needs depends on what week one starts with (goals.FOCI). Founder, 2026-12-04:
# "not everything should be about getting them into the gym right away. a good coach would reason
# about what is the best way to approach their goal, whether its food, being more active in
# general, getting more steps, sleeping more or better ... perhaps even just going through a
# regular day/s or week with them to get an idea of their week and their life".
#
# Always: what the form asks (usually there already) and height and weight, so the numbers exist
# when setup closes. Training in the start: what a week of sessions needs. Food in the start: what
# they eat now, so the first calorie number lands near it (sim 2026-12-04: without it the close
# said "3950 cal a day to start" to someone eating 2000).
ALWAYS_FIELDS = frozenset({"goal", "experience", "gender", "height_weight"})
TRAINING_FIELDS = frozenset({"equipment", "workout_days", "workout_time", "split_days", "injuries", "current_intake"})
FOOD_FIELDS = frozenset({"current_intake"})
LIFTING_ONLY_FIELDS = frozenset({"equipment", "split_days"})


def needed_fields(user) -> frozenset:
    """The setup fields this person's start needs. Before a goal is on file: only the always ones
    (the goal conversation comes first; what else is needed is not known until the start is chosen)."""
    import goals
    g = goals.get(user)
    if g is None:
        return ALWAYS_FIELDS
    focus = goals.focus(user)
    if focus is None:                                   # a goal with no start chosen: plan a training week, as before
        return ALWAYS_FIELDS | TRAINING_FIELDS
    need = set(ALWAYS_FIELDS)
    if "training" in focus:
        need |= TRAINING_FIELDS
        try:
            import what_they_train
            if not what_they_train.lifting(user):
                need -= LIFTING_ONLY_FIELDS      # their training is something else: no split or gym kit to ask for
        except Exception:  # noqa: BLE001
            pass
    if "food" in focus:
        need |= FOOD_FIELDS
    return frozenset(need)


# The first two texts, in the founder's words (2026-12-04): a hello, then the goal question.
# Two separate texts. The no-goal-on-the-form variant of the second is adapted from his.
HOOK_HELLO = "Hey {name}, it's your cued coach! \U0001F44B"
HOOK_WITH_GOAL = ("You put down {goal_label} on the form. To get a better understanding of your goals, what does that "
                  "actually look like for you a few months from now?")
HOOK_PLAIN = "To get a better understanding of your goals, what are you actually going for a few months from now?"
# Someone a friend invited (invites.py): the hello names the friend once, first name only.
HOOK_HELLO_INVITED = "Hey {name}, it's your cued coach! \U0001F44B {inviter} said you'd be down."
HELLO_TYPE = "onboarding_hello"      # the hello is not a setup turn: it is not counted as one


def enabled_for(user) -> bool:
    if not getattr(config, "GOAL_FIRST_ENABLED", False):
        return False
    import goals
    import intake
    return goals.enabled() and intake.in_cohort(user)


def filter_missing(user, missing: list) -> list:
    """Today's still-unknown list, cut down to what week one needs, with the goal first."""
    import goals
    need = needed_fields(user)
    out = [f for f in missing if f[0] in need]
    return ([GOAL_FIELD] if goals.get(user) is None else []) + out


def hook_texts(user, goal_label: str | None, inviter: str | None = None) -> tuple[str, str]:
    """(the hello, the goal question): two texts. `inviter`: the first name of the friend whose
    invite brought them in, when there is one."""
    name = (getattr(user, "name", None) or "").split()[0] if getattr(user, "name", None) else "there"
    hello = (HOOK_HELLO_INVITED.format(name=name, inviter=inviter) if inviter
             else HOOK_HELLO.format(name=name))
    if getattr(user, "goal", None) and goal_label:
        return hello, HOOK_WITH_GOAL.format(goal_label=goal_label.replace(",", " and ").replace("_", " "))
    return hello, HOOK_PLAIN


def setup_rules(user, *, goal_on_file: bool, assume_rule: str, card: str) -> tuple[str, str]:
    """(the opening paragraph, the HOW block) of the SETUP block for this conversation."""
    opening = (
        "Your first text asked what they are going for. This first conversation is: their goal, the date it aims "
        "at, where they are starting from, and a week one built on that. Nothing is computed yet: NO calorie or protein targets (no 'remaining', no daily number, "
        "no 'on track'), no card, no program. Code sends their numbers and their week the moment setup closes, and "
        "code decides when that is: when the goal is on file and STILL UNKNOWN is empty.")
    if goal_on_file:
        goal_part = (
            "- Their goal is on file (the GOAL block above), with what week one starts with. Don't re-ask it and "
            "don't re-announce it. What is left is only what that start needs.\n")
    else:
        goal_part = (
            "- THE GOAL COMES FIRST. When they say what they want, engage with it like a coach who has heard it "
            "before and has a take. Then call goal_dates and propose the date in ONE line with the reasoning out "
            "loud in a clause (\"fall's basically over, so i'd aim at end of spring, may 14, gives us 23 weeks\"), "
            "and ask if that's the right target. If they named their own date or event, use theirs. A vague answer "
            "(\"get in shape\", \"idk\") gets ONE sharpening question (\"what would u wanna see or be able to do by "
            "then\"); if it's still vague, take what they said and move on.\n"
            "- THEN FIND OUT WHERE THEY ARE STARTING FROM, before you plan anything. Usually one open ask: "
            "\"walk me through a normal day for u, wake up to sleep: what u eat, when u move, when u crash\" (or a "
            "normal week, when the goal is about showing up). Skip it only if they already told you. What they "
            "describe is a NORMAL day, not today: don't log_meal it. Code saves what it can from it (sleep, food, "
            "how active they are).\n"
            "- What they have tried before and why it stopped working is worth knowing: the reason it broke last "
            "time is what you build around. If they bring it up, use it and pass it to set_goal as tried_before. If "
            "they don't, ask it later in week one, on its own. Never stack it on another question (live smoke test "
            "2026-12-05: \"What happened in late August that made you stop, and what does a normal day look like for "
            "you\" is two asks in one text).\n"
            "- THEN REASON ABOUT THE APPROACH. From their goal and their day, pick what week one starts with: food, "
            "movement (steps, being more active), sleep, or training. It is NOT training by default. Someone who "
            "wants to lose fat and drinks 450 cal a day starts with the drinks. Someone who has never lifted and is "
            "nervous about the gym starts with walking or food, or one short session, not a 4-day split. Someone "
            "already lifting 5 days starts with what's missing around it (food, sleep). One thing, two at most. Say "
            "what you'd start with and why in a clause, and make week one small enough to be nearly impossible to "
            "miss (\"this week just swap one drink a day for the zero version\").\n"
            "- THEN call set_goal, in that same turn: the destination in their words, quoted in their_words; the "
            "date; goal_kind (what kind of goal it is, from what they SAID, since their numbers are computed from "
            "it); focus (what week one starts with) and approach (why, one line); a one-month milestone sized for "
            "what sits before it; and the week target. Tell them in your own words, short. If set_goal errors, do "
            "what the error says; never say a goal is saved when it isn't.\n")
    how = (
        "HOW THIS CONVERSATION WORKS\n"
        + goal_part +
        "- Once the goal is on file, ask ONLY what is left on STILL UNKNOWN, one thing per reply, the way a friend "
        "asks it and for a reason. Every reply ends with ONE question while something is still open: about their "
        "goal, their day, or (once the goal is on file) the next thing on STILL UNKNOWN. Two only when they're "
        "about the same thing and joined with 'and'. Never a list, never fields / profiles / forms / what you "
        "'need'.\n"
        "- Anything their start doesn't need is learned later, on the job. Don't interview for it. If they mention "
        "it, it's saved by code; just use it.\n"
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
