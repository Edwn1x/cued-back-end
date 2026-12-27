"""How much was on the plate: what the coach is told about its own guesses (MEAL_PORTIONS_ENABLED), and the photo
block as the people on the meal builds are sent it.

Why. The amount is the largest source of error in a logged meal and the one no table can settle. In the 30 days
to 2026-12-26, 60% of logged foods had their amount sized by eye (84% of those from a photo), and on a typical
logged day two thirds of the calories rested on such a guess. Three things were in the way of doing better:

  the result of a log listed every guessed amount alike and told the coach to say all of them in one line. A cup
  of rice and two cups of arugula were asked about in the same breath, though being a third off on the first
  moves the day by 100 calories and on the second by 3.

  fat used in cooking was folded into a food's number or left out, so it could not be seen or taken off. (The
  first form of this build told the coach to add it to every cooked plate; on 30 weighed plates that added about
  100 calories a plate and made the totals worse, so it is counted where it shows or was said, as its own line.)

  the size of the bowl, mug or scoop a person eats from every day was worked out again from every photo, and
  never kept once they had said it.

Measured, 2026-12-26 (scripts/meal_truth.py, 60 weighed plates from Nutrition5k). From a photo the coach's
calories were typically 30 to 37% from the truth on Opus 5.5 and 27% on gpt-6.2-sol, the same photos missed the
same way run after run: the miss is in reading size from the picture. With these builds on, Opus 5.5 did not move
(37% to 39% on one sample of 30, 30% to 22% on the other) and gpt-6.2-sol moved a little (27% to 25%, plates within
10% of the truth 4 to 10 of 30). Nothing here reads a picture better; what it adds is for the turns after the
picture, which a set of single photos cannot score.

What this does, for the people it is on for.

  guessed(rows, meal_calories)   the log_meal result's line about the amounts sized by eye: each with the
                                 calories resting on it, largest first, and what share of the meal they are.
                                 A fact; which to ask about is the coach's call.
  PORTIONS                       paragraphs added to the photo block: which guesses matter, cooking fat as its
                                 own item where it shows, and keeping what they eat from once it is known.
  note(user)                     one short block on every reply turn, for the text meals: the same rule about
                                 what they eat from.

  estimation_prompt(user, text)  the photo block (prompts/meal_estimation.md) for this person: its paragraph on
                                 putting the portion in the description is replaced when their log_meal takes
                                 amounts (meal_parts.py), PORTIONS is added when this is on, and a line about
                                 the kept photo when photo_keep.py is on. For everyone else, `text` unchanged.
"""
from __future__ import annotations

import logging

import trial
import meal_parts
import photo_keep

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
    "how much they ate (`eaten`: 6 oz, 1.5 cups, 2 eggs) and the numbers you have with the amount those numbers "
    "are for (`reference`: per 100 g, per egg, per cup). Code does the multiplying, so pass the numbers as you "
    "know them and never scale them yourself. The description is the food and how it was made, with no amount "
    "in it; code adds the amount. Set `portion_guessed: true` on every item whose amount you sized by eye (how "
    "many eggs, how much yogurt, the spread on the toast). Log NOW with your best amounts rather than asking "
    "first, then say the amounts you guessed in ONE line so they can fix any of them at once (\"logged ~740: 2 "
    "eggs, 3/4 cup yogurt, 2 toasts w/ avocado + jam, fix any of those\"). A correction is a manage_log edit of "
    "that row's `amount`, never a re-log.\n"
)

PORTIONS = (
    "**Which guesses matter.** The log_meal result lists the amounts you sized by eye with the calories resting "
    "on each, largest first. The ones at the top are where being off changes their day, and they are the ones "
    "worth saying back; a guess with a handful of calories on it (the greens, a squeeze of lemon) needs no "
    "mention.\n\n"
    "**Fat used in cooking, when you can see it or they said it.** A sheen on the vegetables, a pool on the plate, "
    "a crust from the fryer, a dressed salad, or their own words (\"fried in butter\") are what to go by. Then give "
    "it its own item (\"cooking oil\", \"butter on the toast\", \"dressing\") sized by what you see, usually a "
    "teaspoon or two for one plate and seldom a full tablespoon, with `portion_guessed: true`, rather than folding "
    "it into the food's number: then it is in view, and \"no oil, air fryer\" takes one row off. When nothing "
    "shows it and they did not say, add none: a spoonful added to every cooked plate by habit made the totals of "
    "weighed plates worse (2026-12-26). A reference entry that already counts the fat (\"fried with oil\", \"made "
    "with butter\") needs no second line.\n\n"
    "**What they eat from, once you know it.** The size of their own bowl, mug, glass, shaker or scoop, and "
    "their usual amount of a staple (\"his rice bowl holds about 2 cups\", \"her scoop of whey is 31 g\", \"his "
    "usual chicken is 6 oz cooked\"), settles an amount a picture cannot. When they tell you one, or a "
    "correction shows one, keep it with remember (food_preferences), one line with the number in it. When one "
    "is on file, use it for the amount, and that amount is not a guess.\n"
)

KEPT = (
    "**This photo stays with you for a few hours.** look_at_photo shows you the picture again, so for this photo "
    "\"the image is gone next turn\" no longer holds. Still log now with your best amounts; when they correct "
    "one and the picture would settle it, look again before you edit the row.\n"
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
    """The photo block as this person is sent it. `text` itself for everyone the builds are off for."""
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
        if on(user):
            out = out.rstrip("\n") + "\n\n" + PORTIONS
        if photo_keep.on(user):
            out = out.rstrip("\n") + "\n\n" + KEPT
    except Exception as e:  # noqa: BLE001 — the block as everyone has it
        logger.warning("MEAL_ESTIMATION_PROMPT_FAILED user=%s err=%s", getattr(user, "id", user), e)
        return text
    return out
