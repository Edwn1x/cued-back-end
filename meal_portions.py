"""How much was on the plate: what the coach is told about its own guesses (MEAL_PORTIONS_ENABLED), and the photo
block as the people on the meal builds are sent it.

Why. The amount is the largest source of error in a logged meal and the one no table can settle. In the 30 days
to 2026-12-26, 60% of logged foods had their amount sized by eye (84% of those from a photo), and on a typical
logged day two thirds of the calories rested on such a guess. Three things were in the way of doing better:

  the result of a log listed every guessed amount alike and told the coach to say all of them in one line. A cup
  of rice and two cups of arugula were asked about in the same breath, though being a third off on the first
  moves the day by 100 calories and on the second by 3.

  fat used in cooking was folded into a food's number or left out. (The first form of this build told the coach
  to add it to every cooked plate as its own line; on 30 weighed plates that added about 100 calories a plate and
  made the totals worse. A milder rule changed nothing and cost thinking time, so nothing is said about it now.)

  the size of the bowl, mug or scoop a person eats from every day was worked out again from every photo, and
  never kept once they had said it.

Measured, 2026-12-26 (scripts/meal_truth.py, 60 weighed plates from Nutrition5k). From a photo the coach's
calories were typically 30 to 37% from the truth on Opus 5.5 and 27% on gpt-6.2-sol, the same photos missed the
same way run after run: the miss is in reading size from the picture. With these builds on, Opus 5.5 did not move
(37% to 39% on one sample of 30, 30% to 22% on the other) and gpt-6.2-sol moved a little (27% to 25%, plates within
10% of the truth 4 to 10 of 30). Nothing here reads a picture better; what it adds is for the turns after the
picture, which a set of single photos cannot score.

Two things tried on the picture itself the same day, with these builds off (60 plates, how far the calories
typically were from the truth): Opus 5.5 34%, Sonnet 5.6 37%, gpt-6.2-sol 25%, Fable 5.2 34% (30 plates). Every
Claude model read high (Opus +17%, Sonnet +33%); gpt-6.2-sol read small plates high and big plates low. Telling
the coach the true width of the frame ("the whole photo is about 19 inches wide", checked against the depth
images) helped none of them: Opus 31% but leaning +26% (small plates +71%), Sonnet 63%, gpt-6.2-sol 32%, Fable
56%. Given the scale they saw more food, so the miss is not a missing ruler. These are overhead cafeteria photos
of large plates, each run once.

What this does, for the people it is on for.

  guessed(rows, meal_calories)   the log_meal result's line about the amounts sized by eye: each with the
                                 calories resting on it, largest first, and what share of the meal they are.
                                 A fact; which to ask about is the coach's call.
  note(user)                     one short block on every reply turn, for the text meals: the same rule about
                                 what they eat from.

  estimation_prompt(user, text)  the photo block (prompts/meal_estimation.md) for this person: its paragraph on
                                 putting the portion in the description is replaced when their log_meal takes
                                 amounts (meal_parts.py). Nothing else is added to a photo turn. For everyone
                                 else, `text` unchanged.
"""
from __future__ import annotations

import logging

import trial
import meal_parts

logger = logging.getLogger(__name__)

SWITCH = "MEAL_PORTIONS_ENABLED"
SMALL_CAL = 40          # an amount with fewer calories than this resting on it is listed, and called small


def on(user) -> bool:
    return trial.on(SWITCH, user)


def guessed(rows: list[tuple], meal_calories: int) -> str:
    """`rows`: (meal id, description, calories) for each item of this log whose amount was sized by eye."""
    rows = sorted(rows, key=lambda r: -(r[2] or 0))
    listed = "; ".join(f"'{desc}' {cal or 0} cal [id {mid}]" for mid, desc, cal in rows)
    resting = sum(r[2] or 0 for r in rows)
    out = (f" | amounts you sized by eye, with the calories resting on each, largest first: {listed}. "
           f"That is {resting} of this log's {meal_calories} cal.")
    small = [r for r in rows if (r[2] or 0) < SMALL_CAL]
    if small and len(small) < len(rows):
        out += (f" Being a third off on '{rows[0][1]}' moves the day by about {round((rows[0][2] or 0) / 3)} cal; "
                f"on '{small[-1][1]}', by about {round((small[-1][2] or 0) / 3)}.")
    return out + " A correction to an amount is a manage_log edit on that id."


# The paragraph of prompts/meal_estimation.md that tells the coach to write the portion into the description. It
# is replaced for the people whose log_meal takes the amount as its own field. tests pin both ends to the file.
OLD_START = "**Put the portion in the log, flag the guess, and name every guess in one line.**"
OLD_END = "that row, never a re-log.\n"

AMOUNTS = (
    "**Give each food its amount, flag the ones you sized by eye, and log now.** In log_meal every item carries "
    "how much they ate (`ate`: '6 oz', '1.5 cups', '2 eggs') and its four numbers. A printed number (a label, a "
    "menu board) goes in as printed with the amount it is for in `per`, and code multiplies; your own estimate "
    "of a portion goes in for the amount in `ate`, with no `per`. The description is the food and how it was "
    "made, with no amount in it; code adds the amount. Set `portion_guessed: true` on every item whose amount "
    "you sized by eye (how "
    "many eggs, how much yogurt, the spread on the toast). Log NOW with your best amounts rather than asking "
    "first, then say the amounts you guessed in ONE line so they can fix any of them at once (\"logged ~740: 2 "
    "eggs, 3/4 cup yogurt, 2 toasts w/ avocado + jam, fix any of those\"). A correction is a manage_log edit of "
    "that row's `amount`, never a re-log.\n"
)

# Every reply turn, for the meals that come as text.
NOTE = (
    "## WHAT THEY EAT FROM\n"
    "The size of their own bowl, mug, glass, shaker or scoop, and their usual amount of a staple, settles an "
    "amount better than sizing it again each time. When they tell you one, or a correction shows one (\"that "
    "bowl is 2 cups\", \"my scoop is 31 g\"), keep it with remember (food_preferences), one line with the number "
    "in it. When one is on file, use it for the amount of that food, and that amount is not a guess."
)


def note(user) -> str:
    return NOTE if on(user) else ""


def estimation_prompt(user, text: str) -> str:
    """The photo block as this person is sent it. `text` itself for everyone the amounts build is off for.

    Only the one paragraph is swapped. Two more were added at first (which guesses to say back, cooking fat as
    its own line) and one about the kept photo; each cost about a second of thinking on every photo turn and
    none moved accuracy on 60 weighed plates, so they are gone: the log result already says which guesses carry
    the calories, and a kept photo is listed in the context of the turns that can use it."""
    out = text
    try:
        if meal_parts.on(user):
            start = out.find(OLD_START)
            end = out.find(OLD_END, start) if start >= 0 else -1
            if start >= 0 and end >= 0:
                out = out[:start] + AMOUNTS + out[end + len(OLD_END):]
            else:
                logger.warning("MEAL_ESTIMATION_PARAGRAPH_NOT_FOUND user=%s", getattr(user, "id", user))
                out = out + "\n\n" + AMOUNTS
    except Exception as e:  # noqa: BLE001 — the block as everyone has it
        logger.warning("MEAL_ESTIMATION_PROMPT_FAILED user=%s err=%s", getattr(user, "id", user), e)
        return text
    return out
