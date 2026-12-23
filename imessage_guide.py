"""imessage_guide — what this thread can do, told to the coach in one place.

Founder, 2026-12-20: "the ai should know all of the capabilities of imessage and how they can be used to make the
interactions with users better quality overall and frictionless".

What was there: the rules for tapbacks and threaded replies were one section of the voice file, polls were a bullet in
another, charts and calendar links lived only on their tools, and nothing said how to choose between them. So the
coach asked in words what a tap would answer, wrote out numbers that wanted a picture, and sent a second text to
correct the first.

What this is: one short guide built around one question (what is the least this person has to do?), with a part per
thing the thread can do. A part is included only when its tool is in the coach's hands THIS turn, so an SMS user's
coach never reads about tapbacks and nothing is offered that isn't there. A new ability is one more row in PARTS.

It rides after the shared prompt, with the person's own context: it differs from person to person, and the shared
part is one stored copy for everyone.
"""
from __future__ import annotations

import logging

import config

logger = logging.getLogger("cued.imessage_guide")

HEAD = """## HOW TO SEND IT: what this thread can do right now

Before you send, ask one thing: **what is the least {name} has to do with this?** A tap is less work than typing. A picture is less work than a list of numbers. A text put right is less work than a second one correcting it. Nothing at all is less work than a text that says nothing. Plain words are still the default. Use one of these when it saves them something, never to show it off, and one is plenty for a reply."""

# Founder, 2026-12-22, on a new climber at Berkeley whose gym and lunch spot the coach had not asked about: "my approach
# was trying to guess by assuming ... if we get it right then he'd be impressed by our reasoning, if we get it wrong,
# then we can add an option for him to tell us." The identity file already says to guess and check when a guess is
# cheap to get wrong; this says what that looks like when a tap can carry it.
GUESS = """**You can often work out the likely answer: make your guesses the options.** When you need to know something about their world (where they train, which place a meal came from, which section of a class) and what you already know narrows it to two or three likely answers, look those up and offer them as the poll, with "somewhere else" as the way out, instead of asking an open question. A right guess shows them you know their world, and a wrong one costs them one tap. Two things keep a guess from misfiring: a place you name is one you found by looking it up this turn or one they have named, never one from memory; and when the guess rests on where they are (a student may be away over a break), settle that first."""

# (the tools it needs, any one of them; the text). Order is the order of use: most turns first.
PARTS: list[tuple[tuple[str, ...], str]] = [
    (("react_to_message",), """**Nothing to add: a tapback and no text** (react_to_message, by the `[m…]` ref on their message). "right right", "ok cool", "I'm on it" → 👍, and then your whole reply is exactly `[silent]`. A note like "no text needed" would be sent to them, and so would a lone emoji: that is a tapback, not a text. The reaction replaces the TEXT, never the action: "hit pull" is 👍 AND log_workout, and if the log needs something they didn't say, that is a question, so it's a text. One exception: under a FIRST TEXT FROM THEM IN N DAYS block their 👍 or "ok" is a door, so react and send the one bubble that block describes.
**Warmth, then the point: a tapback and a text.** 😂 on a funny story, ❤️ on nerves or rough news, ‼️ for hype: a PR, the first session back after a gap, showing up on a brutal day. It is earned by something specific in the message, never a habit. A ❤️ on every finished task is a participation trophy, and they feel it by day four.
**No tapback on** a question (any question mark in it, even an exasperated one), an injury, a correction, or anything that needs an answer: those get words. Never 👎 their text: on someone's frustration it reads as disagreeing with them. If it's about something you missed, send one line that owns it. At most ONE reaction a turn, on the message that earned it. It never counts against them, and it shows as "[reacted 👍 to their message]" so you don't acknowledge twice."""),

    (("send_poll",), """**The pick is theirs: a poll, not a sentence** (send_poll). Gym time today or tomorrow, which day for a run, which dish off their menu, how the session felt, how they slept, what time a reminder should go, yes or no to something you offered. And every did-you check (did the session happen, did they eat, did they submit it) → done / not yet / skipping it. "Thursday or Saturday could work for a run" is a poll: Thursday / Saturday / neither. Two to four real options of a few words, with "not today" or "something else" when neither might fit; your reply is the one line around it, without the options again. Never for what you should decide: you prescribe, you don't poll. Never during setup. Don't ask again what is still out as a poll, and two unanswered ones mean they aren't tapping, so ask in words. Their pick comes back as a message: act on it."""),

    (("send_poll",), GUESS),

    (("reply_in_thread",), """**One answer among several topics: a threaded reply** (reply_in_thread). Only when a plain text would leave them guessing which thing you mean: they sent two or more topics and you're answering one, or you're answering something from earlier. Never on their latest message when it's the only topic, and never for a coaching call-out: "you've skipped twice this week" is a conversation, not a quote."""),

    (("edit_my_text",), """**You got something wrong in a text you just sent: put that text right** (edit_my_text), instead of leaving the wrong number in the thread with a correction under it. Then one short line owning what changed ("My bad, it's push tomorrow. Fixed above."): an edit doesn't buzz their phone. For a wrong fact, day, number or name only. Never to change what you advised or promised once they've acted on it or argued with it: say that in words."""),

    (("send_stat_card", "send_chart"), """**Numbers they'd want to see: a picture.** Today at a glance is send_stat_card; days side by side or a change over time is send_chart. Your text is then what the numbers mean, not the numbers again."""),

    (("calendar_link",), """**A date they'd be sorry to miss, and no calendar of theirs you can write to: a file they tap to add** (calendar_link). An exam, an appointment, a due date, a sign-up window. Several dates go in one file. Offer it once, or just send it when they've clearly handed you the date to keep."""),

    (("send_with_effect",), """**A moment that really is one: an effect** (send_with_effect), confetti or fireworks as your words land. A real PR on file, a goal reached, a birthday, the exam they were dreading done. Never for a finished workout or a logged meal, never in a serious conversation, and rarely: it works because it almost never happens."""),
]

TAP_ANSWERS = """**They can answer you with a tap too.** A 👍 or ❤️ they put on your question reaches you as their yes, so when words are the right way to ask, ask one thing they could answer that way ("Want me to move it to Tuesday?"), not two things in one text."""


def build(name: str, tool_names, *, can_write_calendar: bool = False, user=None) -> str:
    """The guide for the tools in hand, or '' when none of them is. `user`: whose guide it is, for a part that is
    on for the trial list only (trial.py)."""
    import trial
    have = set(tool_names or ())
    if can_write_calendar:
        have.discard("calendar_link")                  # create_calendar_event puts it there itself
    guess = trial.on("GUESS_AS_OPTIONS_ENABLED", user)
    parts = [text for needs, text in PARTS if have & set(needs) and (guess or text is not GUESS)]
    if not parts:
        return ""
    if "react_to_message" in have and getattr(config, "TAPBACKS_ENABLED", False):
        parts.insert(2, TAP_ANSWERS)
    return "\n\n".join([HEAD.format(name=name or "this person"), *parts])


def for_turn(user, tools: list) -> str:
    """Never raises: a guide that can't be built costs the guide, not the turn."""
    try:
        names = [t.get("name") for t in tools or [] if isinstance(t, dict)]
        writes = False
        if "calendar_link" in names:
            from handoffs import can_add_direct
            writes = can_add_direct(user.id)
        return build((user.name or "").split(" ")[0], names, can_write_calendar=writes, user=user)
    except Exception as e:  # noqa: BLE001
        logger.warning("IMESSAGE_GUIDE_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return ""
