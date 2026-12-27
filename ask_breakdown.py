"""Before the coach looks anything up or sends its computer, it breaks the ask down to the decision behind it.

What was there. An ask that needed legwork went out the way it came in, or bigger. The first real computer job
(2026-12-26): "What are good gyms near me in Stockton with day-pass prices". Two things were asked. The coach's
brief to its computer asked for seven per gym (drive distances, day-pass prices with checkout fees, free trials,
holiday hours, staffed hours, barbells and racks), and the computer then added its own: 21 map lookups for the
distances. 57 steps, six minutes, $1.17, a long text and a second text of links. What the person needed was where
to train that week: one gym, its price, a backup.

Founder, 2026-12-26: "some jobs are inherently hard and longer then others ... take down a users request and break
it down, distilling it to make it a really quick job and sometimes jobs will be big and longer and thats fine", and
then: "we first break down each task. like going back to first principles ... when a person asks things about task,
i feel like often times they overcomplicate them ... we can get an edge here."

What it becomes, for the people it is on for (trial.py: the founder's account first):

  the breakdown   a block on reply turns (BLOCK): what will they do with the answer, which facts change that, what
                  is already known about this person, the cheapest way to get the rest and when it is enough. The
                  answer is a pick, a backup and what was assumed. It is the coach's own reasoning before it reaches
                  for a tool: no extra model call, and no code deciding what an ask "really" is.
  the size        `use_computer` takes `size`, which the coach sets from what the breakdown left: `quick` (a few
                  facts for one decision) or `full` (the thing asked for is itself big). A quick job's brief tells
                  the computer to hand back only that and be done in about two minutes (QUICK_LINE). A full job
                  is sent exactly as before. The size is kept on the job so time and cost can be read by size.

What it leaves alone. The food ladder (prompts/meal_routing.md): a named brand or restaurant still gets its
look-up, which was put there on purpose after meals were logged from guesses. Check-ins, reminders and every other
path: the block rides replies only. The computer's standing instructions and its limits.

Off (ASK_BREAKDOWN_ENABLED, and not on the trial list): nothing is said, the tool has no `size`, and a `size` that
arrives anyway is ignored.
"""
from __future__ import annotations

SIZES = ("quick", "full")

BLOCK = """## BEFORE YOU LOOK ANYTHING UP OR SEND YOUR COMPUTER
An ask for information is standing in for a decision. People ask for more than the decision needs, and it is tempting to add still more to be safe. "Good gyms near me with day-pass prices" once became a brief with seven things to find per gym, 57 steps, six minutes of waiting and a long text. What they needed was where to train that week: one gym, its price, a backup.

So first, in your head:
1. What will they do with the answer?
2. Which facts would change what they do? Those are the whole job. Whether they can use it when they would go is always one: a place that is closed that week, sold out or members only is not an option, so check that for anything you name. A fact that would not change it is left out, however easy it is to get.
3. What do you already know that settles part of it? Where they are, what they train, what they can spend, what they said last week. A squat rack decides it for someone who lifts and not for someone who runs.
4. What is the cheapest way to get what is left: what you know, then one search, then one page, then your computer. And when is it enough? Usually the first answer that settles it. They did not ask for a survey.

Then answer like someone who knows the town: your pick, one backup, the one or two facts that decide it, and what you assumed if you had to assume. When there is a real deeper look to offer, offer it in a few words; they will say if they want it.

Ask them first only when the answer would change the job a lot (one visit or a month's membership) and nothing you know tells you.

Some jobs are big because the thing they asked for is big: a week's schedule as a file, flights compared in a sheet. Do those in full. This is about not making a small one big.

Food numbers are not part of this: a named brand or restaurant still gets its look-up, as the food rules say."""

# What a quick job's brief carries to the computer, above the job itself. A full job carries nothing extra.
QUICK_LINE = ("SIZE: quick. They are waiting on one decision. Hand back only what the job asks for, in a few lines, "
              "and aim to be done in about two minutes: stop at the first answer that settles each thing. Leave out "
              "the extras (screenshots, comparisons, background) unless the job asks for them, and say in PROBLEMS "
              "what you did not check.")

# The tool as the coach reads it with this on. One sentence of the description (how to write the brief) is swapped
# for the breakdown's version, and `size` is added and required: the coach decides, every time.
_BRIEF_AS_IT_WAS = (
    "`job` is the whole brief, written for a helper who "
    "knows nothing about them: what to do, where, the details that matter (dates, budget, their city or "
    "school, what they already ruled out), and what to hand back. ")
_BRIEF_FROM_THE_BREAKDOWN = (
    "Send it only for what is left after you have broken the ask down (BEFORE YOU LOOK ANYTHING UP): the facts "
    "that decide it and that a search or one page cannot give you. `size` says how big that is. `quick`: a few "
    "facts for one decision, which is most jobs; it hands back only those and aims to be done in about two "
    "minutes. `full`: the thing they asked for is itself big (a file, a comparison across many options, a plan "
    "built from several sites); it takes the minutes it needs, so tell them it will be a few. `job` is the brief, "
    "written for a helper who knows nothing about them: what to find or make, where, the details that change the "
    "answer (dates, budget, their city or school, what they already ruled out), and what to hand back. Ask for "
    "the deciding facts and nothing else: every extra thing in the brief is a minute they wait. ")
_SIZE_PROPERTY = {"type": "string", "enum": list(SIZES),
                  "description": "quick: a few facts for one decision (most jobs). full: what they asked for is itself big"}


def enabled(user) -> bool:
    import trial
    return trial.on("ASK_BREAKDOWN_ENABLED", user)


def context_block(user) -> str | None:
    """The breakdown, for a reply turn of someone it is on for."""
    return BLOCK if enabled(user) else None


def sized_tool(tool: dict) -> dict:
    """`use_computer` with the breakdown's brief sentence and a required `size`. The tool passed in is not changed."""
    assert tool["description"].count(_BRIEF_AS_IT_WAS) == 1
    schema = tool["input_schema"]
    return {**tool,
            "description": tool["description"].replace(_BRIEF_AS_IT_WAS, _BRIEF_FROM_THE_BREAKDOWN),
            "input_schema": {**schema,
                             "properties": {"job": schema["properties"]["job"], "size": _SIZE_PROPERTY,
                                            **{k: v for k, v in schema["properties"].items() if k != "job"}},
                             "required": ["job", "size"]}}


def size_of(user, tool_input: dict) -> str | None:
    """The size the coach gave, for someone it is on for. None otherwise: the job is sent as it always was."""
    if not enabled(user):
        return None
    size = str((tool_input or {}).get("size") or "").strip().lower()
    return size if size in SIZES else "full"       # no size said: the job keeps the room it always had
