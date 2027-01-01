"""
Onboarding Agent — Cued
========================
Getting to know a new friend over text (founder, 2026-09-11) — with the fixes from
user 47 (2026-09-30: 27 coach turns, no workout; "168 cm" never parsed; "i got
everything i need" ×3; a card asked for ×5 and called "glitching"; the activation
text read as "you're set up").

The objective facts come from the signup form (signup_stats.py: height, weight, days,
time, diet, apps, steps) — the coach never asks for a number the form holds. Each
exchange here:
1. Parse the stats in CODE first — metric or imperial (168cm / 50kg / 5'6 / 120 lbs)
   — then the extractor for everything else, given the coach's previous message.
2. Store what was found.
3. Reply as the friend (prompts/identity.md): engage the specific thing they said;
   if — and only if — what they said gives a natural reason, weave in ONE question
   that would teach us one of the still-unknown fields. Never a list BY DEFAULT.
   The big ask and the two-field bundle are kept for when they're appropriate
   (they ask for the list, the conversation has run long, one or two left) — see
   _intake_mode(). The model can never send a card and never claims one is coming.
4. Nothing still unknown → ONE code summary (real numbers) and completion in the
   SAME message — no "sound right?" round trip; corrections go to the coach's tools.
   Then the first card (workouts/card_setup.py).
5. They ask for a workout and the card-critical fields (height/weight, days,
   injuries) are in → complete right then; the rest is learned during coaching.
The hook says what's happening ("ur in … gonna get to know u a bit first, then ur
first workout") so nobody mistakes it for being set up already.
"""

import os
import json
import logging
import re
import threading
from datetime import datetime, timezone, timedelta

from anthropic import Anthropic
import config
from config import ANTHROPIC_API_KEY, COACH_MODEL
from sms import send_sms
from profile_page import profile_url
from macro_calculator import calculate_targets
from plain_voice import cap_first
from workouts.templates import day_label as _day_label
from cost_tracking import track as track_usage
from llm_client import make_client

logger = logging.getLogger("cued.onboarding")
client = make_client()

SKILLS_DIR = os.path.join(os.path.dirname(__file__), "skills")


def load_skill(skill_name: str) -> str:
    path = os.path.join(SKILLS_DIR, skill_name, "SKILL.md")
    try:
        with open(path) as f:
            content = f.read()
        if content.startswith("---"):
            end = content.find("---", 3)
            if end != -1:
                content = content[end + 3:].lstrip("\n")
        return content
    except FileNotFoundError:
        return ""


# Data points the coach needs to collect, in priority order
# Each entry: (field_name, question_context, priority)
REQUIRED_FIELDS = [
    ("height_weight", "height and weight"),
    ("occupation", "what they do — student, desk job, physical work, etc."),
    ("activity_level", "how active they are outside the gym — sedentary desk life, walking campus, on their feet all day"),
    ("avg_steps", "average daily step count — if they don't know, tell them where to check: iPhone Health app under Browse > Activity > Steps, or Google Fit / Samsung Health on Android"),
    ("workout_days", "how many days per week they can train"),
    ("workout_time", "what time they prefer to work out"),
    ("current_split", "whether they already have a workout routine — PPL, upper/lower, full body, bro split, or if they need one built"),
    ("cooking_situation", "food situation — do they cook at home, eat at a dining hall, mostly eat out, or a mix"),
    ("current_intake", "roughly how much they eat in a normal day right now — a calorie guess, or 'no idea'"),
    ("diet", "dietary preferences or restrictions — vegetarian, vegan, allergies, halal, or no restrictions"),
    ("injuries", "any injuries or physical limitations"),
    ("wake_sleep", "when they typically wake up and go to bed"),
    ("existing_tools", "fitness apps or wearables they currently use"),
]

# Training-specific fields — skipped for nutrition-only users
TRAINING_FIELDS = {"workout_days", "workout_time", "current_split", "injuries"}

# Fields the first card and the targets cannot do without. When they ask for a
# workout and these are in, onboarding completes right then (the rest is learned
# during coaching); when they're not, the reply asks for exactly these.
CARD_CRITICAL = {"height_weight", "workout_days", "injuries", "split_days"}

# The hook. One template now: who this is, that they're in, what happens next, and
# a low-effort question. The old A/B openers ("did you know the average person sets
# the same goal 3 years in a row…") read as a finished setup — user 47 thought she
# was live and texted "can I get a workout card?" five times.
# Founder 2026-10-09: say it's a setup, and that the features walkthrough comes after —
# the card is no longer promised here (it comes last, see setup_sequence.py).
HOOK_TEMPLATES = [
    {"id": "hook_setup",
     "text": "Hey {name}, it's cued. You're in. Quick setup before I can actually help: going to get to know you "
             "a bit over the next few texts, then run you through everything I can do. How's your day going"},
]
HOOK_ACTIVATED_TEXT = ("Hey {name}, it's cued. Your spot's open. Quick setup before I can actually help: going to get "
                       "to know you a bit over the next few texts, then run you through everything I can do. "
                       "How's your day going")
# Someone who came in off a friend's invite (invites.py): the first text names the friend once,
# first name only, then goes on as usual.
HOOK_INVITED_TEXT = ("Hey {name}, it's cued. {inviter} said you'd be down. Quick setup before I can actually help: "
                     "going to get to know you a bit over the next few texts, then run you through everything I can do. "
                     "How's your day going")

GOAL_LABELS = {
    "fat_loss": "losing fat",
    "muscle_building": "building muscle",
    "fat_loss,muscle_building": "recomp",
    "muscle_building,fat_loss": "recomp",
    "general_fitness": "getting healthier",
    "endurance": "building endurance",
    "strength": "getting stronger",
}


def _goal_label(goal_str: str) -> str:
    """The goals they ticked, as a person would say them: "building muscle and getting stronger"; three as "losing fat,
    building muscle and getting stronger"; four or more as the first two "and more". Before 2026-12-22 a multi-pick
    read "fat loss and muscle building and strength and general fitness and endurance" (4 sign-ups ticked all five)."""
    s = (goal_str or "").strip()
    if not s:
        return "your goal"
    if s in GOAL_LABELS:
        return GOAL_LABELS[s]
    parts = [p.strip() for p in s.split(",") if p.strip()]
    said = []
    for p in parts:
        label = GOAL_LABELS.get(p, p.replace("_", " "))
        if label not in said:
            said.append(label)
    if len(said) >= 4:
        return f"{said[0]}, {said[1]} and more"
    return said[0] if len(said) == 1 else ", ".join(said[:-1]) + " and " + said[-1]


def _determine_coaching_branch(user) -> str:
    """Return 'training_nutrition' or 'nutrition_only' based on the user's goal."""
    training_goals = {"muscle_building", "strength", "fat_loss", "general_fitness", "endurance"}
    goal_parts = set((user.goal or "").replace(" ", "").split(","))
    if goal_parts & training_goals:
        return "training_nutrition"
    # No goal on file yet (the form lets it be skipped, 2026-11-15) is UNKNOWN, not
    # "no gym": the default branch, as the old general_fitness default was — the
    # goal is the first thing onboarding asks, so the branch is set once they answer.
    if not goal_parts - {""}:
        return "training_nutrition"
    return "nutrition_only"


def _is_nutrition_only(user) -> bool:
    """True when goal indicates no gym component. Used during collection before coaching_branch is set."""
    return _determine_coaching_branch(user) == "nutrition_only"


def _is_berkeley_student(user) -> bool:
    """Heuristic: True if the user appears to be a Berkeley student. A row with a declared kind
    (person.py) is not a heuristic: it is their stored place."""
    import person
    if person.declared(user):
        return person.at_berkeley(user)
    occ = (user.occupation or "").lower()
    if any(sig in occ for sig in ["uc berkeley", "berkeley", "cal student", "ucb"]):
        return True
    if user.year in ("freshman", "sophomore", "junior", "senior", "transfer"):
        return True
    if getattr(user, "which_gym", None) in ("rsf", "dorm"):
        return True
    return False


def _assume_student(user) -> bool:
    """The safe bet that a number texting cued is a Berkeley student — unless what's on file
    says otherwise: an occupation that isn't a college student's, or (no class year, no
    Berkeley signal) a sign-up age past ONBOARDING_ASSUME_STUDENT_MAX_AGE."""
    import person
    if person.declared(user):
        return person.is_college_student(user)
    if _is_berkeley_student(user):
        return True
    from connect_offers import is_student
    if (getattr(user, "occupation", None) or "").strip():
        return is_student(user)
    cap = int(getattr(config, "ONBOARDING_ASSUME_STUDENT_MAX_AGE", 24) or 0)
    age = getattr(user, "age", None)
    if cap and isinstance(age, int) and age > cap:
        return False
    return True


def _split_hint(user) -> str:
    """The split ask, shaped by the signup's experience (founder, 2026-10-13: "since i put my
    experience 6 months-2 years, it should have assumed that i already had a routine
    going"). 6 months+ → ASSUME they run something and ask what; newer → ask whether."""
    exp = (getattr(user, "experience", None) or "none").lower()
    if exp in ("intermediate", "advanced"):
        return ("what split they run — they've trained 6+ months (signup), so ASSUME they run something and "
                "ask WHAT, never whether: 'what split u run and which days u hit what' (ppl, upper/lower, "
                "full body, bro split). If it turns out they don't, offer to build one then")
    return ("what split they run — ask neutrally: 'u already got a routine or want me to build one'; if they "
            "have one: 'what split u run and which days u hit what' (ppl, upper/lower, full body, bro split)")


def _get_missing_fields(user, *, include_optional: bool = False) -> list:
    """Return list of (field_name, question_context) for fields still null.

    include_optional=True also lists what setup has stopped waiting for (a step count after two
    asks): the extractor reads with it, so a number that arrives late is still stored."""
    try:
        import setup_close
        if setup_close.finished(user):
            return []                      # the coach closed setup (finish_setup): nothing more is required
    except Exception:  # noqa: BLE001
        pass
    missing = []
    nutrition_only = _is_nutrition_only(user)

    # The sign-up form (2026-11-14) lets people skip everything but name, number,
    # occupation and consent; what they skipped arrives NULL, never a default
    # (2026-11-15), and is asked here FIRST — the program and the calorie math hang
    # on it. The root page's chat still sends all four, so its users skip this block.
    if not user.goal:
        missing.append(("goal", "what they're training for — fat loss, muscle, strength, endurance, or just getting "
                                "in shape. Ask it plainly ('what u tryna get out of this'); 'just wanna be healthier' "
                                "is general_fitness, 'cut' is fat_loss, 'bulk' is muscle_building"))
    if not user.experience:
        missing.append(("experience", "how long they've been training — never, under 6 months, 6 months to 2 years, "
                                      "or 2+ years. Ask plainly ('how long u been lifting'); 'never really' is none"))
    if not nutrition_only and not user.equipment:
        missing.append(("equipment", "what they have to train with — a full gym, a limited gym (dorm / apartment), a "
                                     "home setup, or just bodyweight. Ask plainly ('u got a gym or working with "
                                     "what's at home')"))
    if not user.gender:
        missing.append(("gender", "their sex, for the calorie math only — ask it plainly and ONCE ('last boring one, "
                                  "for the calorie math: male or female? totally fine to skip'); 'rather not say', "
                                  "'skip' or a dodge is a COMPLETE answer (prefer_not_to_say) — never re-ask"))

    if not user.height_ft or not user.weight_lbs:
        missing.append(("height_weight", "height and weight"))
    student = _assume_student(user)
    if not user.occupation and not student:
        missing.append(("occupation", "what they do for work — ask it plainly ('what do u do for work'). They are past college age on the sign-up: do NOT assume a student, never ask a major, never mention berkeley, a campus, classes or a dining hall"))
    elif not user.occupation:
        missing.append(("occupation", "what they do — ASSUME a UC Berkeley student and say so, NAMING berkeley the first time ('im assuming ur a berkeley student? what major, and any part time job' — 'student here' alone cost a round trip live 2026-10-11: 'Here?'); if they're working, at another school, or not a student, take it in stride and go from there"))
    if not user.activity_level or user.activity_level == "lightly_active":
        missing.append(("activity_level", "how active they are outside the gym — sedentary desk life, walking around campus, on their feet all day"
                        if student else "how active they are outside the gym — at a desk most of the day, or on their feet"))
    if user.avg_steps is None and (include_optional or not _steps_asked_enough(user)):
        missing.append(("avg_steps", "average daily step count — if they don't know, tell them: iPhone Health app (Browse > Activity > Steps), or Google Fit / Samsung Health on Android. Most phones track this automatically."))
    if not nutrition_only:
        if not user.workout_days:
            missing.append(("workout_days", "how many days per week they can train"))
        if not user.workout_time:
            missing.append(("workout_time", "what time they prefer to work out"))
        # A split label without its days can't become a card (user 43's bro split →
        # full_body). Ask for the grouping when the label leaves it open.
        if (user.current_split in ("bro_split", "bro", "custom") and not (getattr(user, "split_days", None) or [])
                and len(getattr(user, "custom_templates", None) or {}) < 2):
            missing.append(("split_days", "which days they hit what — plain words: 'what do u hit each day' (chest+bis / back+tris / legs+shoulders, or chest / back / shoulders / arms / legs)"))
        if user.current_split is None:
            if user.experience == "none":
                _auto_fill_current_split_none(user)
            else:
                missing.append(("current_split", _split_hint(user)))
    if not user.cooking_situation:
        missing.append(("cooking_situation", "food situation — do they cook at home, eat at a dining hall, mostly eat out, or a mix"
                        if student else "food situation — do they cook at home, mostly eat out / order in, or a mix"))
    # What they eat NOW (2026-10-27, user 77: ate ~2000, was handed 3100 — "I cannot afford that
    # much food"). The one input the equations never see; the first target ramps from it
    # (macro_calculator). 0 = asked, no idea — that is a complete answer, never re-asked.
    # With INTAKE_FROM_LOGS_ENABLED it is never asked and setup does not wait for it (intake_from_logs.py).
    if (getattr(config, "INTAKE_ASK_ENABLED", True) and not getattr(config, "INTAKE_FROM_LOGS_ENABLED", False)
            and getattr(user, "reported_intake", None) is None):
        missing.append(("current_intake", "roughly how much they eat in a normal day right now — a calorie "
                        "guess if they have any idea ('like 2000?'), and 'no idea' is a full answer: ask ONCE, "
                        "a guess is fine, never push for precision ('roughly how many cals u think u eat in a "
                        "normal day — a guess is fine, so is no idea'); it's what makes the first number land "
                        "where they can actually eat"))
    # Known once EITHER typed column is filled: a person who names what they won't
    # eat has told you their diet. Live 2026-09-22 (user 42): "I don't eat mushrooms
    # tofu and raw fish" fit no diet label → null → onboarding parked on `diet` while
    # the coach said "i think i got everything i need on u now".
    if not user.diet and not (getattr(user, "restrictions", None) or "").strip():
        missing.append(("diet", "dietary preferences or restrictions — vegetarian, vegan, allergies, halal, or no restrictions"))
    if not nutrition_only and user.injuries is None:
        missing.append(("injuries", "any injuries or physical limitations"))
    if not user.wake_time or not user.sleep_time:
        missing.append(("wake_sleep", "roughly when they're up and when they go to sleep — ask ONCE, as a rough range ('roughly when r u up and when do u sleep'); say 'sleep', never 'crash'; a vague answer ('late', 'all over the place') is final: code pins an estimate and you say it"))
    if user.existing_tools is None:
        missing.append(("existing_tools", "fitness apps or wearables they currently use"))

    # The goal-first conversation (goal_first.py): setup needs the goal and only what week one
    # needs. The rest is learned later, and still read by the extractor (include_optional).
    if not include_optional:
        try:
            import goal_first
            if goal_first.enabled_for(user):
                missing = goal_first.filter_missing(user, missing)
        except Exception as e:  # noqa: BLE001 — never cost a turn; today's list stands
            logger.warning("GOAL_FIRST_FILTER_FAILED user=%s err=%s", getattr(user, "id", None), e)
    return missing


def _auto_fill_current_split_none(user) -> None:
    """
    Write current_split = 'none' to the DB for users who indicated they don't
    currently train. Called when experience == 'none' so we skip the split
    question — there's nothing to ask about.
    """
    from models import get_session, User as UserModel
    session = get_session()
    try:
        user_row = session.get(UserModel, user.id)
        if user_row and user_row.current_split is None:
            user_row.current_split = "none"
            session.commit()
            # Update the in-memory object so _get_missing_fields sees the new value
            user.current_split = "none"
            logger.info(f"Auto-filled current_split=none for {user_row.name} (experience=none)")
    except Exception as e:
        logger.error(f"Failed to auto-fill current_split for user {user.id}: {e}")
    finally:
        session.close()


def _get_experience_context(user) -> str:
    """Return coaching tone guidance based on experience level."""
    exp = user.experience or "none"

    if exp == "none":
        return (
            "This user has NEVER trained before. Explain concepts briefly as you go — "
            "don't assume they know what a training split is, what macros are, or how "
            "calorie targets work. Be encouraging without being patronizing. "
            "Frame starting as the hardest part — they already did it."
        )
    elif exp == "beginner":
        return (
            "This user has been training UNDER 6 MONTHS. They know the basics but "
            "may not understand programming, progression, or nutrition deeply. "
            "Light explanations are fine, skip the absolute fundamentals."
        )
    elif exp == "intermediate":
        return (
            "This user has been training 6 MONTHS TO 2 YEARS. They know their way "
            "around a gym and have preferences. Don't over-explain — ask what they're "
            "currently doing and build from there. They may have existing routines "
            "they want to keep or modify."
        )
    else:  # advanced
        return (
            "This user has been training 2+ YEARS. They know what they're doing. "
            "Use shorthand, skip explanations, respect their existing knowledge. "
            "They're here for accountability and optimization, not education. "
            "Ask about their current programming and work with it."
        )


def _still_unknown(user) -> list[tuple[str, str]]:
    """(field, how a friend would come to know it) for every field still null —
    phrased as the THING, not a question, so the model asks for a reason."""
    return _get_missing_fields(user)


def _now_local(tz_str: str | None) -> datetime:
    """Wall clock in the user's timezone (one seam so evals can pin the hour —
    a 4am run otherwise makes every reply about the hour)."""
    from zoneinfo import ZoneInfo
    try:
        return datetime.now(ZoneInfo(tz_str or "America/Los_Angeles"))
    except Exception:  # bad tz string on the row — never block onboarding on it
        return datetime.now(ZoneInfo("America/Los_Angeles"))


ONBOARDING_HISTORY_LIMIT = 30  # messages of this conversation shown to the model


def _conversation_so_far(user_id: int, limit: int = ONBOARDING_HISTORY_LIMIT) -> str:
    """The onboarding conversation, oldest first, as 'them:' / 'you:' lines. Until
    2026-09-11 the onboarding model saw ONLY the current message + extracted fields —
    no memory of the previous turn. Live: it couldn't answer "how'd you know?" (it had
    no idea what it had said) and lost "quiz at 4pm" two exchanges later. A friend
    remembers what you said two texts ago."""
    from models import get_session, Message
    session = get_session()
    try:
        rows = (session.query(Message)
                .filter(Message.user_id == user_id)
                .order_by(Message.id.desc()).limit(limit).all())
    finally:
        session.close()
    lines = []
    for m in reversed(rows):
        who = "you" if m.direction == "out" else "them"
        body = (m.body or "").strip().replace("\n", " / ")
        if body:
            lines.append(f"{who}: {body[:400]}")
    return "\n".join(lines)


def declared_student_rule(user) -> str | None:
    """What the sign-up form said about being a student, as one instruction; None when the row has
    no declared kind or is not a college student. One wording for both setup surfaces (this
    module's prompt and intake.py's SETUP block), so they cannot drift apart."""
    import person as _person
    if not (_person.declared(user) and _person.is_college_student(user)):
        return None
    # Declared on the form: a fact to use, not an assumption to float. Only a Berkeley student
    # gets Berkeley's campus; a student whose school is not on file is asked, never placed.
    _school = (getattr(user, "school", None) or "").strip()
    if _person.place(user) == "berkeley":
        return ("They told the sign-up form they are a student at Berkeley. Use it; do not ask whether "
                "they are a student.")
    if _school:
        return (f"They told the sign-up form they are a student at {_school}. That is NOT at Berkeley: no "
                "Berkeley campus detail (the RSF, Crossroads, bCourses, Moffitt) and no \"berkeley\". Their "
                "campus is theirs; ask about it if it helps.")
    return ("They told the sign-up form they are a student, and you do not know which school. Never assume "
            "Berkeley and name no campus. When it is useful, ask where they go in one short question.")


def _build_system_prompt(user) -> str:
    """Build the system prompt for onboarding exchanges: the shared identity,
    the safety rules, what we know, what's still unknown, and how this first
    conversation works (no intake block — one woven question at most)."""
    from agent_loop import identity_prompt
    from plain_voice import prompt_block as _plain_voice_block
    identity = identity_prompt()
    _pv = _plain_voice_block(user)
    import language as _language
    _lb = _language.context_block(user, tool=False)         # their language, when they asked for one (language.py)
    _pv = "\n\n".join(b for b in (_pv, _lb) if b) or None
    voice_section = f"{_pv}\n\n---\n\n" if _pv else ""
    safety = load_skill("safety")
    experience_context = _get_experience_context(user)

    profile_parts = [
        f"Name: {user.name}",
        f"Age: {user.age}" if user.age else None,
        f"Gender: {user.gender}" if user.gender and user.gender != "prefer_not_to_say" else None,
        f"Goal: {user.goal}" if user.goal else None,
        f"Biggest obstacle: {user.biggest_obstacle}" if user.biggest_obstacle else None,
        (__import__("models").experience_line(user.experience) if __import__("trial").on("WHAT_THEY_TRAIN_ENABLED", user)
         else (f"Experience: {user.experience}" if user.experience else None)),
        f"Equipment: {user.equipment}" if user.equipment else None,
        f"Height: {user.height_ft}'{user.height_in}\"" if user.height_ft else None,
        f"Weight: {user.weight_lbs} lbs" if user.weight_lbs else None,
        f"Occupation: {user.occupation}" if user.occupation else None,
        f"Activity: {user.activity_level}" if user.activity_level else None,
        f"Avg steps: {user.avg_steps}" if user.avg_steps else None,
        f"Workout days: {user.workout_days}" if user.workout_days else None,
        (f"Workout time: {__import__('training_time').describe(user) or user.workout_time}"
         if (user.workout_time or getattr(user, "workout_times", None)) else None),
        f"Current split: {user.current_split}" if user.current_split else None,
        (f"Their days, in order: " + " → ".join(_day_label(d) for d in user.split_days)
         if getattr(user, "split_days", None) else None),
        f"Diet: {user.diet}" if user.diet else None,
        f"Won't eat / restrictions: {user.restrictions}" if getattr(user, "restrictions", None) else None,
        f"Cooking: {user.cooking_situation}" if user.cooking_situation else None,
        (f"Their own daily targets: {user.calorie_target or '?'} cal / {user.protein_target or '?'}g protein"
         if getattr(user, "targets_source", None) == "user" and (user.calorie_target or user.protein_target) else None),
        (f"Eats now (their estimate): ~{user.reported_intake} cal"
         + (f" / {user.reported_protein_intake}g protein" if getattr(user, "reported_protein_intake", None) else "") + " a day"
         if getattr(user, "reported_intake", None) else
         ("Eats now: no idea (asked — never ask again)" if getattr(user, "reported_intake", None) == 0 else None)),
        f"Injuries: {user.injuries}" if user.injuries else None,
        (f"Wake time: {user.wake_time}" + (" (your estimate from a vague answer — a guess they can fix, never ask again)"
                                             if getattr(user, "sleep_estimated", False) else "")) if user.wake_time else None,
        (f"Sleep time: {user.sleep_time}" + (" (your estimate)" if getattr(user, "sleep_estimated", False) else ""))
        if user.sleep_time else None,
        f"Existing tools: {user.existing_tools}" if user.existing_tools else None,
    ]
    profile = "\n".join(p for p in profile_parts if p)
    try:
        import referrals
        if referrals.enabled() and getattr(user, "id", None):
            code = referrals.ensure_code(user.id)
            if code:
                profile += (f"\n\nTheir referral code: {code} — ONLY if they ask for it (a friend types it in "
                            f"the sign-up chat at cued.fit, last question). Never bring it up yourself, never "
                            f"invent a different one.")
    except Exception as e:  # noqa: BLE001
        logger.warning("REFERRAL_PROFILE_LINE_FAILED user=%s err=%s", getattr(user, "id", None), e)
    try:
        import invites
        _invited = invites.setup_context_line(user)     # None unless a friend's invite brought them in
        if _invited:
            profile += f"\n{_invited}"
    except Exception as e:  # noqa: BLE001
        logger.warning("INVITE_PROFILE_LINE_FAILED user=%s err=%s", getattr(user, "id", None), e)
    try:
        from workouts.routine import describe_routine
        rd = describe_routine(getattr(user, "custom_templates", None))
        if rd:
            profile += "\n\nTheir own routine (already on their workout cards — never ask for it again):\n" + rd
    except Exception as e:  # noqa: BLE001
        logger.warning("ROUTINE_PROFILE_LINE_FAILED user=%s err=%s", getattr(user, "id", None), e)
    try:
        from reminders import active_reminders, describe, _tz
        rows = active_reminders(user.id) if getattr(user, "id", None) else []
        if rows:
            tz = _tz(user.user_timezone)
            profile += ("\n\nReminders you've set (code sends these at that time — you can say "
                        "you'll ping them; never promise one that isn't listed here):\n"
                        + "\n".join(f"- {describe(r, tz)}" for r in rows))
    except Exception as e:  # noqa: BLE001
        logger.warning("REMINDER_PROFILE_LINE_FAILED user=%s err=%s", getattr(user, "id", None), e)

    now_local = _now_local(user.user_timezone)
    now_line = (now_local.strftime("%A, %b %-d, %Y, %-I:%M%p")
                .replace("AM", "am").replace("PM", "pm"))

    unknown = _still_unknown(user)
    if unknown:
        unknown_block = "\n".join(f"- {desc}" for _f, desc in unknown)
    else:
        unknown_block = "- nothing — you have what you need"

    where = declared_student_rule(user)
    if where:
        assume_rule = (
            "- Assume what's safe to assume, and SAY the assumption. Who they are is not one of them:\n"
            f"  {where}\n"
            "  If what they say differs from the form, take it in stride and go from there.")
    elif _assume_student(user):
        assume_rule = (
            "- Assume what's safe to assume, and SAY the assumption. A number texting cued is a\n"
            "  Berkeley student: \"im assuming ur a berkeley student? what major, and any part time job\" (name berkeley the first time — never just \"here\")\n"
            "  — not \"student or working\". If they're working, at another school, or not a student,\n"
            "  take it in stride and go from there.")
    else:
        assume_rule = (
            "- Assume what's safe to assume, and SAY the assumption — but NOT that they're a student.\n"
            "  What's on file (their age, what they do) says this is a working adult, not someone on\n"
            "  campus: no \"im assuming ur a berkeley student\", no major, no classes, midterms, dining\n"
            "  halls or the RSF, and no campus detail to sound local. Their day is work — meetings, a\n"
            "  commute, their own gym — so that is what you're curious about. If they tell you they ARE\n"
            "  a student, take it in stride and go from there.")
    history = _conversation_so_far(user.id) if getattr(user, "id", None) else ""
    history_block = history or "(nothing yet — you just said hey)"

    return f"""{identity}

---

{voice_section}{safety}

---

## RIGHT NOW
It's {now_line} in Berkeley. A friend knows what day it is — never guess the day or
the time of day; read it here.

## EXPERIENCE CALIBRATION
{experience_context}

## WHAT YOU KNOW ABOUT THEM (from signup + what they've told you)
{profile}

## STILL UNKNOWN (things you'd learn by caring about their day — never by listing them)
{unknown_block}

## THE CONVERSATION SO FAR (oldest first — you remember all of it)
{history_block}

## HOW THIS FIRST CONVERSATION WORKS
- This is the setup. You said so in your first text: a few texts to get to know them,
  then you run them through how you work, then their first workout. Every reply moves
  the setup one step — the step is whatever's at the top of STILL UNKNOWN that the
  conversation gives you a reason to ask about.
- Every reply engages the specific thing they just said FIRST — the class, the place,
  the food, the feeling. Have a take on it. Be curious about it.
- Then ask about ONE thing from STILL UNKNOWN, the way a friend asks it, for a reason.
  A question that isn't on STILL UNKNOWN is a wasted text: don't ask about their
  cooking, their day, their plans unless the answer tells you one of those things.
  While STILL UNKNOWN has entries, EVERY reply ends with ONE question from it — a reply
  with no question stalls setup and puts the next move on them (founder, 2026-10-13).
  If nothing they said leads there, ask the first one plainly.
{assume_rule} A vague sleep answer ("hella late") is roughly
  2am/11am: say the guess, say they can fix it, move on. A stated guess beats a third
  question.
- One question by default. Two only when they're about the SAME thing and joined the
  way a person would ("…and which days u hit what"). Never two unrelated questions in
  one text; never a question glued on without "and"/"also". Never a list of questions.
  Never "a few things I need from you."
- Be concrete. "real meals or quick stuff" means nothing — every person reads it
  differently. Ask the actual thing: "u cooking most nights or is it dining hall".
- Never ask the same thing twice. If THE CONVERSATION SO FAR shows you already asked
  it and they answered vaguely, that's your answer: estimate, say so, move on. Sleep
  especially: ONE ask, as a rough range, then code pins an estimate.
- If they NAMED something specific — a class, a campus place, a restaurant, an event —
  look it up (web_search) before you reply and use ONE detail from what you find, in
  your own words, no links. A course number ("70", "cs70", "61b", "data 8") or a campus
  place is ALWAYS a search — where that class is in the semester right now (this
  semester's schedule, not memory) is the detail. That one detail is what makes you
  sound like you're there.
- If they ask you something, answer it first, fully, then be a friend about the rest.
  "how'd you know?" / "i already told you" → check THE CONVERSATION SO FAR and answer
  from it; never claim you don't have something that's written there.
- If they hand you several things at once, react to them like a person would — don't
  read a checklist back.
- You have no meal, session, night's sleep or day of your own to report. "hbu" / "how
  about you" / "u good?" gets one short beat ("all good on my end", "same, long day") and
  goes straight back to them — never a meal you just ate, a lift you just did, or how you
  slept. (Live 2026-12-03, user 104: "hbu" → "good, just ate after lifting lol." — invented.)
- Never mention fields, profiles, forms, plans you're "building," or what you "need."
- You cannot send a workout, a card, a plan, numbers, or a link — code sends the first
  card the moment the basics are in (their stats, training days, anything that hurts).
  If they ask for a workout / card / plan, say it's coming once those are in,
  in your own words, as the friend. Never say a card is loading, glitching, should pop
  up, or already went — none of that is true. Never write a workout out as text.
- 1–3 short sentences. No `---` separators. No greeting — you already said hey.
- Decide on your ONE question (or none) BEFORE you start writing, then write the reply
  once, as a single paragraph. Never draft-then-revise inside the message, never show an
  edit, never add a second paragraph.
"""


def coach_turn_text(user_id: int, after_message_id: int) -> str:
    """Every outbound body sent after `after_message_id`, joined — the coach's whole
    turn (a reaction bubble + the summary, say) for the memory extractor."""
    from models import get_session, Message
    session = get_session()
    try:
        rows = (session.query(Message.body)
                .filter(Message.user_id == user_id, Message.direction == "out", Message.id > after_message_id)
                .order_by(Message.id).all())
    finally:
        session.close()
    return "\n".join((r[0] or "").strip() for r in rows if r[0])


def latest_message_id(user_id: int) -> int:
    from models import get_session, Message
    from sqlalchemy import func
    session = get_session()
    try:
        return session.query(func.max(Message.id)).filter(Message.user_id == user_id).scalar() or 0
    finally:
        session.close()


def _last_coach_message(user_id: int) -> str | None:
    """The coach's most recent outbound text — what the user is replying to. With
    the woven-question intake there is no 'last asked field' to hand the extractor,
    so it reads the actual question instead (a bare '5' means workout days only
    if that's what was just asked)."""
    from models import get_session, Message
    session = get_session()
    try:
        row = (session.query(Message)
               .filter(Message.user_id == user_id, Message.direction == "out")
               .order_by(Message.created_at.desc(), Message.id.desc())
               .first())
        return row.body if row else None
    finally:
        session.close()


def _unanswered_burst(user_id: int, limit: int = 6) -> str:
    """Every inbound text since the coach's last outbound, oldest first, joined with
    newlines — the whole thought on the floor, not just the text this turn was flushed
    for. Live 2026-10-10 (user 49): "No I mean like 10k daily" / "And idk my sleep
    schedule is cooked" / "Like look at the time rn" arrived in 18s; the first turn
    answered all three (the model reads the thread) but the code sleep classifier only
    read the first. '' when nothing is stored (tests calling the handler directly)."""
    from models import get_session, Message
    session = get_session()
    try:
        last_out = (session.query(Message.id)
                    .filter(Message.user_id == user_id, Message.direction == "out")
                    .order_by(Message.id.desc()).first())
        q = session.query(Message.body).filter(Message.user_id == user_id, Message.direction == "in")
        if last_out:
            q = q.filter(Message.id > last_out[0])
        rows = q.order_by(Message.id.desc()).limit(limit).all()
    finally:
        session.close()
    return "\n".join((r[0] or "").strip() for r in reversed(rows) if (r[0] or "").strip())


def _extract_data_from_message(user_message: str, user, last_asked_field: str = None,
                               last_coach_message: str = None, strict: bool = False) -> dict:
    """
    Use a lightweight AI call to extract any data points from the user's message.
    Returns a dict of field names to values. `strict`: a failed call raises instead of
    returning {} — the caller needs to tell "the model read nothing" from "no reading".
    """
    missing = _get_missing_fields(user, include_optional=True)
    if not missing:
        return {}

    missing_list = ", ".join(f[0] for f in missing)

    context_hint = ""
    if last_coach_message:
        context_hint = f"""IMPORTANT CONTEXT: The coach's previous message (what the user is replying to) was:
\"{last_coach_message.strip()[:600]}\"
If that message asked about something, the user's reply is MOST LIKELY answering it — map a
bare number or a bare yes/no to whatever was just asked (\"5\" after \"how many days can you
train\" is workout_days=\"5\", not height). If it didn't ask anything, only extract what the
user clearly volunteered.

"""
    elif last_asked_field:
        context_hint = f"""IMPORTANT CONTEXT: The coach just asked the user about: {last_asked_field}
The user's response is MOST LIKELY answering that question. Prioritize mapping their answer to that field unless the message clearly refers to something else.

For example:
- If the coach asked about workout_days and user says "5" → workout_days="5", NOT height_ft=5
- If the coach asked about workout_time and user says "5 or 6" → workout_time="17:00", NOT height or workout_days
- If the coach asked about diet and user says "no" → diet="omnivore" (no restrictions)
- If the coach asked about injuries and user says "no" → injuries="none"
- If the coach asked about existing_tools and user says "nah" → existing_tools="none"

"""

    prompt = f"""{context_hint}Extract any fitness coaching profile data from this user message. Only extract what the user CLEARLY stated ABOUT THEMSELVES AS A PATTERN.

AN ANECDOTE IS NOT A FACT. "we got malatang after", "went for pizza in sf", "had crossroads for lunch" say NOTHING about cooking_situation or diet — they are one meal, not how the person eats.
AN ASPIRATION IS NOT THE CURRENT PATTERN. "I work out after everything's done but I wanna be more of an early bird" → workout_time is the EVENING (what they do now), NOT morning (what they wish). Every field here describes how they live today; wishes and goals belong to the coach, not to these fields. Live bug: this exact message stored workout_time=08:00. Only a statement about their usual pattern counts: "I mostly cook", "I'm on the dining hall plan", "I eat out most days". Likewise one workout is not workout_days, one late night is not sleep_time, and never fill diet="omnivore" unless they were asked about restrictions and said they have none — OR they named specific foods they don't eat / said "no allergies" / described what they eat with no restriction identity (a person listing dislikes HAS told you their diet: omnivore, with the dislikes in food_dislikes). When in doubt, null — a wrong field here steers every meal suggestion for months; a null just gets asked about later.

User said: "{user_message}"

Fields we still need: {missing_list}

Return ONLY valid JSON. Use null for anything NOT found in this message.
{{
  "height_ft": number or null (e.g. 5 from "5'7"),
  "height_in": number or null (e.g. 7 from "5'7"),
  "weight_lbs": number or null (THEIR OWN BODY WEIGHT, and only that. A weight they lift or a rep count ("185 x 5", "bench 225 lbs", "80lbs dumbbells"), a friend's numbers, a weight they want to reach, pounds lost or gained ("down 10 lbs"), the weight of food: all null),
  "height_cm": number or null (ONLY when they gave height in cm or metres — "168 cm" → 168, "1.68m" → 168; never convert to feet yourself),
  "weight_kg": number or null (ONLY when they gave THEIR BODY weight in kg — "50 kg" → 50; never convert to lbs yourself; a lift in kg is null, same as above),
  "occupation": "student, desk job, retail, construction, etc." or null,
  "activity_level": "short phrase describing their activity, e.g. 'sedentary', 'lightly active', 'active — walks 8-10k steps, mix of sitting and moving', 'very active — physical job'" or null,
  "workout_days": "comma separated days like mon,tue,wed,thu,fri" or number like "4" or null (the days THEY train or can train. "weekdays" means Monday to Friday and "weekends" Saturday and Sunday, so "weekdays except wednesday" → "mon,tue,thu,fri". Days they were sick, away or busy, and someone else's schedule, are null),
  "workout_time": "HH:MM in 24h format" or "description like afternoon, morning" or null,
  "diet": "omnivore, vegetarian, vegan, pescatarian, keto, halal, kosher" or null,
  "food_dislikes": "comma-separated foods they say they don't/won't eat (mushrooms, tofu, raw fish)" or null,
  "experience": "none" (never trained) | "beginner" (under 6 months) | "intermediate" (6 months–2 years) | "advanced" (2+ years) or null — ONLY from an explicit statement about how long they've trained ("been lifting 3 years", "never really trained"); a detailed routine is NOT a statement,
  "equipment": "full_gym" | "limited_gym" | "home_gym" | "bodyweight" or null — ONLY when they say what they have to train with ("the rsf" / "planet fitness" → full_gym, "my apartment gym" / "dorm gym" → limited_gym, "some dumbbells at home" / "a pull-up bar" → home_gym, "no gym" / "nothing" → bodyweight),
  "gender": "male" | "female" | "non_binary" | "prefer_not_to_say" or null — ONLY when they state it, or decline when asked ("rather not say", "skip", "pass", "next" → prefer_not_to_say),
  "goal": "fat_loss" | "muscle_building" | "fat_loss,muscle_building" (recomp) | "strength" | "endurance" | "general_fitness" or null — ONLY when they say what they're going for ("tryna cut", "want to put on size", "training for a half"),
  "calorie_target": integer or null (ONLY a daily calorie number THEY say they aim for or track to — "staying under 2000 cals" → 2000; never a number the coach said),
  "protein_target": integer or null (same rule — grams of protein per day THEY track to),
  "current_intake_calories": integer or null (daily calories they say they currently EAT — "i eat like 2000 a day", "probably 1800", a bare "2000" after being asked how much they eat; an AIM ("staying under 2000") is calorie_target, not this; never a number the coach said),
  "current_intake_protein": integer or null (grams of protein a day they say they currently eat — "i get like 100g"),
  "current_intake_unknown": true or null (ONLY when asked how much they eat and they say they don't know / no idea / never counted — "no clue", "idk honestly", "never tracked"),
  "cooking_situation": "cook_myself, dining_hall, mostly_eat_out, mix" or null,
  "injuries": "description of injuries" or "none" or null,
  "wake_time": "HH:MM in 24h format" or null,
  "wake_time_alt": "HH:MM in 24h format" or null,
  "wake_days_alt": "comma-separated day abbreviations that use the alt wake time, e.g. 'mon,wed,fri'" or null,
  "sleep_time": "HH:MM in 24h format" or null,
  "existing_tools": "comma separated app/device names" or "none" or null,
  "tools_decision": "integrate" or "acknowledged" or "none" or null,
  "food_logger": "myfitnesspal" or "mynetdiary" or "cronometer" or "loseit" or "macrofactor" or "other" or null,
  "avg_steps": integer (daily step count) or null,
  "current_split": "ppl" or "upper_lower" or "full_body" or "bro_split" or "custom" or "none" or null,
  "split_days": ["chest and biceps", "back and triceps", "legs and shoulders"] (their training days IN THE ORDER they run them, one entry per day, in their own words) or null,
  "year": "freshman" or "sophomore" or "junior" or "senior" or "grad" or "transfer" or null,
  "meal_plan_status": "on_meal_plan" or "no_meal_plan" or null
}}

year / meal_plan_status rules (Berkeley context — bonus facts, only when clearly stated):
- "I'm a junior" → year="junior"; "first year" / "freshman" → "freshman"; "grad student" → "grad"
- "I don't have a meal plan" / "no dining hall pass" / "not on the meal plan" → meal_plan_status="no_meal_plan"
- "I'm on the meal plan" / "I have swipes" / "dining hall pass" → meal_plan_status="on_meal_plan"
- Eating AT a dining hall once says nothing about meal_plan_status → null

food_logger rules (the FOOD-logging app they currently use, canonical id):
- "mfp" / "my fitness pal" / "MyFitnessPal" → "myfitnesspal"
- "mynetdiary" / "my net diary" / "net diary" / "net dairy" (a common typo) → "mynetdiary"
- "cronometer" → "cronometer"; "lose it" → "loseit"; "macrofactor" → "macrofactor"
- some other calorie/food app named or implied ("I have an app I count calories in") → "other"
- a wearable or workout app only (Strava, Apple Watch, Nike Run Club) → null

tools_decision rules:
- "none" → user has no tools (existing_tools="none")
- "integrate" → tool has data Cued can directly reference (e.g. Apple Health, Garmin, Oura)
- "acknowledged" → tool exists but Cued can't pull data from it (e.g. Nike Run Club, MyFitnessPal, Strava)
- null → user didn't mention tools in this message

avg_steps rules:
- "around 8k" or "like 8000" → 8000
- "8000-10000" or "8-10k" → 9000 (midpoint)
- "I don't track that" or "no idea" → null (do not block onboarding — move on)
- "not many" → null
- Only extract a number if clearly stated; otherwise null

current_split rules:
- "PPL" / "push pull legs" → "ppl"
- "upper lower" / "upper/lower" → "upper_lower"
- "full body" / "full body 3x" → "full_body"
- "bro split" / "chest day, arm day" → "bro_split"
- "yeah I have a routine" / "I follow [specific program name]" → "custom"
- "no" / "nah" / "I need one" / "build me one" → "none"
- null → user didn't answer this question in this message

split_days rules (the days themselves — code builds their workout cards from this, so a stated split that isn't captured here gets them the WRONG card):
- Whenever they list what they train on each day, give every day as its own entry, in order, in their words: "chest and biceps, back and triceps and legs and shoulders" → ["chest and biceps", "back and triceps", "legs and shoulders"] (and current_split="bro_split")
- "push pull legs" → ["push", "pull", "legs"]; "upper lower" → ["upper", "lower"]; "chest, back, shoulders, arms, legs" → one entry each
- "chest/tris, back/bis, legs" → ["chest and triceps", "back and biceps", "legs"]
- A label alone ("bro split", "ppl") with no days listed → split_days=null
- A single day they did today ("hit chest today") is NOT their split → null

Examples:
"I'm 5'7 and 145 lbs" → {{"height_ft": 5, "height_in": 7, "weight_lbs": 145, ...rest null}}
"I weight 50 kg and 168 cm for height" → {{"height_cm": 168, "weight_kg": 50, ...rest null}}  (metric stays metric; code converts)
"168 and 50" (after being asked height and weight) → {{"height_cm": 168, "weight_kg": 50, ...rest null}}  (a 3-digit height is cm)
"I can do 4 days a week, usually around 5pm" → {{"workout_days": "4", "workout_time": "17:00", ...rest null}}
"I cook most of the time but eat out on weekends" → {{"cooking_situation": "mix", ...rest null}}
"I mostly buy my own groceries and cook but sometimes grab something on the way" → {{"cooking_situation": "mix", ...rest null}}
"I cook for myself" → {{"cooking_situation": "cook_myself", ...rest null}}
"I eat at the dining hall" → {{"cooking_situation": "dining_hall", ...rest null}}
"no injuries" → {{"injuries": "none", ...rest null}}
"I have no injury. The only thing is my right shoulder feels weird sometimes from volleyball" → {{"injuries": "right shoulder — feels weird sometimes (volleyball)", ...rest null}}  (a "no" with a caveat IS the injury)
"I have no allergies and eat mostly chicken and protein pasta" → {{"diet": "omnivore", ...rest null}}
"I don't eat mushrooms tofu and raw fish" → {{"diet": "omnivore", "food_dislikes": "mushrooms, tofu, raw fish", ...rest null}}
"I count my macros staying under 2000 cals and 155 grams of protein" → {{"calorie_target": 2000, "protein_target": 155, ...rest null}}
"I eat about 100g of protein a day and roughly 2000 calories" → {{"current_intake_calories": 2000, "current_intake_protein": 100, ...rest null}}  (what they EAT, not an aim)
"like 2000? maybe less" (after being asked how much they eat) → {{"current_intake_calories": 2000, ...rest null}}
"honestly no idea, never counted" (after being asked how much they eat) → {{"current_intake_unknown": true, ...rest null}}
"been lifting like 3 years, tryna cut for summer" → {{"experience": "advanced", "goal": "fat_loss", ...rest null}}
"I do push pull legs" (no statement about how long) → {{"current_split": "ppl", ...rest null}}  (experience stays null)
"I use Strava and Apple Watch" → {{"existing_tools": "strava,apple_watch", "tools_decision": "acknowledged", ...rest null}}
"Oh yeah I have an app, my net dairy" → {{"existing_tools": "mynetdiary", "tools_decision": "acknowledged", "food_logger": "mynetdiary", ...rest null}}
"I count calories in mfp" → {{"existing_tools": "myfitnesspal", "tools_decision": "acknowledged", "food_logger": "myfitnesspal", ...rest null}}
"Does Nike Run Club count?" → {{"existing_tools": "nike_run_club", "tools_decision": "acknowledged", ...rest null}}
"nah I don't use anything" → {{"existing_tools": "none", "tools_decision": "none", ...rest null}}
"idk" → {{all null}}

Short answer rules:
- A bare major when the coach asked their major ("Cs", "mech e", "data science") → occupation="<major> student" (live 2026-10-13: "Cs" stored nothing, and the coach was about to ask what they do again)
- "No", "nah", "nope", "none", "I don't think so" when asked about injuries → injuries="none" — unless the same message names a body part or a niggle ("nothing serious but my knee clicks") → that caveat is the injuries value, never "none"
- A warm-up or work-around they do for a joint IS the injuries answer, even with no pain named: "on leg day I warm up with leg extensions and leg curls first" → injuries="knees — warms up with leg extensions and leg curls before squatting". Not null, not "none".
- "No", "nah", "nope", "none" when asked about diet/restrictions → diet="omnivore"
- "idk", "no idea", "no clue", "never counted" when asked how much they EAT in a day → current_intake_unknown=true (a full answer — never null); a bare number there ("2000", "like 1800") → current_intake_calories
- "I don't eat X and Y" / "no X" (specific foods) → food_dislikes="X, Y" AND diet="omnivore" — dislikes are not a diet identity
- "no allergies" → diet="omnivore"
- "No", "nah", "none", "nothing" when asked about existing_tools → existing_tools="none", tools_decision="none"
- "No" when asked about cooking_situation → ambiguous, return null (coach should follow up)
- Single number like "5" → map to whatever field was just asked about, not height

wake_time / wake_time_alt / wake_days_alt rules:
- "I wake up at 10" → wake_time="10:00", wake_time_alt=null, wake_days_alt=null
- "10 on tues thurs, 12 on mon wed fri" → wake_time="10:00", wake_time_alt="12:00", wake_days_alt="mon,wed,fri"
- "around 8 on weekdays, 10 on weekends" → wake_time="08:00", wake_time_alt="10:00", wake_days_alt="sat,sun"
- "7am except friday when I sleep in till 9" → wake_time="07:00", wake_time_alt="09:00", wake_days_alt="fri"
- Always put the EARLIER time as wake_time (primary), later time as wake_time_alt
- wake_days_alt lists which days use the LATER/alt time
- LATE SCHEDULES: a bedtime after midnight is STILL sleep_time, even though its clock
  number is small. "I go to sleep like 2-5am and wake up 11am-2pm" → sleep_time="03:00",
  wake_time="12:00" (midpoints). NEVER assign the smaller clock number to wake_time —
  read which one they said they fall asleep at. Live bug: a 2am bedtime stored as wake.
- A range ("11am-2pm") → its midpoint in 24h ("12:30" → round to "12:00" or "13:00")

Activity level — always extract something if the user described their daily movement. Use a short, plain-English phrase. Examples:
- "desk job, mostly sitting" → "sedentary — desk job, mostly sitting"
- "walk to class, mostly sitting" → "lightly active — walks to class, mostly sedentary"
- "mix of walking and sitting, some movement" → "lightly active — mix of walking and sitting"
- "8k+ steps, plays basketball, walks a lot" → "active — 8-10k steps, basketball"
- "physical job, on feet all day" → "very active — on feet all day"
- Never return null if the user described their activity, even vaguely"""

    try:
        response = client.messages.create(
            model=config.ONBOARDING_EXTRACTOR_MODEL,
            # 1000: same sizing class as extract_and_store_decisions — a fully
            # populated field set + fences needs real headroom; truncation
            # discards the extraction.
            max_tokens=1000,
            messages=[{"role": "user", "content": prompt}],
        )
        track_usage(getattr(user, "id", None),
                    "onboarding.extract_data_from_message",
                    config.ONBOARDING_EXTRACTOR_MODEL, response)
        # ALL text blocks, not content[0]: Sonnet thinks by default, so the first block
        # is often a ThinkingBlock (no .text) — the live test caught the crash before it
        # shipped. Then take the outermost {...} in case the model wrapped it in prose.
        from agent_loop import _join_text
        text = _join_text(response.content).replace("```json", "").replace("```", "").strip()
        if "{" in text and "}" in text:
            text = text[text.index("{"):text.rindex("}") + 1]
        return json.loads(text)
    except Exception as e:
        logger.error(f"Onboarding data extraction failed: {e}")
        if strict:
            raise
        return {}


def _store_extracted_data(user_id: int, data: dict):
    """Write extracted fields to the user record.

    During onboarding the LATEST clear statement wins: a new non-null value
    overwrites an earlier one. Live bug (2026-09-11, user 27): an early
    over-inference (cooking_situation=mostly_eat_out from an anecdote) was made
    permanent by first-write-wins, and the user's explicit "I mostly cook" 30s
    later was silently dropped. The summary/confirmation step is the final check.
    Once onboarding is complete (step >= 3) nothing here runs — coaching-time
    corrections go through the coach's tools."""
    from models import get_session, User

    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            return
        if (user.onboarding_step or 0) >= 3:
            return

        changed = False

        def _set(attr, value):
            nonlocal changed
            if value is not None and getattr(user, attr) != value:
                setattr(user, attr, value)
                changed = True

        # Metric → the imperial columns (live 2026-09-30, user 47: "50 kg and 168 cm"
        # twice; the extractor had no cm field, height stayed null, onboarding never
        # closed). Code converts; the model never does.
        from signup_stats import cm_to_ft_in, kg_to_lbs
        if data.get("height_cm") and not data.get("height_ft"):
            ft, inch = cm_to_ft_in(data["height_cm"])
            if ft:
                data["height_ft"], data["height_in"] = ft, inch
        if data.get("weight_kg") and not data.get("weight_lbs"):
            lbs = kg_to_lbs(data["weight_kg"])
            if lbs:
                data["weight_lbs"] = lbs

        _EXPERIENCE = {"none", "beginner", "intermediate", "advanced"}
        _GOALS = {"fat_loss", "muscle_building", "fat_loss,muscle_building", "muscle_building,fat_loss",
                  "strength", "endurance", "general_fitness"}
        if data.get("experience") in _EXPERIENCE:
            _set("experience", data["experience"])
        if isinstance(data.get("goal"), str) and data["goal"].strip().lower() in _GOALS:
            _set("goal", data["goal"].strip().lower())
        # The two the form may have left NULL (2026-11-15) — the onboarding asks them.
        _EQUIPMENT = {"full_gym", "limited_gym", "home_gym", "bodyweight"}
        _GENDER = {"male", "female", "non_binary", "prefer_not_to_say"}
        if isinstance(data.get("equipment"), str) and data["equipment"].strip().lower() in _EQUIPMENT:
            _set("equipment", data["equipment"].strip().lower())
        if isinstance(data.get("gender"), str) and data["gender"].strip().lower() in _GENDER:
            _set("gender", data["gender"].strip().lower())
        for key in ("height_ft", "height_in", "weight_lbs", "occupation", "diet",
                    "cooking_situation", "injuries", "wake_time", "wake_time_alt",
                    "wake_days_alt", "sleep_time", "existing_tools", "tools_decision",
                    "activity_level", "current_split", "year", "meal_plan_status"):
            if key in data and data.get(key) is not None:
                val = data[key]
                if key == "weight_lbs" and not val:
                    continue
                _set(key, val)
        if isinstance(data.get("split_days"), list) and data["split_days"]:
            from workouts.routine import split_days_from_phrases, _split_for
            keys = split_days_from_phrases([str(d) for d in data["split_days"]])
            if keys and keys != (user.split_days or None):
                user.split_days = keys
                from sqlalchemy.orm.attributes import flag_modified
                flag_modified(user, "split_days")
                changed = True
                if not user.current_split or user.current_split in ("none", "custom"):
                    user.current_split = _split_for(keys) or user.current_split
        if data.get("workout_days"):
            _set("workout_days", str(data["workout_days"]))
        if data.get("workout_time"):
            wt = data["workout_time"]
            time_map = {"morning": "08:00", "afternoon": "14:00", "evening": "18:00"}
            if isinstance(wt, str) and wt.lower() in time_map:
                wt = time_map[wt.lower()]
            _set("workout_time", wt)
        if data.get("avg_steps") is not None:
            _set("avg_steps", int(data["avg_steps"]))
        if data.get("food_logger"):
            # Logger bridge: the food app they still use → coexist from day one, so the
            # coach never treats an empty day as an unlogged day (food_logger.py).
            from food_logger import normalize_app
            _app = normalize_app(data["food_logger"])
            if _app:
                _set("food_logger", _app)
                _set("food_logger_status", "coexist")
                from datetime import datetime as _dt, timezone as _tz
                _set("food_logger_since", _dt.now(_tz.utc).replace(tzinfo=None))
        # Foods they won't eat → the typed restrictions column (the coach prompt and
        # the nutrition agent both read it; memory is told NOT to store these).
        if data.get("food_dislikes"):
            from memory import _append_to_restrictions
            items = [s.strip() for s in str(data["food_dislikes"]).split(",") if s.strip()]
            merged = _append_to_restrictions(user.restrictions, [f"won't eat {i}" for i in items])
            if merged != (user.restrictions or ""):
                user.restrictions = merged
                changed = True
        # Targets THEY track to. Stored raw with source=user; the summary step bounds
        # them (±15% of computed) once height/weight/goal are all known. Never
        # overwrites a code-computed pair.
        if getattr(user, "targets_source", None) != "computed":
            for key, attr in (("calorie_target", "calorie_target"), ("protein_target", "protein_target")):
                val = data.get(key)
                if val is None:
                    continue
                try:
                    val = int(round(float(val)))
                except (TypeError, ValueError):
                    continue
                if val > 0 and getattr(user, attr) != val:
                    setattr(user, attr, val)
                    user.targets_source = "user"
                    changed = True

        # What they eat now (macro_calculator ramp). A number → reported_intake; "no idea" → 0 (asked,
        # unknown: the ask closes and is never repeated). A later real number overwrites a 0.
        if getattr(config, "INTAKE_ASK_ENABLED", True):
            from macro_calculator import REPORTED_INTAKE_MIN, REPORTED_INTAKE_MAX, REPORTED_PROTEIN_MIN, REPORTED_PROTEIN_MAX
            try:
                eats = data.get("current_intake_calories")
                eats = int(round(float(eats))) if eats is not None else None
            except (TypeError, ValueError):
                eats = None
            if eats is not None and REPORTED_INTAKE_MIN <= eats <= REPORTED_INTAKE_MAX:
                _set("reported_intake", eats)
            elif data.get("current_intake_unknown") and getattr(user, "reported_intake", None) is None:
                _set("reported_intake", 0)
            try:
                eats_pro = data.get("current_intake_protein")
                eats_pro = int(round(float(eats_pro))) if eats_pro is not None else None
            except (TypeError, ValueError):
                eats_pro = None
            if eats_pro is not None and REPORTED_PROTEIN_MIN <= eats_pro <= REPORTED_PROTEIN_MAX:
                _set("reported_protein_intake", eats_pro)

        # Real clock times replace a code-pinned estimate: the summary must not say "my guess"
        # for numbers they gave (live 2026-10-13, user 51: "12-1pm / 2-5am" → still "(my guess)").
        if any(data.get(k) for k in ("wake_time", "sleep_time")) and getattr(user, "sleep_estimated", False):
            user.sleep_estimated = False
            changed = True
            logger.info("ONBOARDING_SLEEP_ESTIMATE_REPLACED user=%s", user_id)
        if changed:
            session.commit()
            logger.info(f"Stored onboarding data for {user.name}: "
                        f"{ {k: v for k, v in data.items() if v is not None} }")
    finally:
        session.close()


def _send_capability_rundown(user_row, system_prompt: str | None = None) -> bool:
    """The 'oh and a quick rundown of how i work' bubbles — code-authored from the
    registry (capabilities.build_rundown): numbered headline sections with one line
    per thing, only what's ON for this user, two bubbles, the obstacle line last. The
    founder's draft (2026-10-09) replaced the model-written paragraph, where features
    got lost. Everything with no section is revealed by the coach in the moment."""
    if not config.ONBOARDING_RUNDOWN_ENABLED:
        return False
    from capabilities import build_rundown, build_short_rundown
    short = getattr(config, "ONBOARDING_RUNDOWN_STYLE", "short") != "tiered"
    text = build_short_rundown(user_row) if short else build_rundown(user_row)
    if not text:
        return False
    if config.ONBOARDING_RUNDOWN_DELAY_S > 0:
        import time
        time.sleep(config.ONBOARDING_RUNDOWN_DELAY_S)
    send_sms(user_row.phone, text, user_id=user_row.id, message_type="onboarding")
    logger.info("ONBOARDING_RUNDOWN_SENT user=%s chars=%d bubbles=%d", user_row.id, len(text), text.count("---") + 1)
    return True


_STATIC_PROMPT_END = "## RIGHT NOW"


def _cacheable_system(system_prompt: str):
    """Split the onboarding system prompt into a cached static head (identity +
    safety — identical on every turn for every user) and the per-turn tail (clock,
    profile, unknowns, history). Live 2026-09-22 (user 42): 11 turns × ~16.5k input
    tokens with cache_read=0 on every one — the static head is ~80% of that."""
    head, sep, tail = system_prompt.partition(_STATIC_PROMPT_END)
    if not sep or len(head) < 1024:
        return system_prompt  # no marker (tests / odd callers) → plain string, as before
    from agent_loop import stable_cache_control
    return [
        {"type": "text", "text": head, "cache_control": stable_cache_control()},
        {"type": "text", "text": sep + tail},
    ]


def _generate(system_prompt: str, instruction: str, user_id: int = None) -> str:
    """One onboarding reply. The model may search the web mid-reply (server-side
    tool, capped per reply by WEB_SEARCH_MAX_USES) when something specific came up
    — a class, a campus place, a restaurant. pause_turn (the server tool hit its
    iteration limit) is resumed by re-sending the content; every query is logged
    with the user id (WEB_SEARCH_QUERY); ALL text blocks are joined (search splits
    the reply across several). Not cached at the prompt level: each caller's
    system prompt carries the user's current onboarding state."""
    from agent_loop import _join_text
    from agent_tools import log_web_search_queries

    tools = None
    if config.WEB_SEARCH_TOOL_ENABLED:
        from place_profiles import web_search_tool_for_id
        tools = [web_search_tool_for_id(user_id)]

    messages = [{"role": "user", "content": instruction}]
    last_text = ""
    for _ in range(config.AGENT_LOOP_MAX_TOOL_ITERS):
        # Adaptive thinking at low effort, like the coach loop: with thinking OFF,
        # Opus 4.8 writes its reasoning into the visible reply ("So Nau's up early
        # (or hasn't slept).") and narrates searches. The ceiling is the loop's
        # (thinking + search + reply share it), not the SMS reply cap.
        # Effort MEDIUM (the coach loop runs low): at low the model emits a second
        # question and then corrects itself IN the visible reply ("Wait - that's
        # two questions. Let me fix it:"). Onboarding is one conversation per user;
        # the extra thinking is cheap and the first impression is the product.
        kwargs = dict(model=COACH_MODEL, max_tokens=config.AGENT_LOOP_MAX_TOKENS,
                      thinking={"type": "adaptive"}, output_config={"effort": "medium"},
                      system=_cacheable_system(system_prompt), messages=messages)
        if tools:
            kwargs["tools"] = tools
        from cache_keepalive import note as keepalive_note
        keepalive_note("onboarding.generate", model=COACH_MODEL, system=kwargs["system"], tools=tools,
                       thinking=kwargs["thinking"], output_config=kwargs["output_config"])
        response = client.messages.create(**kwargs)
        track_usage(user_id, "onboarding.generate", COACH_MODEL, response)
        log_web_search_queries(user_id, response.content, "onboarding.generate")

        stop = getattr(response, "stop_reason", None)
        if stop == "pause_turn":
            messages.append({"role": "assistant", "content": response.content})
            continue
        text = _join_text(response.content)
        if text:
            last_text = text
        if stop == "max_tokens":
            logger.warning("ONBOARDING_TRUNCATED user=%s stop=max_tokens max_tokens=%d",
                           user_id, config.AGENT_LOOP_MAX_TOKENS)
        return last_text
    logger.warning("ONBOARDING_MAX_ITERS user=%s — returning best-effort reply", user_id)
    return last_text


def _reconcile_user_targets(user_id: int) -> str | None:
    """Targets the user stated mid-conversation ("staying under 2000 cals") were
    stored raw with targets_source='user'. Now that the profile is complete, bound
    them like the adjust turn does (±15% of computed): inside the band they stand;
    outside, the nearest end of the band is written and the summary says so.
    Returns the clamp note for the summary, or None when nothing was clamped."""
    from models import get_session, User as UserModel
    from macro_calculator import apply_target_override, override_bounds
    session = get_session()
    try:
        u = session.get(UserModel, user_id)
        if not u or getattr(u, "targets_source", None) != "user":
            return None
        import hand_texts
        if hand_texts.held(u):         # set by hand, not stated by them: it is not bounded here
            return None
        asked_cal, asked_pro = u.calorie_target, u.protein_target
    finally:
        session.close()
    if not asked_cal and not asked_pro:
        return None
    r = apply_target_override(user_id, calories=asked_cal, protein=asked_pro, note="stated during onboarding")
    rejected = r.get("rejected") or {}
    if not rejected:
        return None
    notes = []
    session = get_session()
    try:
        u = session.get(UserModel, user_id)
        for field, rj in rejected.items():
            if "min" not in rj:
                continue
            lo, hi, asked = rj["min"], rj["max"], rj["asked"]
            nearest = lo if asked < lo else hi
            if field == "calories":
                u.calorie_target = nearest
            else:
                u.protein_target = nearest
            unit = " cal" if field == "calories" else "g protein"
            notes.append(f"you said {asked}{unit}; {nearest}{unit} is as {'low' if asked < lo else 'high'} as I'll go "
                         f"for your stats (I'd have said {rj['computed']}{unit})")
        u.calorie_target_computed = r["computed"]["calories"]
        u.protein_target_computed = r["computed"]["protein"]
        u.targets_source = "user"
        session.commit()
    finally:
        session.close()
    if notes:
        logger.info("TARGETS_USER_CLAMPED user=%s %s", user_id, "; ".join(notes))
    return cap_first("; ".join(notes)) or None      # it opens the numbers sentence


GOAL_PHRASES = {
    "fat_loss": "cutting",
    "muscle_building": "building muscle",
    "fat_loss,muscle_building": "recomp",
    "muscle_building,fat_loss": "recomp",
    "general_fitness": "general fitness",
    "endurance": "endurance",
    "strength": "getting stronger",
}


def _clock(hhmm: str | None) -> str:
    """'09:30' → '9:30', '00:00' → '12', '14:00' → '2'. A description stays as-is."""
    t = (hhmm or "").strip()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", t)
    if not m:
        return t
    h, mm = int(m.group(1)) % 12 or 12, m.group(2)
    return f"{h}" if mm == "00" else f"{h}:{mm}"


def _clock_ampm(hhmm: str | None) -> str:
    """'09:30' → '9:30am', '00:00' → '12am', '14:00' → '2pm', '02:00' → '2am'. A description stays as-is.
    Founder, 2026-12-05: a guessed wake or sleep time is said with am or pm, so "down by 2" cannot be misread."""
    t = (hhmm or "").strip()
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", t)
    if not m:
        return t
    return _clock(t) + ("am" if int(m.group(1)) % 24 < 12 else "pm")


GOAL_VERBS = {
    "fat_loss": "lose fat",
    "muscle_building": "build muscle",
    "strength": "get stronger",
    "general_fitness": "get healthier",
    "endurance": "build endurance",
}


def _goal_clause(goal: str | None) -> str:
    """'tryna lose fat while building muscle and getting stronger' from the signup enum.
    Live 2026-10-05 (user 48): the raw "fat loss,muscle building,strength" leaked into
    the summary. One goal → 'tryna build muscle'; two or more → first + 'while' + the
    rest in -ing form."""
    parts = [g.strip() for g in (goal or "").replace(" ", "_").split(",") if g.strip()]
    verbs = [GOAL_VERBS.get(g, g.replace("_", " ")) for g in parts] or ["get healthier"]
    if len(verbs) == 1:
        return f"trying to {verbs[0]}"
    ing = {"lose fat": "losing fat", "build muscle": "building muscle", "get stronger": "getting stronger",
           "get healthier": "getting healthier", "build endurance": "building endurance"}
    rest = [ing.get(v, v) for v in verbs[1:]]
    tail = rest[0] if len(rest) == 1 else ", ".join(rest[:-1]) + " and " + rest[-1]
    return f"trying to {verbs[0]} while {tail}"


SUMMARY_CLOSER = "Let me know if anything seems off or confusing, or if you want to know how I got the numbers"
SUMMARY_CLOSER_SHORT = "Anything off or confusing, say so"   # the one-bubble summary (founder, 2026-10-10)
SUMMARY_FOOD_CLAUSE = "Text me what you eat or send a pic and I log it from there"   # directive steps (2026-10-12)


def numbers_sentence(user, targets: dict, clamp_note: str | None = None) -> str:
    """The numbers as the close says them, code-authored so every number is real: their own
    pick, a ramp from what they eat now, a bounded self-stated target, or the plain start.
    Shared by the one-bubble summary and the week-one close (week_one.py)."""
    if clamp_note:
        numbers = f"{clamp_note}. So {user.calorie_target} cal and {user.protein_target}g protein a day to start"
    elif getattr(user, "targets_source", None) == "user" and user.calorie_target and user.protein_target:
        numbers = (f"{user.calorie_target} cal and {user.protein_target}g protein a day to start, your pick "
                   f"(I'd have said {targets['calories']}/{targets['protein']}g)")
    elif targets.get("ramp"):
        r = targets["ramp"]
        numbers = (f"You're at about {r['from_intake']} cal now, so {targets['calories']} cal and "
                   f"{targets['protein']}g protein a day to start — your stats say more like {r['full_calories']} "
                   f"and {r['full_protein']}g eventually, we step up to it as the scale moves")
    elif targets.get("cut_from_intake"):
        c = targets["cut_from_intake"]
        numbers = (f"You said you eat about {c['from_intake']} cal now, so we start right there: {targets['calories']} cal "
                   f"and {targets['protein']}g protein a day, and the scale tells us where to go from there")
    else:
        numbers = f"So {targets['calories']} cal and {targets['protein']}g protein a day to start"
    stepped = (targets.get("ramp") or targets.get("cut_from_intake")) and not clamp_note
    tail = "" if stepped else ", we adjust in a few weeks"
    # Sex not given: say what that does to the number and which choice was made, once, where the number is given.
    if targets.get("sex_assumed") == "midpoint" and getattr(user, "targets_source", None) != "user":
        try:
            import macro_calculator as _mc
            gap = _mc.sex_gap_calories(user)
        except Exception:  # noqa: BLE001
            gap = 0
        if gap >= 50:
            tail += (f". One thing: your sex changes that number by about {gap} cal a day and you didn't give it, so I set it "
                     f"halfway between the two. Tell me if you want it exact, totally fine if not")
    return numbers + tail


def _build_confirmation_summary(user, clamp_note: str | None = None) -> str:
    """The summary that closes onboarding, code-authored so every number is real. Since
    2026-10-10 (ONBOARDING_SUMMARY_ONE_BUBBLE) it is ONE bubble: the facts, "so 2450 cal and
    141g protein a day to start, we adjust in a few weeks", the short closer, the link.
    Flag off → the two bubbles below (founder copy, 2026-10-09), code-authored so
    every number is real (live, user 27: the model wrote "2300 cal and 150g protein" —
    numbers it cannot set):

      ok so far this is what i have: ur 5'6 139, training 4 days a week in the evenings,
      up at 12 down by 3, tryna lose fat while building muscle and getting stronger
      ---
      im thinking 2450 cal and 139g protein a day. we run this for the first few weeks
      and adjust off how ur feeling and whether ur making progress. lmk if anything
      seems off or confusing, or if u wanna know how i got the numbers
      <profile link>

    States only what they gave — a fact they didn't give is a trust break ("20 years
    old" recited when age was never asked). Wake/sleep stay in on purpose: a swapped 2am
    bedtime (user 27) is only catchable here; a code-pinned estimate reads as a guess.
    The closer is "seems off or confusing" (founder): they can't know what's wrong, they
    can know what's confusing. The profile link rides with the summary (not the rundown)."""
    targets = calculate_targets(user)
    nutrition_only = _is_nutrition_only(user)

    who = []
    if user.height_ft:
        who.append(f"{user.height_ft}'{user.height_in or 0}")
    if user.weight_lbs:
        who.append(f"{int(user.weight_lbs)}")
    parts = [("you're " + " ".join(who))] if who else []
    if not nutrition_only and user.workout_days:
        days = str(user.workout_days).strip()
        when = ""
        wt = (user.workout_time or "").strip().lower()
        if getattr(user, "workout_times", None):
            from training_time import describe
            when = ", " + describe(user)          # "mornings mon/wed, evenings tue/thu" / "mornings or evenings"
        elif wt:
            when = {"08:00": " in the mornings", "14:00": " in the afternoons", "18:00": " in the evenings",
                    "morning": " in the mornings", "afternoon": " in the afternoons",
                    "evening": " in the evenings"}.get(wt, f" at {_clock(wt)}")
        if days.replace("-", "").replace("+", "").isdigit():
            guess = " (my guess, tell me which days it usually is)" if training_days_estimated(user) else ""
            parts.append(f"training {days} days a week{when}{guess}")
        else:
            parts.append(f"training {days.replace(',', '/')}{when}")
    if user.wake_time or user.sleep_time:
        bits = []
        guess = bool(getattr(user, "sleep_estimated", False))
        if user.wake_time:
            bits.append(f"up {'around' if guess else 'at'} {_clock_ampm(user.wake_time)}")
        if user.sleep_time:
            bits.append(f"down {'around' if guess else 'by'} {_clock_ampm(user.sleep_time)}")
        parts.append(" ".join(bits) + (" (my guess, fix it anytime)" if guess else ""))
    parts.append(_goal_clause(user.goal))
    if not nutrition_only:
        try:
            from workouts.routine import describe_routine
            if describe_routine(getattr(user, "custom_templates", None)):
                parts.append("your own routine's on your cards")
            elif getattr(user, "split_days", None):
                parts.append("split is " + " / ".join(_day_label(d) for d in user.split_days))
        except Exception:  # noqa: BLE001
            pass
    first = "Ok so far this is what I have: " + ", ".join(p for p in parts if p)

    try:
        link = profile_url(user)
    except Exception:  # noqa: BLE001
        link = ""
    if getattr(config, "ONBOARDING_SUMMARY_ONE_BUBBLE", True):
        # ONE bubble (founder, 2026-10-10): the facts, the numbers, the short closer, the link.
        one = f"{first}. {numbers_sentence(user, targets, clamp_note)}. {SUMMARY_CLOSER_SHORT}"
        if getattr(config, "SETUP_STEPS_DIRECTIVE_ENABLED", True):
            one += f". {SUMMARY_FOOD_CLAUSE}"      # the rundown is gone: the core loop rides here
        return one + (f"\n{link}" if link else "")

    if clamp_note:
        numbers = f"{clamp_note}. So {user.calorie_target} cal and {user.protein_target}g protein a day"
    elif getattr(user, "targets_source", None) == "user" and user.calorie_target and user.protein_target:
        numbers = (f"{user.calorie_target} cal and {user.protein_target}g protein a day, your pick "
                   f"(I'd have said {targets['calories']}/{targets['protein']}g)")
    elif targets.get("ramp"):
        r = targets["ramp"]
        numbers = (f"You're at about {r['from_intake']} cal now, so I'm thinking {targets['calories']} cal and "
                   f"{targets['protein']}g protein a day to start — your stats say more like {r['full_calories']} "
                   f"eventually, we step up to it")
    else:
        numbers = f"I'm thinking {targets['calories']} cal and {targets['protein']}g protein a day"
    second = (f"{numbers}. We run this for the first few weeks and adjust off how you're feeling and whether "
              f"you're making progress. {SUMMARY_CLOSER}")
    if link:
        second += f"\n{link}"
    return f"{first}\n---\n{second}"


# Live 2026-09-22 (user 42): with `diet` still unknown the bundle reply ended "i think
# i got everything i need on u now" — and the next inbound re-asked it. Stated in
# every intake builder so the model can't close a conversation code hasn't closed.
_NOT_DONE_LINE = ("You are NOT done getting to know them yet — never say you're done, that "
                  "you've got all you need, or that you're 'off their back'; the conversation "
                  "closes only when nothing is still unknown, and code decides that, not you. ")


SKIP_SENTINEL = "[skip]"   # a continuation turn that needs no reply → code reacts 👍 instead


# Campus facts from the model's memory go stale (live 2026-10-11 AND 2026-10-13, two
# accounts: "u basically live in soda" — CS moved; the founder corrected it both times).
_NO_CAMPUS_FACTS_FROM_MEMORY = ("Never assert a campus-location fact from memory — which building a major lives in, "
                                "where a department or hall is, what's new on campus: buildings move. Search it "
                                "this semester or ask where they actually end up ('where do u end up studying').")


# The model never pins sleep itself (live 2026-10-10: it pegged "up 11, down 3" a turn
# before code pinned 11/2 — two guesses in the thread). Code pins; the reply says it.
_NO_SLEEP_GUESS_LINE = ("Never invent wake/sleep clock times yourself: a vague sleep answer gets a "
                        "code-pinned guess, and you'll be handed the exact clause to say.")


# A privacy / data question during setup (live 2026-10-16, user 66: "how is the privacy of this
# conversation?" then "what information does cued store" — both got one thin line glued to the
# same setup ask, twice; she stopped replying). It pauses the interview for one turn.
_PRIVACY_RE = re.compile(
    r"\b(?:privacy|private|confidential|confidentiality|anonymous"
    r"|who (?:can |else )?(?:see|sees|read|reads|has access)"
    r"|(?:what|which|how much) (?:info|information|data|stuff) (?:do|does|are|is|will|can|would) (?:you|u|cued|it|this) (?:store|keep|save|collect|have|see|track|hold)"
    r"|(?:do|does|did|will|would) (?:you|u|cued|this|it) (?:store|keep|save|collect|sell|share|record|log) (?:my |our |this |the )?(?:info|information|data|convo|conversation|messages|texts|stuff)"
    r"|(?:is|are) (?:this|these|my|our) (?:convo|conversation|chats?|texts?|messages?|data|info) (?:private|safe|secure|stored|saved|shared|sold)"
    r"|(?:sell|selling|share|sharing) (?:my |our )?(?:data|info|information)"
    r"|data (?:policy|protection|security|privacy)|how (?:secure|safe) (?:is|are))\b",
    re.IGNORECASE,
)

_PRIVACY_BLOCK = (
    "PRIVACY TURN: they just asked about privacy / what's stored. Pause setup for this reply — "
    "no setup question, no 'last thing', no 'anyway'. Answer plainly and completely in two or "
    "three short sentences, all of it: what's kept on their account (the stats they gave, what "
    "they log — food, training, sleep — and this conversation) and why (so the coaching fits "
    "them, not a generic plan); it's never sold or shared with anyone; once setup is done they "
    "get a profile link where they can see everything that's stored; and they can tell you to "
    "delete any of it, or all of it, any time and you'll do it. Don't name vendors or models "
    "unless they ask. Then stop — setup picks back up next turn."
)


def is_privacy_question(text: str) -> bool:
    return bool(text and _PRIVACY_RE.search(text))


def _build_friend_reply(user, incoming_message: str, system_prompt: str,
                        missing_fields: list, *, assumption_note: str | None = None,
                        continuation_prev: str | None = None, privacy: bool = False) -> str:
    """The onboarding reply: engage the specific thing they said; if there's a
    natural reason, weave in ONE question from STILL UNKNOWN. This replaces both
    the eight-question big ask and the two-field gap bundling — a friend never
    sends either.

    assumption_note — code just pinned an estimate (sleep) from a vague answer; the
    reply states the guess in one clause and does not ask about it again.
    continuation_prev — this text landed while the previous reply was going out: it's
    more of the same thought, the previous reply already asked its question, and the
    model may answer with SKIP_SENTINEL (code reacts 👍)."""
    unknown = ", ".join(f[1].split(" — ")[0] for f in missing_fields) or "nothing"
    if continuation_prev:
        instruction = (
            f"{user.name} sent this RIGHT AFTER their previous text — they hadn't seen your last "
            f"reply yet, so it's more of the same thought, not an answer to you:\n\n"
            f"\"{incoming_message}\"\n\n"
            f"Your last reply already went: \"{continuation_prev}\". Its question is still on the "
            f"floor — do NOT ask it again in other words, and do not ask anything new. If the new "
            f"text changes nothing, output exactly {SKIP_SENTINEL} and nothing else. If it adds "
            f"something worth a word (a correction, a joke, an answer to your question after all), "
            f"reply in ONE short sentence with no question. {_NOT_DONE_LINE}"
        )
        return _generate(system_prompt, instruction, user_id=user.id)
    instruction = (
        f"{user.name} just texted you: \"{incoming_message}\"\n\n"
        f"Reply as the friend. React to the specific thing they said — have a take, be "
        f"curious about it. If they named a class (a course number always counts), a campus "
        f"place, a restaurant, or an event, search it first and use one detail from this "
        f"semester. {_NO_CAMPUS_FACTS_FROM_MEMORY} "
        + (f"{assumption_note} " if assumption_note else "")
        + (f"{_PRIVACY_BLOCK} One message, one paragraph, no greeting. {_NOT_DONE_LINE}" if privacy else
           f"End with ONE question that would tell you one of these you still don't know: "
        f"{unknown} — the one that fits what they said; if nothing fits, ask the first one plainly. "
        f"A reply with no question stalls setup and puts the next move on them. Nothing else is "
        f"worth a question. One message, one paragraph, no greeting, ONE question at most "
        f"— pick it before you write; a second question only if it's the same topic and joined "
        f"with 'and'. Never a second paragraph, never a visible edit. {_NO_SLEEP_GUESS_LINE} "
        f"{_NOT_DONE_LINE}")
    )
    return _generate(system_prompt, instruction, user_id=user.id)


# ─── When is a list appropriate? (founder: keep the big ask + bundle for that) ──
# Default is the friend reply. These are the exceptions, all code-decided:
BIG_ASK_AFTER_TURNS = 6    # coach replies so far, with >= BIG_ASK_MIN_UNKNOWN still unknown
BIG_ASK_MIN_UNKNOWN = 3
BUNDLE_AFTER_TURNS = 4     # coach replies so far, with <= 2 unknown → close it out in one ask
_ASKS_FOR_THE_LIST = re.compile(
    r"\b(what (do|else do|all do) (you|u) need|what (info|information|details?) (do you|do u|you|u) (need|want)"
    r"|what should i (send|tell|give) (you|u)|just (ask|tell) me (what|everything)"
    r"|(send|give) me the (list|questions)|what else (do you|do u|you|u) (need|want)"
    r"|ask me (the|your) questions|hit me with (the|your) questions|what('s| is) the (list|form))\b",
    re.IGNORECASE,
)


BIG_ASK_MESSAGE_TYPE = "onboarding_bigask"  # the one-text ask, marked so it can't repeat


def _big_ask_sent(user_id: int) -> bool:
    """Has the one-text big ask already gone out this onboarding? Live 2026-09-22
    (user 42): three consecutive big asks, each opening "alr real talk, just drop me
    the basics in one text" — the list is a one-time move, not a mode."""
    from models import get_session, Message
    session = get_session()
    try:
        return bool(session.query(Message.id)
                    .filter(Message.user_id == user_id, Message.direction == "out",
                            Message.message_type == BIG_ASK_MESSAGE_TYPE).first())
    finally:
        session.close()


def _coach_turns(user_id: int) -> int:
    """Conversational turns so far = coach onboarding replies already sent, hook
    excluded. NOT inbound rows: people text in bursts ("Nah I lwk got plans" /
    "pizza in sf" / "at this Tonys place" / "apparently its really good?") and the
    buffer folds a burst into ONE turn — counting rows fired the big ask on the
    founder's second exchange (live, 2026-09-11 14:13 UTC)."""
    from models import get_session, Message
    session = get_session()
    try:
        outs = (session.query(Message)
                .filter(Message.user_id == user_id, Message.direction == "out",
                        Message.message_type.in_(("onboarding", BIG_ASK_MESSAGE_TYPE))).count())
        return max(0, outs - 1)  # the hook is not a reply
    finally:
        session.close()


def _intake_mode(incoming_message: str, missing_fields: list, turns: int,
                 big_ask_sent: bool = False) -> str:
    """'friend' (default) | 'big_ask' | 'bundle'.
    big_ask — they asked for the list, or the coach has already replied BIG_ASK_AFTER_TURNS+
              times with BIG_ASK_MIN_UNKNOWN+ fields still unknown (a friend would say
              "alr real talk, let me just get the basics" rather than fish forever).
              ONCE per onboarding unless they ask again: after it's been sent, what's
              still missing comes back through the friend reply / the bundle.
    bundle  — one or two fields left after BUNDLE_AFTER_TURNS+ turns (or they asked):
              close it out in one natural ask instead of stretching two more replies.
    Anything else is the friend reply."""
    n = len(missing_fields)
    if n == 0:
        return "friend"  # nothing to ask for — never a list
    asked = bool(_ASKS_FOR_THE_LIST.search(incoming_message or ""))
    if n <= 2 and n > 0 and (asked or turns >= BUNDLE_AFTER_TURNS):
        return "bundle"
    if asked:
        return "big_ask"
    if big_ask_sent:
        return "friend"
    if turns >= BIG_ASK_AFTER_TURNS and n >= BIG_ASK_MIN_UNKNOWN:
        return "big_ask"
    return "friend"


# How each still-unknown thing is asked in plain words (founder, 2026-10-09: "what days u
# group together and in what order" is the split question asked confusingly). The big
# ask and the bundle name these; the friend reply gets the longer hint.
PLAIN_ASKS = {
    "height_weight": "your height and weight",
    "occupation": "what you do (I'm assuming Berkeley student — what major, any part time job)",
    "activity_level": "how much you're on your feet outside the gym",
    "avg_steps": "roughly how many steps you get in a day",
    "workout_days": "how many days a week you can train",
    "workout_time": "what time of day you usually train",
    "current_split": "what split you run and which days you hit what",
    "split_days": "what you hit each day",
    "cooking_situation": "if you cook most nights or it's dining hall",
    "current_intake": "roughly how many cals you eat in a normal day now (a guess is fine, so is 'no idea')",
    "diet": "anything you don't eat",
    "injuries": "anything that hurts or you have to work around",
    "wake_sleep": "roughly when you're up and when you sleep",
    "existing_tools": "any fitness apps or a watch you already use",
    "goal_talk": "what you actually want out of this, a few months from now",
}
# The gym bits go together in the big ask; the rest are "day" bits; sleep is never in it
# (asked once, on its own, as a rough range — a list answer is where "cooked" comes from).
_BIG_ASK_GYM = ("current_split", "split_days", "workout_days", "workout_time", "injuries")
_BIG_ASK_NEVER = ("wake_sleep", "goal_talk")      # their goal is a conversation, never an item on a list


# The same asks for someone who is not a student (no major, no dining hall).
PLAIN_ASKS_NOT_STUDENT = {
    "occupation": "what you do for work",
    "cooking_situation": "if you cook most nights or mostly eat out",
}


def _plain(field: tuple, user=None) -> str:
    if user is not None and field[0] in PLAIN_ASKS_NOT_STUDENT and not _assume_student(user):
        return PLAIN_ASKS_NOT_STUDENT[field[0]]
    return PLAIN_ASKS.get(field[0], field[1].split(" — ")[0])


def _build_big_ask_message(user, incoming_message: str, system_prompt: str, missing_fields: list) -> str:
    """The one-text ask for everything still unknown — used only when _intake_mode
    says it's appropriate (they asked for it, or the conversation has run long).
    Same friend voice: react to what they said first, then one natural ask. Gym
    things are asked together in plain words; steps and the rest come after, as
    their own clause; sleep is never on the list."""
    asked = [f for f in missing_fields if f[0] not in _BIG_ASK_NEVER]
    gym = [_plain(f, user) for f in asked if f[0] in _BIG_ASK_GYM]
    day = [_plain(f, user) for f in asked if f[0] not in _BIG_ASK_GYM]
    parts = []
    if gym:
        parts.append("about the gym: " + ", ".join(gym))
    if day:
        parts.append("and separately: " + ", ".join(day))
    fields_hint = "; ".join(parts) or "nothing"
    instruction = (
        f"{user.name} just texted you: \"{incoming_message}\"\n\n"
        f"STEP 1 (required): react to the specific thing they said, like a friend. If they "
        f"asked what you need, that's your cue — no apology, no preamble.\n\n"
        f"STEP 2: ask them to drop the basics in ONE text — {fields_hint}. Use these exact "
        f"plain phrasings or plainer; the gym things in one breath, the other things in their "
        f"own clause (steps are not a gym question). Not a numbered list. ONLY the things listed "
        f"here: anything they already told you is not on this list, so don't re-ask it. If THE "
        f"CONVERSATION SO FAR shows you already asked for 'the basics' once, do not reopen with "
        f"that same line — just name the specific bits still missing. 3-4 sentences max. No "
        f"greeting. This is the ONE time a list of things is okay; make it feel like one ask. "
        f"{_NOT_DONE_LINE}"
    )
    return _generate(system_prompt, instruction, user_id=user.id)


def _bundle_gap_questions(missing_fields: list, user, incoming_message: str, system_prompt: str) -> str:
    """Close out the last one or two unknowns in a single natural ask — used only
    when _intake_mode says so (late in the conversation, or they asked)."""
    gaps_str = " and ".join(_plain(f, user) for f in missing_fields[:2])
    instruction = (
        f"{user.name} just texted you: \"{incoming_message}\"\n\n"
        f"STEP 1: react to what they said like a friend (answer any question fully).\n"
        f"STEP 2: you're basically done getting to know them — ask about {gaps_str} in one "
        f"short, natural line ('last thing' energy), both in one breath if there are two. "
        f"Not a form. 1-2 sentences. No greeting. {_NO_SLEEP_GUESS_LINE} {_NOT_DONE_LINE}"
    )
    return _generate(system_prompt, instruction, user_id=user.id)


# ─── Stats in code: metric or imperial, before the model sees the message ─────
_HEIGHT_CM_RE = re.compile(r"\b(1\d\d|2[0-4]\d)\s*(?:cm|cms|centimet(?:er|re)s?)\b", re.I)
_HEIGHT_M_RE = re.compile(r"\b([12])[.,](\d{1,2})\s*(?:m|meters?|metres?)\b", re.I)
_HEIGHT_FTIN_RE = re.compile(
    r"\b([4-7])\s*(?:'|’|′|ft\.?|feet|foot)\s*(\d{1,2})?\s*(?:\"|”|″|''|in\.?|inches)?(?![\w'])", re.I)
_WEIGHT_KG_RE = re.compile(r"\b(\d{2,3}(?:[.,]\d)?)\s*(?:kg|kgs|kilos?|kilograms?)\b", re.I)
_WEIGHT_LB_RE = re.compile(r"\b(\d{2,3}(?:\.\d)?)\s*(?:lbs?|pounds?)\b", re.I)
_DAYS_N_RE = re.compile(r"\b([1-7])\s*(?:days?|x|times)\b(?:\s*(?:a|per|/|every)\s*(?:week|wk))?", re.I)
_DAY_NAMES = (("mon", r"\bmon(?:day)?s?\b"), ("tue", r"\btue(?:s|sday)?s?\b"), ("wed", r"\bwed(?:nesday)?s?\b"),
              ("thu", r"\bthu(?:r|rs|rsday)?s?\b"), ("fri", r"\bfri(?:day)?s?\b"), ("sat", r"\bsat(?:urday)?s?\b"),
              ("sun", r"\bsun(?:day)?s?\b"))
_DAY_KEYS = [k for k, _ in _DAY_NAMES]
_DAY_WORD = r"(?:mon(?:day)?|tue(?:s|sday)?|wed(?:nesday)?|thu(?:r|rs|rsday)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)s?"
_DAY_RANGE_RE = re.compile(rf"\b({_DAY_WORD})\s*(?:-|–|—|to|thru|through|till|til|until)\s*({_DAY_WORD})\b", re.I)
_REST_WORD = r"(?:rest|off)"


TRAINING_DAYS_ASSUMED = 4
_TRAINS_RE = re.compile(r"\b(?:gym|lift(?:ing|s)?|train(?:ing|s)?|work(?:ing)?\s?out|workouts?|sessions?)\b", re.I)
_VAGUE_DAYS_RE = re.compile(
    r"\bmost days\b|\bdepend(?:s|ing)\b(?: on (?:the|my) (?:day|week|schedule|classes|work))?|\bwhenever i (?:can|have time)\b|"
    r"\bwhen i (?:can|have time)\b|\b(?:it )?varies\b|\bchanges (?:every|week to) week\b|\bno set (?:days|schedule)\b|"
    r"\brandom days\b|\bnot consistent\b|\bon and off\b", re.I)
_EVERY_DAY_RE = re.compile(r"\b(?:every ?day|daily|7 days|seven days|all week)\b", re.I)


def vague_training_days(message: str) -> bool:
    """They said they train, and how often only vaguely: "go to gym 6-9pm depending on the day", "lifting most
    days". Not when they named days, gave a count, or said every day. Production 2026-12-05/06 (users 108, 110):
    both were stored as all seven days, which switches the calorie formula to the one built for athletes."""
    m = message or ""
    if not _TRAINS_RE.search(m) or not _VAGUE_DAYS_RE.search(m):
        return False
    if _EVERY_DAY_RE.search(m) or _DAYS_N_RE.search(m) or len(days_named(m)) >= 2:
        return False
    return True


def invented_every_day(extracted_days, message: str) -> bool:
    """The extractor answered with (nearly) every day of the week for a text that named no days, gave no count and
    did not say every day: "then workout in the afternoon/evening" became mon through sun (user 110)."""
    days = [d for d in str(extracted_days or "").lower().split(",") if d.strip()]
    if len(days) < 6:
        return False
    m = message or ""
    return not (_EVERY_DAY_RE.search(m) or _DAYS_N_RE.search(m) or len(days_named(m)) >= 2)


def _note_training_days(user_id: int, *, assumed: bool, words: str = "") -> None:
    """features_introduced["training_days_estimated"]: set while the count on file is the code's guess."""
    from sqlalchemy.orm.attributes import flag_modified
    from models import get_session, User as UserModel
    session = get_session()
    try:
        u = session.get(UserModel, user_id)
        if u is None:
            return
        f = dict(u.features_introduced) if isinstance(u.features_introduced, dict) else {}
        if assumed:
            f["training_days_estimated"] = {"words": " ".join((words or "").split())[:160]}
            # The named days the program side reads must not outlive the guess (production 2026-12-07, users 108 and
            # 110: workout_days said 4, confirmed_training_days still said all seven).
            u.confirmed_training_days = None
        elif "training_days_estimated" in f:
            f.pop("training_days_estimated", None)
        else:
            return
        u.features_introduced = f
        flag_modified(u, "features_introduced")
        session.commit()
    finally:
        session.close()


def training_days_estimated(user) -> bool:
    f = getattr(user, "features_introduced", None)
    return isinstance(f, dict) and bool(f.get("training_days_estimated"))


def days_named(text: str) -> list[str]:
    """The training days a text names, in week order. A range ("mon thru sat", "mon-fri", "fri
    to mon") is every day in it; "weekdays" is mon-fri; a day named as the rest day ("Sunday
    (rest day)", "sat and sun off", "rest on wed") is left out. Pure."""
    text = text or ""
    found = {key for key, pat in _DAY_NAMES if re.search(pat, text, re.I)}
    if not getattr(config, "DAY_RANGE_PARSE_ENABLED", True):
        return [k for k in _DAY_KEYS if k in found]
    for a, b in _DAY_RANGE_RE.findall(text):
        i, j = _DAY_KEYS.index(a.lower()[:3]), _DAY_KEYS.index(b.lower()[:3])
        found |= set(_DAY_KEYS[i:j + 1] if i <= j else _DAY_KEYS[i:] + _DAY_KEYS[:j + 1])
    if re.search(r"\bweekdays\b", text, re.I):
        found |= set(_DAY_KEYS[:5])
    # "sat and sun off", "Sunday (rest day)", "rest on wed": a run of day names with the rest word
    # right after it, or the rest word right before one.
    rest = set()
    text = _DAY_RANGE_RE.sub(" ; ", text)        # a range's own ends are never the rest days
    for m in re.finditer(rf"({_DAY_WORD}(?:\s*(?:,|and|&|/)\s*{_DAY_WORD})*)\s*\(?\s*(?:is |are |= |: )?(?:my |a |the )?{_REST_WORD}\b", text, re.I):
        rest |= {key for key, pat in _DAY_NAMES if re.search(pat, m.group(1), re.I)}
    for m in re.finditer(rf"\b(?:rest(?: days?)?|off days?|days? off)(?: is| are| on|:)?\s+({_DAY_WORD}(?:\s*(?:,|and|&|/)\s*{_DAY_WORD})*)", text, re.I):
        rest |= {key for key, pat in _DAY_NAMES if re.search(pat, m.group(1), re.I)}
    return [k for k in _DAY_KEYS if k in found and k not in rest]


_NO_INJURY_RE = re.compile(
    r"\bno injur\w*\b|\bnothing hurts?\b|\bnothing(?:'s| is)? (?:hurt|injured|wrong)\b|"
    r"\b(?:no|none|nothing|nah|nope)\b[^.!?\n]{0,20}\b(?:hurt\w*|injur\w*|pain)\b|"
    r"\b(?:injur\w*|pain)[^.!?\n]{0,12}\b(?:none|no|nothing)\b", re.I)
# "I have no injury. The only thing is my right shoulder feels weird sometimes from
# volleyball" (live 2026-10-28, user 88) — code wrote injuries='none', the program builder
# saw no constraint, and upper day led with bench + overhead press. A body part or the
# vocabulary of a niggle in the same message means the "no" is not the whole answer: leave
# it to the extractor, which reads the caveat.
_INJURY_CAVEAT_RE = re.compile(
    r"\b(?:knees?|shoulders?|hips?|wrists?|elbows?|ankles?|neck|(?:lower|upper|my) back|rotator|hamstrings?|quads?|"
    r"groin|shins?|achilles|feels? (?:weird|off|funny|tight|sore)|sore|tight|tweak\w*|acts? up|bugs? me|bothers?|"
    r"clicks?|pops?|flares?|pinch\w*|twinge\w*)\b", re.I)


def parse_stats(message: str) -> dict:
    """Deterministic read of the basics: height (cm / m / ft-in), weight (kg / lbs, or
    a bare number next to a height), training days ("3 days", "3x a week", "mon tue
    thu"), and an explicit no-injury statement.

    Since 2026-12-12 this decides NOTHING about the profile. A pattern cannot tell whose number it is ("my homie
    does 80lbs dumbbells", "sick for 3 days"), so the extractor reads the message and its reading is what is
    stored. This is used for the shape of the reply (was that a bare stats answer), to notice that a meal text
    might carry stats, and as the stand-in when the model cannot be reached (it fills what is empty, replaces
    nothing). It was written 2026-09-30 (user 47: "50 kg and 168 cm" twice, height never stored), when the
    extractor had no metric fields; it has had them since."""
    from signup_stats import cm_to_ft_in, kg_to_lbs
    text = (message or "").strip()
    out: dict = {}
    if not text:
        return out
    metric_height = False
    m = _HEIGHT_CM_RE.search(text)
    if m:
        ft, inch = cm_to_ft_in(int(m.group(1)))
        if ft:
            out["height_ft"], out["height_in"], metric_height = ft, inch, True
    else:
        m = _HEIGHT_M_RE.search(text)
        if m:
            ft, inch = cm_to_ft_in(int(m.group(1)) * 100 + int(m.group(2).ljust(2, "0")))
            if ft:
                out["height_ft"], out["height_in"], metric_height = ft, inch, True
        else:
            m = _HEIGHT_FTIN_RE.search(text)
            if m and not re.match(r"\s*(?:days?|x|times|hrs?|hours?|a week)", text[m.end():], re.I):
                out["height_ft"], out["height_in"] = int(m.group(1)), int(m.group(2) or 0)
    height_span = m.span() if (m and "height_ft" in out) else None

    w = _WEIGHT_KG_RE.search(text)
    if w:
        lbs = kg_to_lbs(w.group(1))
        if lbs:
            out["weight_lbs"] = lbs
    else:
        w = _WEIGHT_LB_RE.search(text)
        if w:
            try:
                lbs = float(w.group(1))
                if 60 <= lbs <= 600:
                    out["weight_lbs"] = lbs
            except ValueError:
                pass
        elif height_span:
            # "5'6 and 120" / "168cm 50" — a bare number beside a height is the weight,
            # in the same system as the height.
            rest = text[:height_span[0]] + " " + text[height_span[1]:]
            for n in re.findall(r"\b(\d{2,3}(?:\.\d)?)\b", rest):
                v = float(n)
                if metric_height and 35 <= v <= 200:
                    out["weight_lbs"] = kg_to_lbs(v)
                    break
                if not metric_height and 80 <= v <= 400:
                    out["weight_lbs"] = v
                    break

    days = days_named(text)
    if len(days) >= 2:
        out["workout_days"] = ",".join(days)
    else:
        d = _DAYS_N_RE.search(text)
        if d:
            out["workout_days"] = d.group(1)

    if _NO_INJURY_RE.search(text) and not _INJURY_CAVEAT_RE.search(text):
        out["injuries"] = "none"
    return {k: v for k, v in out.items() if v is not None}


# They want the workout. With the card-critical fields in, that completes onboarding
# right then (the rest is learned during coaching); without them, the reply asks for
# exactly those — the friend's one list, and never a fake card.
_SLEEP_FIELDS = ("wake_time", "wake_time_alt", "wake_days_alt", "sleep_time")
_ALREADY_TOLD_RE = re.compile(r"\b(already|just) (told|said|mentioned)\b|\bi (told|said) (u|you)\b", re.I)
# A joint, or the vocabulary of working around one (live memory text: "warms up with leg
# extensions and leg curls before squatting on leg day" names no joint).
_JOINT_RE = re.compile(r"\b(knee|knees|shoulder|shoulders|back|hip|hips|wrist|wrists|elbow|elbows|ankle|ankles|neck|"
                       r"leg|legs|squat|squats|squatting|warm(?:s|ing)?[ -]?ups?|work(?:s|ing)? around|brace|sleeve|wrap|"
                       r"rehab|pre-?hab)\b", re.I)


def _injuries_from_memory(user) -> str | None:
    """The joint work-around they described earlier (stored as a training preference by
    memory extraction, e.g. "warms up with leg extensions and leg curls before squatting on
    leg day"), when they say they already told you — that IS their injuries answer."""
    mem = getattr(user, "user_profile_memory", None) or {}
    for cat in ("constraints", "training_preferences", "identity"):
        for item in (mem.get(cat) or []):
            t = (item.get("text") if isinstance(item, dict) else str(item)) or ""
            if _JOINT_RE.search(t):
                return t.strip()[:200]
    return None


# ─── Sleep: asked once; a vague answer becomes a stated estimate ─────────────
# Founder's own run (2026-10-05, msgs 5799-5805): "sleep schedule is cooked" → three
# clarifiers before the coach gave up and guessed. The guess was right the first time.
_SLEEP_ASK_RE = re.compile(r"\b(wake|up at|sleep|bed|crash|schedule|nocturnal|night owl)\b", re.I)
_SLEEP_TOPIC_RE = re.compile(r"\b(sleep|schedule|wake|bed|crash|up (?:late|early|at))\b", re.I)
# A bad schedule with no direction named IS a late one for a student ("fucked", "cooked",
# "trash", "messed up"): the failure mode is always later, never earlier. "random" is only
# for explicit randomness ("all over the place", "varies", "depends"). Founder, 2026-10-13:
# the 9/1 "random" pin for "so fucked honestly" was worse than the coach's own 11/2.
_SLEEP_LATE_RE = re.compile(r"\b(late|cooked|fucked|trash|bad|terrible|messed up|nonexistent|nocturnal|night owl|"
                            r"3 ?am|4 ?am|noon|sleep in|stay(?:ing)? up)\b", re.I)
_SLEEP_EARLY_RE = re.compile(r"\b(early|early bird|before (?:7|8)|up at (?:6|7))\b", re.I)
_SLEEP_VAGUE_RE = re.compile(
    r"\b(cooked|all over|random|inconsistent|varies|depends|no schedule|whenever|messed up|"
    r"fucked|trash|bad|terrible|nonexistent|late|early|night owl|nocturnal|sleep in|stay(?:ing)? up)\b", re.I)
# "I get sleepy in late evening" is someone who is done by the evening, not someone on a late schedule. Production
# 2026-12-05 (user 107): the word "late" put them in the late bucket (up 11, down 2), so check-ins were allowed
# until 2am and held until 11am for a person with morning class.
_SLEEPY_EVENING_RE = re.compile(
    r"\b(?:sleepy|tired|drowsy|exhausted|wiped|dead)\s+(?:in|by|around|at|come|during)\s+(?:the\s+)?"
    r"(?:late\s+|early\s+|mid\s+)?(?:evenings?|nights?|night ?time)\b", re.I)
SLEEP_ESTIMATES = {"late": ("11:00", "02:00"), "early": ("07:00", "23:00"), "random": ("09:00", "01:00")}
_SLEEP_HOUR_RE = re.compile(
    r"\b(?:wake|woke|waking|up|bed|sleep|asleep|crash|down)\b[^.?!\n\d]{0,24}?"
    r"\b(?:at|around|by|like|till|til|until)\s+(?:like\s+)?\d{1,2}\b", re.I)


def classify_sleep_answer(message: str, prev_coach: str | None) -> str | None:
    """'late' | 'early' | 'random' when `message` is a qualitative sleep answer (no clock
    times in it, and either the coach just asked about sleep or the text is about
    sleep), else None. Pure."""
    m = message or ""
    if re.search(r"\b\d{1,2}(:\d\d)?\s*(am|pm)?\b", m) and re.search(r"\b(am|pm|:\d\d)\b", m, re.I):
        return None                                   # it has a clock time: the extractor's job
    # "3pm" has no word break before "pm", so the check above missed it; and a bare hour tied to waking or
    # sleeping ("wake up at 7", "up till 1 or 2", "crash at like 3") is a time they gave, not a vague answer.
    if re.search(r"\b\d{1,2}(?::\d\d)?\s*(?:am|pm)\b", m, re.I) or _SLEEP_HOUR_RE.search(m):
        return None
    asked = bool(prev_coach and _SLEEP_ASK_RE.search(prev_coach))
    on_topic = bool(_SLEEP_TOPIC_RE.search(m))
    if (asked or on_topic) and _SLEEPY_EVENING_RE.search(m):
        return "early"                                # done by the evening: the guess that keeps texts out of their night
    if not (asked or on_topic) or not _SLEEP_VAGUE_RE.search(m):
        return None
    if _SLEEP_LATE_RE.search(m):
        return "late"
    if _SLEEP_EARLY_RE.search(m):
        return "early"
    return "random"


def pin_sleep_estimate(user_id: int, kind: str) -> tuple[str, str] | None:
    """Store the estimate for `kind` on the user (wake_time/sleep_time + sleep_estimated)
    when neither time is set. Returns (wake, sleep) when pinned."""
    from models import get_session, User as UserModel
    wake, sleep = SLEEP_ESTIMATES[kind]
    session = get_session()
    try:
        row = session.get(UserModel, user_id)
        if not row or row.wake_time or row.sleep_time:
            return None
        row.wake_time, row.sleep_time, row.sleep_estimated = wake, sleep, True
        session.commit()
    finally:
        session.close()
    logger.info("ONBOARDING_SLEEP_ESTIMATED user=%s kind=%s wake=%s sleep=%s", user_id, kind, wake, sleep)
    return wake, sleep


_SLEEP_CLAUSE_RE = re.compile(r"[^.!?\n]*\b(peg|guess|up around|down around|up at|down by|wake|crash)\b[^.!?\n]*\d[^.!?\n]*[.!?]?", re.I)


_STATED_UP_RE = re.compile(r"\b(?:up|(?:wake|awake|waking)(?:\s+up)?)\s+(?:around|at|by|like)?\s*(\d{1,2})(?::(\d\d))?\s*(am|pm)?(?:ish)?\b", re.I)
# "sleep around 1" / "out by 2" need the preposition: "sleep 7 hours" is not a bedtime.
_STATED_DOWN_RE = re.compile(r"\b(?:(?:down|crash|asleep|bed)\s+(?:around|at|by|like)?|(?:sleep|sleeping|out)\s+(?:around|at|by|like))"
                             r"\s*(\d{1,2})(?::(\d\d))?\s*(am|pm)?(?:ish)?\b", re.I)
# A sentence of the coach's own that only says the guess can be changed. The code's clause already ends that way.
_FIX_IT_SENTENCE_RE = re.compile(
    r"(?:(?<=[.!?])\s+|^\s*)(?:and\s+)?(?:(?:you|u) can |feel free to |just )?(?:fix|change|correct|adjust) "
    r"(?:it|that|this|them|those)\s+(?:anytime|any time|whenever(?: (?:you|u) want)?|later)\s*(?:[.!]+|$)", re.I)


def parse_stated_sleep_guess(text: str) -> tuple[str, str] | None:
    """The wake/sleep pair the coach STATED as its guess ("peg u at up around 11, down around
    2ish") → ("11:00", "02:00"); None when the reply states no pair. am/pm by convention when
    missing: a wake hour 1–11 is am, 12 is noon; a bed hour 0–5 is am, 6–11 is pm, 12 is midnight."""
    up, down = _STATED_UP_RE.search(text or ""), _STATED_DOWN_RE.search(text or "")
    if not (up and down):
        return None

    def _hhmm(m, *, wake: bool) -> str | None:
        h, mm, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
        if not 0 <= h <= 12 or not 0 <= mm < 60:
            return None
        if ap == "pm" and h != 12:
            h += 12
        elif ap == "am" and h == 12:
            h = 0
        elif not ap and not wake and h == 12:
            h = 0                # "down by 12" is midnight, not noon
        elif not ap and not wake and h >= 6:
            h += 12              # "down by 11" is 23:00; "down around 2" is 02:00
        return f"{h:02d}:{mm:02d}"
    w, sl = _hhmm(up, wake=True), _hhmm(down, wake=False)
    return (w, sl) if (w and sl) else None


def enforce_sleep_clause(text: str, wake: str, sleep: str) -> str:
    """The stated sleep guess must be CODE's numbers. Live 2026-10-13 05:04 (user 51): code
    pinned 09:00/01:00 and the reply said "peg u at up around 11, down around 2ish" — a
    second guess in the thread, and the summary would contradict the bubble. A sentence
    that states a guess with hours not matching the pinned pair is replaced by the canonical
    clause; a reply with no such sentence gets the clause appended."""
    canon = f"I'm going to guess up around {_clock_ampm(wake)} and down by {_clock_ampm(sleep)}, fix it anytime"
    want = {_clock(wake).lower(), _clock(sleep).lower()}

    def _hours(sentence: str) -> set:                       # bare hours: "11am" and "11" are the same guess
        return {re.sub(r"\s*(?:am|pm)$", "", m.lower()) for m in re.findall(r"\b\d{1,2}(?::\d\d)?\s*(?:am|pm)?\b", sentence)}
    found = False
    out = text or ""
    for m in list(_SLEEP_CLAUSE_RE.finditer(out)):
        hrs = {h.replace(" ", "") for h in _hours(m.group(0))}
        found = True
        if hrs and not hrs <= {w.replace(" ", "") for w in want}:
            lead = m.group(0)[:len(m.group(0)) - len(m.group(0).lstrip())]     # keep the space before the sentence
            out = out.replace(m.group(0), lead + canon + ("." if m.group(0).rstrip().endswith((".", "!", "?")) else ""), 1)
    if not found:
        out = f"{out.rstrip()} {canon}".strip()
    # Production 2026-12-05 (user 107): the coach wrote its guess as two sentences ("… Fix it anytime."), the first
    # was replaced by the clause, and the text went out as "…, fix it anytime. Fix it anytime." Said once.
    if canon in out:
        i = out.index(canon)
        head, tail, punct = out[:i], out[i + len(canon):], ""
        if tail[:1] in (".", "!", "?"):
            punct, tail = tail[0], tail[1:]
            tail = _FIX_IT_SENTENCE_RE.sub(" ", "." + tail)[1:]     # the "." gives the pattern its sentence start
        head = _FIX_IT_SENTENCE_RE.sub(" ", head)
        out = re.sub(r"[ \t]{2,}", " ", head + canon + punct + tail).strip()
    return out


def _stated_pair_with_ampm(text: str, pair: tuple[str, str]) -> str:
    """The coach stated its own pair without am/pm ("up around 11, down around 2"): add them, from the pair as it
    was read. Hours that already carry am/pm are left alone."""
    out = text
    for rx, hhmm in ((_STATED_DOWN_RE, pair[1]), (_STATED_UP_RE, pair[0])):
        m = rx.search(out)
        if not m or m.group(3):
            continue
        end = m.end(2) if m.group(2) else m.end(1)
        tail = out[end:]
        if tail[:3].lower() == "ish":                        # "2ish" → "2am"
            tail = tail[3:]
        out = out[:end] + ("am" if int(hhmm[:2]) < 12 else "pm") + tail
    return out


def _reconcile_sleep_guess(user_row, text: str) -> str:
    """One guess in the thread, and it's the COACH's when it stated one (founder, 2026-10-13:
    "why are we using the code numbers if the coach has reasoned better numbers" — the model
    knows a CS student's "so fucked" means 11/2, the code bucket doesn't): the stated pair
    becomes the stored estimate (still flagged as a guess, so the summary says so). A reply
    that states no pair gets code's clause appended so the guess is said once."""
    pair = parse_stated_sleep_guess(text)
    if pair:
        if (user_row.wake_time, user_row.sleep_time) != pair:
            from models import get_session, User as _U
            session = get_session()
            try:
                row = session.get(_U, user_row.id)
                if row and row.sleep_estimated:
                    row.wake_time, row.sleep_time = pair
                    session.commit()
                    user_row.wake_time, user_row.sleep_time = pair
                    logger.info("ONBOARDING_SLEEP_GUESS_ADOPTED user=%s wake=%s sleep=%s", user_row.id, *pair)
            finally:
                session.close()
        return _stated_pair_with_ampm(text, pair)
    fixed = enforce_sleep_clause(text, user_row.wake_time, user_row.sleep_time)
    if fixed != text:
        logger.info("ONBOARDING_SLEEP_CLAUSE_APPENDED user=%s", user_row.id)
    return fixed


def _assumption_note(wake: str, sleep: str) -> str:
    return (f"They just gave a vague sleep answer, so it's a GUESS now: code's default is up around "
            f"{_clock_ampm(wake)}, down around {_clock_ampm(sleep)} — if what they said and who they are point to "
            f"better numbers, use yours (code stores whatever pair you state). Say the guess in ONE clause, "
            f"with am or pm on both times, as a friend would ('ima guess up around {_clock_ampm(wake)} and down by "
            f"{_clock_ampm(sleep)}, fix it anytime'), and do NOT ask about sleep again — not even as an echo ('cooked how,'): their "
            f"vague answer is the answer.")


# ─── Continuation turns: the question that already went is not asked twice ────
# "got" leads a question ("got any number?") — but not "got it", "got u", "gotcha": live
# 2026-10-17 (user 40) strip_questions dropped "got it, we'll keep anything wrist-heavy light…"
# as a question and the repeat guard's kept text came out empty → a 👍 was the whole reply.
# An optional hedge before the lead — "roughly how many cal u eat…", "so what split u run" (live
# 2026-10-28, user 88: the unmarked hedged ask got a second copy glued on by the backstop).
# Only a wh-word / aux may follow the hedge — "ok u got this" stays a statement.
_Q_LEAD_RE = re.compile(r"^(?:(?:roughly|about|approx(?:imately)?|so|and|also|ok|okay|alr|real quick|quick q)[,:]?\s+"
                        r"(?=(?:do|did|r u|are|is|what|whats|when|when's|where|how|which|any)\b))?"
                        r"(do|did|u |you|r u|are|is|what|when|where|how|which|any|got(?!\s*(?:it|u|you|cha|chu|em|them)\b)|"
                        r"wyd|wya|whats|when's)\b", re.I)


# A question lead INSIDE the closing sentence, after a clause break and no "?" — how the
# coach actually asks: "im assuming ur a berkeley student, what major and any part time job";
# "i get that ur sleep is all over the place, but on most nights roughly when do u sleep".
# Live 2026-10-27 (user 77): neither counted as a question, so the always-ask backstop glued
# "also, what u do (im assuming berkeley student — what major, any part time job)?" onto the
# first and "also, roughly when ur up and when u sleep?" onto the second — the user read each
# question twice. Only the LAST sentence is read this way (that is where the ask lives; a
# mid-reply statement must not become a "question" for the duplicate-topic guard), and a
# clause that reports what they TOLD us ("weights are off what u told me") is not an ask.
_Q_EMBED_RE = re.compile(
    r"(?:[,;:—–]|\b(?:but|so|and|also|anyway|alr|ok|okay))\s+(?:[\w'’]+\s+){0,5}?"
    r"(?:(?:what|when|where|which|how|who|whats|when's|wyd)\s+[\w'’]+"          # a wh-word + anything
    r"|(?:do|does|did|r|are|is|can|could|would|got)\s+(?:u|you|ur|your|it|that|there|any)"      # an aux + a pronoun
    # "…no legs in there at all tho, anything hurt that keeps u off them" (live 2026-10-28,
    # user 86) — not "anything works / is fine", which is an answer, not an ask
    r"|(?:anything|anyone|anybody)\s+(?!works\b|goes\b|is\b|was\b)[\w'’]+)\b",
    re.I)
_Q_REPORTED_RE = re.compile(r"\b(?:told|said|mentioned|gave|texted|sent|wrote|meant|means)\b", re.I)


def _is_question_sentence(p: str, *, last: bool = False) -> bool:
    """A '?', a question lead, an 'or' choice — or (closing sentence only) an embedded lead."""
    if "?" in p or _Q_LEAD_RE.match(p) or re.search(r"\bor\b", p):
        return True
    if last and getattr(config, "ONBOARDING_EMBEDDED_QUESTION_ENABLED", True):
        m = _Q_EMBED_RE.search(p)
        return bool(m) and not _Q_REPORTED_RE.search(p[m.start():])
    return False


def _question_part(text: str) -> str:
    """The question in a coach text: the sentences with a '?' or a question lead
    ("do u…", "what…", "u cooking or…"), plus a lead embedded in the closing sentence
    (see _Q_EMBED_RE); '' when it asks nothing. Pure."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+", text or "") if p.strip()]
    qs = [p for i, p in enumerate(parts) if _is_question_sentence(p, last=(i == len(parts) - 1))]
    return " ".join(qs)


# What a question is ABOUT, by intake field. Live 2026-10-10 (user 49): "u cooking most nights
# or mostly dining hall" (02:29:07) and "u cooking in ur room or hitting the dining hall most
# days" (02:29:32) are the same ask with 0.45-threshold text similarity below the bar — the
# topic, not the wording, is what must not repeat.
_QUESTION_TOPICS = {
    "cooking_situation": r"\b(cook(ing|s)?|dining hall|meal plan|food|eat(ing)? out|groceries)\b",
    "avg_steps": r"\b(steps?|step count|health app|how much (u|you) walk)\b",
    "activity_level": r"\b(walking|sitting|on (ur|your) feet|active|around campus|desk)\b",
    "wake_sleep": r"\b(sleep|wake|waking|bed|bedtime|up at|up til|schedule)\b",
    "injuries": r"\b(injur\w*|hurt|pain|bugging|work around|limitations?)\b",
    "split": r"\b(split|routine|ppl|push.?pull|upper.?lower|bro split|what (u|you) (hit|run)|which days|each day)\b",
    "workout_days_time": r"\b(days a week|how many days|what time|when (u|you) (train|lift|go))\b",
    "diet": r"\b(vegetarian|vegan|allerg\w*|restriction|halal|kosher|diet|(?:don'?t|dont|won'?t|wont|can'?t|cant) eat)\b",
    "existing_tools": r"\b(apps?|watch|fitbit|strava|garmin|track(ing)?|wearable)\b",
    "occupation": r"\b(student|major|work(?:ing)?(?! around)|job)\b",      # "work around (an injury)" is not a job
}
_QUESTION_TOPIC_RES = {k: re.compile(v, re.I) for k, v in _QUESTION_TOPICS.items()}


def question_topics(text: str) -> set[str]:
    """The intake fields a coach text's QUESTION part is about (empty when it asks nothing)."""
    q = _question_part(text)
    if not q:
        return set()
    return {k for k, rx in _QUESTION_TOPIC_RES.items() if rx.search(q)}


# The intake fields each question topic fills (what the turn's extractor stores) and the
# names _get_missing_fields reports them under.
_TOPIC_STORED_FIELDS = {
    "cooking_situation": ("cooking_situation",), "avg_steps": ("avg_steps",),
    "activity_level": ("activity_level",), "wake_sleep": ("wake_time", "sleep_time"),
    "injuries": ("injuries",), "split": ("current_split", "split_days"),
    "workout_days_time": ("workout_days", "workout_time"),
    "diet": ("diet", "restrictions", "food_dislikes"), "existing_tools": ("existing_tools",),
    "occupation": ("occupation",),
}
_TOPIC_MISSING_NAMES = {
    "cooking_situation": ("cooking_situation",), "avg_steps": ("avg_steps",),
    "activity_level": ("activity_level",), "wake_sleep": ("wake_sleep",), "injuries": ("injuries",),
    "split": ("current_split", "split_days"), "workout_days_time": ("workout_days", "workout_time"),
    "diet": ("diet",), "existing_tools": ("existing_tools",), "occupation": ("occupation",),
}


# ── never the same ask forever ────────────────────────────────────────────────
# Build simulation 2026-12-04: a student answered the step-count ask with "ill check steps
# later"; the coach's next 29 replies each had "also, roughly how many steps u get in a day?"
# glued on by the backstop, through "stop asking about steps", a pause and two STOPs. The
# backstop had no memory of what it had asked, and a step count could only stop being unknown
# by being a number.
_FIELD_TOPIC = {name: topic for topic, names in _TOPIC_MISSING_NAMES.items() for name in names}
_BARE_SENTINELS = ("[silent]", "[skip]")


def _setup_asks_so_far(user_id) -> list[tuple[str, str]]:
    """(message_type, body) of the coach's setup texts, oldest first. [] on any miss."""
    if not user_id:
        return []
    from models import get_session, Message
    session = get_session()
    try:
        rows = (session.query(Message.message_type, Message.body)
                .filter(Message.user_id == user_id, Message.direction == "out",
                        Message.message_type.in_(("onboarding", BIG_ASK_MESSAGE_TYPE)))
                .order_by(Message.id.desc()).limit(60).all())
        return [(t, b or "") for t, b in reversed(rows)]
    except Exception as e:  # noqa: BLE001 — counting asks must never break a turn
        logger.warning("ONBOARDING_ASK_COUNT_FAILED user=%s err=%s", user_id, e)
        return []
    finally:
        session.close()


_ASK_COUNT_RES = {"avg_steps": re.compile(r"\b(steps?|step count)\b", re.I),   # not "health app": a tools ask says that too
                  # the first text's own question counts as the first ask about their goal
                  "goal_talk": re.compile(r"a few months from now|want out of this|what (?:are|r) (?:you|u) going for", re.I)}


def asked_times(field, asks: list[tuple[str, str]], user=None) -> int:
    """How many of the coach's setup texts already asked for this field ((name, description), as
    _get_missing_fields lists it): by the topic of the text's question (the big ask lists its
    asks without question marks, so there the topic is looked for in the whole text), or by the
    backstop's own wording for it. Pure."""
    field = (field, field) if isinstance(field, str) else field
    field_name = field[0]
    rx = _ASK_COUNT_RES.get(field_name) or _QUESTION_TOPIC_RES.get(_FIELD_TOPIC.get(field_name, ""))
    plain = _plain(field, user).split(" (")[0].strip().lower()
    if plain == field_name:
        plain = ""                      # no wording of its own on file: the topic decides
    n = 0
    for mtype, body in asks:
        low = body.lower()
        if plain and plain in low:
            n += 1
        elif rx is not None and (rx.search(body) if mtype == BIG_ASK_MESSAGE_TYPE else rx.search(_question_part(body))):
            n += 1
    return n


def _steps_asked_enough(user) -> bool:
    """A step count is worth two asks. After that setup goes on without it: the calorie math
    reads how active they said they are. The extractor still reads for it (include_optional),
    so a number in the very next text is stored before setup closes."""
    if not getattr(config, "ONBOARDING_ASK_LIMIT_ENABLED", True):
        return False
    asks = _setup_asks_so_far(getattr(user, "id", None))
    return asked_times("avg_steps", asks, user) >= config.ONBOARDING_STEPS_OPTIONAL_AFTER_ASKS


# "Later" is an answer. Full gate 2026-12-05: "im at work rn can we do this later" … "bro im at work" … "later" got
# the goal question glued onto eight replies in a row.
# Said anywhere in the text, these put setup off.
_SAID_LATER_RE = re.compile(
    r"\b(?:can we (?:do|finish|continue) (?:this|it) (?:later|tomorrow|tmrw|another time|after)"
    r"|(?:do|finish) (?:this|it) (?:later|tomorrow|tmrw)"
    r"|i'?ll (?:text|hit|message|get back to) (?:you|u)?\s*(?:up\s*)?(?:later|when|after|tomorrow|tmrw|back)"
    r"|i'?ll text when|text (?:you|u) (?:later|when i)|talk later|maybe later|another time)\b", re.I)
# These only count when they are about all there is to the text: "not rn", "bro im at work", "later tonight prob".
# Inside a longer text they are part of an answer ("im at work as a barista", "no injuries, not now anyway").
_SAID_LATER_SHORT_RE = re.compile(
    r"^\W*(?:(?:bro|bruh|ok|okay|nah|no|sorry|ugh|yeah|ya|lol|omg|wait)\W+){0,2}"
    r"(?:not (?:right )?now|not rn|i'?m at work|at work rn|in class rn|i'?m in class|busy (?:rn|right now|atm)|later)\b", re.I)
_SAID_LATER_SHORT_WORDS = 5


def said_later(text: str) -> bool:
    """They put setup off: 'later', 'im at work', 'can we do this tomorrow'. Not 'i lift later in the day', not
    'ill check steps later' (that puts off one answer, not setup), and not an answer that happens to contain the
    words ('im at work as a barista 20 hrs a week', 'no injuries, not now anyway')."""
    t = (text or "").replace("’", "'").strip()
    if not t:
        return False
    if _SAID_LATER_RE.search(t):
        return True
    words = re.findall(r"[A-Za-z']+", t)
    return (len(words) <= _SAID_LATER_SHORT_WORDS and not re.search(r"\d", t)
            and bool(_SAID_LATER_SHORT_RE.search(t)))


DEFERRED_HOLDS_MIN = 120


def deferred_recently(user_id) -> bool:
    """One of their texts in the last DEFERRED_HOLDS_MIN minutes put setup off. A "later" holds for the rest of
    that conversation, not just the one reply. Fail-open (False)."""
    if not user_id:
        return False
    from models import get_session, Message
    session = get_session()
    try:
        since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=DEFERRED_HOLDS_MIN)
        rows = (session.query(Message.body).filter(Message.user_id == user_id, Message.direction == "in",
                                                   Message.created_at >= since)
                .order_by(Message.id.desc()).limit(12).all())
        return any(said_later(b or "") for (b,) in rows)
    except Exception as e:  # noqa: BLE001
        logger.warning("ONBOARDING_DEFERRED_CHECK_FAILED user=%s err=%s", user_id, e)
        return False
    finally:
        session.close()


# The coach's own reply agreeing to wait. "No rush on the scale" and "text me when you eat" are not that.
_REPLY_PUTS_OFF_RE = re.compile(
    r"\b(?:i'?ll (?:text|message|hit) (?:you|u)(?: up)?\b(?! (?:the|your|ur) | a (?:link|card|pic|picture|video|clip|copy)\b)"
    r"|text me when(?:ever)? (?:you'?re|ur|u'?re|you are) (?:off|free|ready|done|back|out|up)"
    r"|talk (?:later|then|soon)|no rush\s*(?:[.!,]|$)"
    r"|whenever (?:you'?re|ur|u'?re) (?:off|free|ready|done)|pick (?:it|this) (?:back )?up (?:later|then|when|after))", re.I | re.M)


def reply_puts_it_off(reply: str) -> bool:
    """The coach's own reply agrees to wait ("I'll text you after 11", "text me when you're off", "no rush.")."""
    return bool(_REPLY_PUTS_OFF_RE.search((reply or "").replace("’", "'")))


def next_ask_field(user_row, missing_after: list):
    """The field the backstop may ask for when a reply carries no question: the first one still
    unknown (sleep last, as before) that the coach has not already asked for ONBOARDING_ASK_LIMIT
    times. None when every unknown has had its asks: the reply goes as written."""
    pool = list(missing_after or [])
    if getattr(config, "ONBOARDING_ASK_LIMIT_ENABLED", True) and pool:
        asks = _setup_asks_so_far(getattr(user_row, "id", None))
        fresh = [f for f in pool if asked_times(f, asks, user_row) < config.ONBOARDING_ASK_LIMIT]
        if len(fresh) != len(pool):
            logger.info("ONBOARDING_ASK_LIMIT user=%s dropped=%s", getattr(user_row, "id", None),
                        [f[0] for f in pool if f not in fresh])
        pool = fresh
    if not pool:
        return None
    return next((f for f in pool if f[0] not in _BIG_ASK_NEVER), pool[0])


def unanswered_half_reask(reply: str, prev: str, stored: dict | None, missing_after) -> set[str]:
    """The topics `reply` asks that `prev` ALSO asked, which this turn left unanswered while
    it DID answer another of prev's topics — finishing the question, not repeating it.
    Live 2026-10-17 (user 40): "anything u don't eat, and anything that hurts?" in one
    bubble; the wrist answer came 86s later; the follow-up "and anything u don't eat?" was
    suppressed as a repeat and only a 👍 went out. Empty when the turn answered none of
    what was asked (user 49, 2026-10-10: a text 2s after the big ask answered nothing of
    it — that repeat stays a repeat) or when prev asked a single thing. Pure."""
    prev_topics = question_topics(prev)
    if len(prev_topics) < 2:
        return set()
    keys = {k for k, v in (stored or {}).items() if v not in (None, "", [], {})}
    answered = {t for t in prev_topics if any(f in keys for f in _TOPIC_STORED_FIELDS.get(t, ()))}
    if not answered:
        return set()
    still = {f[0] for f in (missing_after or [])}
    open_topics = {t for t in prev_topics - answered
                   if any(n in still for n in _TOPIC_MISSING_NAMES.get(t, ()))}
    return question_topics(reply) & open_topics


def followup_topics(reply: str, prev: str, incoming: str, missing_after) -> set[str]:
    """The topics `reply` shares with `prev` that their text TALKED about while leaving the
    field open — digging into what they said, not asking it again. Live 2026-10-28 (user 80):
    "what do u study, and any part time job" → "yeah early ass job" → "what's the job, and r u
    on ur feet the whole time" was dropped as a repeat and no question went out. A text that
    never touched the topic (user 49, 2026-10-10: "in my room studying…" after a food ask)
    keeps the repeat a repeat. Pure."""
    shared = question_topics(reply) & question_topics(prev)
    if not shared or not incoming:
        return set()
    still = {f[0] for f in (missing_after or [])}
    return {t for t in shared
            if _QUESTION_TOPIC_RES[t].search(incoming)
            and any(n in still for n in _TOPIC_MISSING_NAMES.get(t, ()))}


def moving_on_topics(reply: str, prev: str, missing_after) -> set[str]:
    """The NEW, still-open topics `reply` asks when every topic it shares with `prev` was
    answered this turn — the shared word is context ('working at the dining hall…'), the ask is
    the next field. Live 2026-10-28 (user 86): "what major and any part time job?" → "Civil
    engineering and dining hall job" (stored) → "…working at the dining hall, do u end up eating
    most of ur meals there too?" was dropped as an occupation repeat. Re-asking ONLY what was
    just answered has no new topic and stays a repeat. Pure."""
    asked = question_topics(reply)
    shared = asked & question_topics(prev)
    still = {f[0] for f in (missing_after or [])}

    def _open(t):
        return any(n in still for n in _TOPIC_MISSING_NAMES.get(t, ()))
    if not shared or any(_open(t) for t in shared):
        return set()
    return {t for t in asked - shared if _open(t)}


_SAME_WORDS_THRESHOLD = 0.8     # near-verbatim; the topic-blind check's 0.45 matches on filler words


def _same_ask_wording(reply: str, prev: str) -> bool:
    """The two QUESTION parts are near-verbatim — asking the same words again is a repeat
    whatever was answered."""
    from sms import _norm_body, _similarity
    a, b = _norm_body(_question_part(reply)), _norm_body(_question_part(prev))
    return bool(a and b) and _similarity(a, b) >= _SAME_WORDS_THRESHOLD


def is_duplicate_question(reply: str, prev: str, threshold: float | None = None, *, topics: bool = True) -> bool:
    """True when `reply` asks what `prev` already asked — the same TOPIC (intake field), or
    near enough in wording. A reply that asks nothing is never a duplicate question. Pure.
    topics=False (the goal-first conversation): only the same words again count. Its questions
    are not field asks: "walk me through a normal day … what u eat, when u move, when u crash"
    touches sleep and food by design, and was stripped after a date question whose lead-in said
    "usually sleep or food" (sim 2026-12-04), leaving "ok apr 30 it is." and nothing on the floor."""
    if not reply or not prev:
        return False
    from sms import _norm_body, _similarity
    thr = config.ONBOARDING_DUP_QUESTION_THRESHOLD if threshold is None else threshold
    a, b = _norm_body(_question_part(reply)), _norm_body(_question_part(prev))
    if not a or not b:
        return False
    shared = (question_topics(reply) & question_topics(prev)) if topics else set()
    if shared:
        logger.debug("ONBOARDING_DUP_QUESTION_TOPIC topics=%s", sorted(shared))
        return True
    # No shared intake topic: only the same WORDS again count. The 0.45 floor was tuned
    # for a pair that also shared a topic; on its own it matches filler ("how … u …").
    # Live 2026-11-20 12:20 PT, user 98 (Brandon): kickoff "how's ur day going" → 64s later
    # "ok an hour tonight is plenty… how long u been lifting" scored 0.49 → the only question
    # was stripped, a bare ack went out, setup parked (same shape as users 40/80/86/89).
    if threshold is None:
        thr = max(thr, _SAME_WORDS_THRESHOLD)
    score = _similarity(a, b)
    logger.debug("ONBOARDING_DUP_QUESTION_SCORE score=%.2f thr=%.2f a=%r b=%r", score, thr, a[:80], b[:80])
    return score >= thr


def strip_questions(text: str) -> str:
    """The coach text with its question sentences removed (the reaction stays); '' when
    the whole text was the question."""
    if "\n" in (text or "").strip():
        # A reply of several lines keeps its lines (a list the coach wrote is not a paragraph): each line is
        # checked on its own, and only a line that was nothing but the question goes.
        lines = (text or "").split("\n")
        last = max((i for i, l in enumerate(lines) if l.strip()), default=-1)
        out = []
        for i, line in enumerate(lines):
            if not line.strip():
                out.append("")
                continue
            kept = _strip_questions_line(line, last=(i == last))
            if kept:
                out.append(kept)
        return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()
    return _strip_questions_line(text or "", last=True)


def _strip_questions_line(text: str, *, last: bool) -> str:
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+", text or "") if p.strip()]
    keep = [p for i, p in enumerate(parts) if not _is_question_sentence(p, last=(last and i == len(parts) - 1))]
    # a trailing "so food —" style lead-in is part of the question
    keep = [p for p in keep if not re.match(r"^(so|and|anyway|also|oh and)\b[^.!?]{0,12}[—:-]\s*$", p, re.I)]
    return " ".join(keep).strip()


def _last_coach_message_age_s(user_id: int) -> float | None:
    """Seconds since the coach's most recent outbound (None when there is none)."""
    from models import get_session, Message
    session = get_session()
    try:
        row = (session.query(Message.created_at)
               .filter(Message.user_id == user_id, Message.direction == "out")
               .order_by(Message.created_at.desc(), Message.id.desc()).first())
        if not row or not row[0]:
            return None
        return (datetime.now(timezone.utc).replace(tzinfo=None) - row[0]).total_seconds()
    finally:
        session.close()


def _react_thumbs(user_id: int) -> None:
    try:
        from sms import react_to_latest_inbound
        react_to_latest_inbound(user_id, "like")
    except Exception as e:  # noqa: BLE001
        logger.info("ONBOARDING_REACT_SKIPPED user=%s err=%s", user_id, e)


_WANTS_WORKOUT = re.compile(
    r"\b(work ?out|card|plan|routine|program|exercises?|leg day|push day|pull day|arm day|chest day|"
    r"back day|lift(?:ing)?|train(?:ing)? (?:now|today|rn)|what should i do|at (?:the )?(?:rsf|gym))\b",
    re.IGNORECASE)


def _wants_workout(message: str) -> bool:
    return bool(_WANTS_WORKOUT.search(message or ""))


# A clear request for a workout NOW, stricter than _WANTS_WORKOUT (which fires on "i lift 4 days"
# and is only safe on the text being answered). This one is remembered across turns.
_WORKOUT_REQUEST = re.compile(
    r"\b(?:send|give|need|want|show)\b[^.?!\n]{0,24}\b(?:work ?out|card|routine)\b"
    r"|\b(?:can|could) (?:i|u|you) (?:get|have|send|give)\b[^.?!\n]{0,24}\b(?:work ?out|card|routine)\b"
    r"|\b(?:im|i'?m|i am) (?:at|in) (?:the )?(?:gym|rsf|rec ?cen)\b"
    r"|\b(?:at|in) (?:the )?(?:gym|rsf|rec ?cen)\b[^.?!\n]{0,16}\b(?:rn|now|right now)\b"
    r"|\bwhat (?:should|do) i do (?:today|rn|now|here|at the gym)\b", re.IGNORECASE)


def is_workout_request(message: str) -> bool:
    return bool(_WORKOUT_REQUEST.search(message or ""))


def workout_owed(user_id) -> bool:
    """They clearly asked for a workout in the last ONBOARDING_WORKOUT_ASK_WINDOW_MIN minutes
    and setup has not closed since (it cannot have: this is only read during setup). The ask
    is not forgotten because the next text answered the coach's question instead of repeating it."""
    if not user_id or not getattr(config, "ONBOARDING_WORKOUT_ASK_STICKS_ENABLED", True):
        return False
    from models import get_session, Message
    since = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=config.ONBOARDING_WORKOUT_ASK_WINDOW_MIN)
    session = get_session()
    try:
        rows = (session.query(Message.body)
                .filter(Message.user_id == user_id, Message.direction == "in", Message.created_at >= since)
                .order_by(Message.id.desc()).limit(20).all())
        return any(is_workout_request(b or "") for (b,) in rows)
    except Exception as e:  # noqa: BLE001 — never cost a turn
        logger.warning("ONBOARDING_WORKOUT_OWED_CHECK_FAILED user=%s err=%s", user_id, e)
        return False
    finally:
        session.close()


_STAT_FAMILIES = {"height_ft": ("height_ft", "height_cm"), "height_in": ("height_ft", "height_cm"),
                  "weight_lbs": ("weight_lbs", "weight_kg"), "workout_days": ("workout_days",),
                  "injuries": ("injuries",)}


def _stats_the_model_also_read(looked_like: dict, extracted: dict) -> dict:
    """The stats a short reply looked like it carried, kept only where the model read the same kind of fact in
    it. Used for the reply's shape (_is_bare_answer); nothing is stored from here."""
    out = {}
    for k, v in (looked_like or {}).items():
        if any((extracted or {}).get(f) not in (None, "") for f in _STAT_FAMILIES.get(k, (k,))):
            out[k] = v
    return out


def _is_bare_answer(message: str, code_found: dict) -> bool:
    """A short stats-only reply ("168cm and 50kg", "no injuries") at the moment onboarding
    closes needs no reaction bubble — the summary is the reply. Only CODE-parsed stats
    count: a sentence the extractor read ("I don't eat mushrooms…") still gets the friend."""
    m = (message or "").strip()
    return bool(code_found) and "?" not in m and len(m) <= 48


def _build_card_ask(user, incoming_message: str, system_prompt: str, card_missing: list) -> str:
    """They asked for a workout before the card-critical basics are in: react, be honest
    that the card comes once they're in, and ask for exactly those in one breath.
    The ONE time a list is right that isn't _intake_mode's call."""
    items = ", ".join(f[1].split(" — ")[0] for f in card_missing)
    instruction = (
        f"{user.name} just texted you: \"{incoming_message}\"\n\n"
        f"They want their workout. You can't send it yet — code sends their first card the "
        f"moment these are in: {items}. Reply as the friend in one message: react to what they "
        f"said, say the card's coming once u have those (your words), and ask for them in one "
        f"breath — only these, nothing already known. Never say a card is loading, glitching, "
        f"should pop up, or already went. Never write a workout out as text. 2-3 sentences, "
        f"no greeting. {_NOT_DONE_LINE}"
    )
    return _generate(system_prompt, instruction, user_id=user.id)


def _build_completion_reaction(user, incoming_message: str, system_prompt: str, *, early: bool,
                               assumption_note: str | None = None) -> str:
    """The friend's bubble right before the code summary closes onboarding: react to /
    answer what they said, no question, no numbers (the summary has the numbers).
    assumption_note — the last answer was a vague sleep answer and code pinned a guess:
    the bubble says the guess (live 2026-10-09 tier-2: without it the model asked
    "cooked how" one more time, right before the summary that already had the guess)."""
    instruction = (
        f"{user.name} just texted you: \"{incoming_message}\"\n\n"
        f"Reply as the friend in ONE short bubble, 1-2 sentences: react to the specific thing "
        f"they said, or answer their question, fully. "
        + (f"{assumption_note} That clause IS the bubble — the summary right after repeats the "
           f"guess, so nothing to ask. " if assumption_note else "")
        + f"Code is about to send their numbers right after your bubble"
        + (", then their first workout card (they asked for it — say it's coming, one clause)" if early else "")
        + ". So: no question, no numbers besides a stated guess, no summary, no 'locked in'. No greeting. "
        "Output the bubble text only — no notes to yourself, no restating these instructions, no draft."
    )
    text = _generate(system_prompt, instruction, user_id=user.id)
    # ONE bubble. Live 2026-10-09 (tier-2): the model sent a note to itself as a first
    # bubble ("…night owl schedule. React, no question.") and the real line second.
    parts = [p.strip() for p in re.split(r"\n\s*---\s*\n|\n\s*\n", text or "") if p.strip()]
    if len(parts) > 1:
        logger.info("ONBOARDING_COMPLETION_MULTI_BUBBLE user=%s kept_last dropped=%r", user.id, parts[:-1])
        text = parts[-1]
    return text


def send_onboarding_hook(user_id: int, *, reason: str = "signup") -> bool:
    """Send the hook (first coaching text) NOW, synchronously, and move the user to
    step 1. Idempotent: a user already past step 0 gets nothing. Registers them
    with Photon first (flag-gated, idempotent) so the hook can go blue; on the
    shared-pool consent gate send_sms falls over to SMS with the opt-in link.
    Returns True when a hook went out."""
    from models import get_session, User as UserModel
    session = get_session()
    try:
        user = session.get(UserModel, user_id)
        if not user:
            return False
        if (user.onboarding_step or 0) >= 1:
            return False
        name, goal, phone = user.name, user.goal, user.phone
    finally:
        session.close()

    try:
        import photon
        photon.provision_user(user_id)
    except Exception as e:  # never block onboarding on Photon
        logger.warning(f"PHOTON_PROVISION_SKIPPED user={user_id} err={e}")

    inviter = None
    try:
        # A friend's invite brought them in (invites.py): the first text says so, first name only.
        import invites
        inviter = invites.inviter_first_name(user)
    except Exception as e:  # noqa: BLE001 — today's first text stands
        logger.warning("INVITE_HOOK_NAME_FAILED user=%s err=%s", user_id, e)

    hook = HOOK_TEMPLATES[0]
    template = (HOOK_ACTIVATED_TEXT if reason == "waitlist_activate"
                else HOOK_INVITED_TEXT if inviter else hook["text"])
    text = template.format(name=name, goal_label=_goal_label(goal), inviter=inviter or "")
    hook_id = hook["id"]
    hello = None
    try:
        # The goal-first conversation (goal_first.py) opens with a hello, then what they are going for.
        import goal_first
        if goal_first.enabled_for(user):
            hello, text = goal_first.hook_texts(user, _goal_label(goal) if goal else None, inviter=inviter)
            hook_id = "hook_goal"
    except Exception as e:  # noqa: BLE001 — today's first text stands
        logger.warning("GOAL_FIRST_HOOK_FAILED user=%s err=%s", user_id, e)
    if hello:
        send_sms(phone, hello, user_id=user_id, message_type=goal_first.HELLO_TYPE)
    send_sms(phone, text, user_id=user_id, message_type="onboarding")

    session = get_session()
    try:
        user = session.get(UserModel, user_id)
        if user:
            user.onboarding_step = 1
            user.onboarding_hook_template = hook_id
            session.commit()
    finally:
        session.close()
    logger.info("ONBOARDING_HOOK_SENT user=%s template=%s reason=%s%s", user_id, hook_id, reason,
                " invited=True" if inviter else "")
    return True


def start_onboarding(user, reason: str = "start_onboarding"):
    """
    Entry point — called from app.py after signup, /activate-sms, admin activation.
    Sends the hook in a background thread (send_onboarding_hook does the work).
    """
    def _run():
        try:
            send_onboarding_hook(user.id, reason=reason)
        except Exception as e:
            logger.error(f"Onboarding start failed for {user.name}: {e}")

    threading.Thread(target=_run, daemon=True).start()


# Waitlist (2026-09-19): the one line a pending user gets when they text the line —
# the "hey cued" opt-in tap from the site, or a curious SMS. Code-owned, sent once
# from _process_inbound; the model never sees a waitlist user.
WAITLIST_HOLD_TEXT = "Hey {name} — you're on the list. I'll text you right here the second your spot opens."


def waitlist_hold_text(name: str | None) -> str:
    first = (name or "").strip().split(" ")[0]
    return WAITLIST_HOLD_TEXT.format(name=first) if first else WAITLIST_HOLD_TEXT.replace("Hey {name} — ", "Hey — ")


def awaiting_channel_choice(user) -> bool:
    """A user whose hook was DEFERRED at signup: provisioned (has a link), asked
    for iMessage, no hook yet, and nothing sent or received on any channel.
    Never a pending waitlister: their first text is held, not hooked."""
    from models import get_session, Message
    if user.waitlist_status == "pending":
        return False
    if (user.onboarding_step or 0) >= 1 or not user.photon_user_id:
        return False
    if (user.preferred_channel or "sms") != "imessage":
        return False
    session = get_session()
    try:
        return session.query(Message.id).filter(Message.user_id == user.id,
                                                 Message.direction == "out").first() is None
    finally:
        session.close()


def send_fallback_hooks() -> int:
    """Scheduler job: users who signed up with a link but neither texted the line
    nor tapped "no iPhone" within ONBOARDING_HOOK_FALLBACK_MINUTES get the hook by
    SMS (send_sms hits the consent gate → falls over with the opt-in link). Each
    user is picked up once: after this their outbound rows exist."""
    from models import get_session, User as UserModel, Message
    cutoff = (datetime.now(timezone.utc).replace(tzinfo=None)
              - timedelta(minutes=config.ONBOARDING_HOOK_FALLBACK_MINUTES))
    session = get_session()
    try:
        has_out = (session.query(Message.id)
                   .filter(Message.user_id == UserModel.id, Message.direction == "out").exists())
        ids = [u.id for u in (session.query(UserModel)
                              .filter(UserModel.onboarding_step == 0,
                                      UserModel.waitlist_status.is_(None),  # never a pending waitlister
                                      UserModel.photon_user_id.isnot(None),
                                      UserModel.preferred_channel == "imessage",
                                      UserModel.created_at < cutoff,
                                      ~has_out)
                              .all())]
    finally:
        session.close()
    sent = 0
    for uid in ids:
        try:
            if send_onboarding_hook(uid, reason="fallback_no_choice"):
                sent += 1
                logger.info("ONBOARDING_HOOK_FALLBACK user=%s — no channel choice in %s min, hook by SMS with the link",
                            uid, config.ONBOARDING_HOOK_FALLBACK_MINUTES)
        except Exception as e:  # noqa: BLE001 — one bad user must not stop the sweep
            logger.error("ONBOARDING_HOOK_FALLBACK_FAILED user=%s err=%s", uid, e)
    return sent


def _maybe_auto_fill_no_training(user, message: str) -> None:
    """
    If the user's message contains clear no-training signals, write
    current_split = 'none' immediately so we skip the question.
    Only fires when current_split is still NULL.
    """
    import re as _re
    no_training_patterns = [
        r"\bi (don'?t|do not|never|haven'?t) (work out|workout|go to the gym|train|exercise|lift|lift weights)\b",
        r"\bi'?ve never (been to|gone to|stepped in) (a |the )?gym\b",
        r"\bi'?m not (currently |really )?(training|working out|lifting)\b",
        r"\bi don'?t have (a |any )?(routine|program|split|workout plan)\b",
        r"\bi need (you to build|a routine|a program|one built)\b",
        r"\bbuild me (a |one|a routine|a program)\b",
        r"\bi'?m (starting fresh|starting from scratch|brand new to (the gym|lifting|working out))\b",
    ]
    msg_lower = message.lower()
    for pattern in no_training_patterns:
        if _re.search(pattern, msg_lower):
            from models import get_session, User as UserModel
            session = get_session()
            try:
                user_row = session.get(UserModel, user.id)
                if user_row and user_row.current_split is None:
                    user_row.current_split = "none"
                    session.commit()
                    user.current_split = "none"
                    logger.info(f"Auto-filled current_split=none for {user_row.name} (no-training signal detected)")
            except Exception as e:
                logger.error(f"Failed to auto-fill current_split for user {user.id}: {e}")
            finally:
                session.close()
            break


class Absorbed:
    """What a setup turn stored BEFORE any reply was written (absorb_turn): the refreshed
    user row, what code parsed, what the extractor read, the code-pinned sleep clause (if
    a vague sleep answer just landed), the coach's previous message, and what's still
    unknown after this turn. Shared by the intake agent and the loop path (intake.py)."""

    def __init__(self, user_row, code_found: dict, extracted: dict, assumption_note: str | None,
                 prev_coach: str | None, missing_after: list, incoming_message: str = ""):
        self.user_row = user_row
        self.incoming_message = incoming_message or ""
        self.code_found = code_found
        self.extracted = extracted
        self.assumption_note = assumption_note
        self.prev_coach = prev_coach
        self.missing_after = missing_after

    @property
    def stored_this_turn(self) -> dict:
        return {**(self.extracted or {}), **(self.code_found or {})}


def absorb_turn(user, incoming_message: str, *, capture_reminder: bool = True):
    """Everything a setup turn does to the profile BEFORE a reply exists — the same for the
    intake agent (handle_onboarding_reply) and for the loop path (intake.py), so moving the
    reply into the loop changes nothing about what gets stored: first_reply_at, the
    no-training auto-fill, stats parsed in code, the extractor, the vague-sleep estimate,
    injuries from memory, a bare major, a pasted routine, a day list, stated lifts, an
    explicit reminder (capture_reminder=False when the replying agent has set_reminder
    itself), and the step 1 → 2 advance. Returns Absorbed, or None when the row is gone."""
    from models import get_session, User as UserModel

    session = get_session()
    try:
        user_row = session.get(UserModel, user.id)
        if not user_row:
            return None
    finally:
        session.close()

    # Record time-to-first-reply for A/B analysis
    if not user_row.first_reply_at:
        session = get_session()
        try:
            user_row = session.get(UserModel, user.id)
            if user_row and not user_row.first_reply_at:
                user_row.first_reply_at = datetime.now(timezone.utc)
                session.commit()
        finally:
            session.close()
        # Re-fetch
        session = get_session()
        try:
            user_row = session.get(UserModel, user.id)
        finally:
            session.close()

    # Auto-fill current_split="none" if user explicitly indicated no training
    if user_row.current_split is None:
        _maybe_auto_fill_no_training(user_row, incoming_message)
        session = get_session()
        try:
            user_row = session.get(UserModel, user.id)
        finally:
            session.close()

    # What a message MEANS is the model's to read, with the coach's previous message beside it (not a "last asked
    # field": the question is woven, not scheduled) so a bare number or yes/no maps to what was asked. Code's
    # patterns (parse_stats) used to run first, store what they matched and beat the model. A pattern cannot tell
    # whose number it is: live 2026-12-09 (user 120), "What if my homie does 80lbs dumbbells incline" replaced the
    # 170 lb he gave on the sign-up form with 80, and his targets were worked out for an 80 lb man. The same
    # patterns would take "sick for 3 days" as training days. Now the patterns store nothing. They only say
    # whether a short reply looked like bare stats (the reply's shape), and they stand in when the model cannot
    # be reached, where they fill what is still EMPTY and never replace a fact on file.
    # Units are still code's: the model gives cm / kg as it heard them and _store_extracted_data converts.
    looked_like = parse_stats(incoming_message)
    prev_coach = _last_coach_message(user_row.id)
    try:
        extracted = _extract_data_from_message(incoming_message, user_row, last_coach_message=prev_coach, strict=True)
        code_found = _stats_the_model_also_read(looked_like, extracted)
    except Exception:  # noqa: BLE001 — logged in the extractor
        extracted = {}
        code_found = {k: v for k, v in looked_like.items() if getattr(user_row, k, None) in (None, "")}
        if code_found:
            _store_extracted_data(user_row.id, code_found)
            logger.info("ONBOARDING_STATS_IN_CODE user=%s found=%s reason=model_unreachable", user_row.id, sorted(code_found))
            session = get_session()
            try:
                user_row = session.get(UserModel, user.id)
            finally:
                session.close()
    # A VAGUE sleep answer ("I sleep late and wake up late") is code's to pin — as an
    # ESTIMATE (sleep_estimated=True, the summary says "my guess"). Live 2026-10-11 19:08
    # (user 50): the extractor turned that sentence into wake 12:00 / sleep 02:00 as fact,
    # the reply said "ima guess", and the summary would have read "up at 12 down by 2".
    # A wake time that varies ("7 or 3pm depending on how late I stayed up") is kept as a range, so the coach
    # can reason about when to text instead of trusting one morning time (wake_varies.py).
    try:
        import wake_varies
        if wake_varies.note(user_row.id, incoming_message):
            extracted["wake_time"] = wake_varies.parse(incoming_message)["early"]
    except Exception as e:  # noqa: BLE001 — never cost a setup turn
        logger.warning("ONBOARDING_WAKE_VARIES_FAILED user=%s err=%s", user_row.id, e)
    sleep_kind = None
    if config.ONBOARDING_SLEEP_ESTIMATE_ENABLED and not (user_row.wake_time or user_row.sleep_time):
        sleep_text = incoming_message
        if getattr(config, "ONBOARDING_BURST_SCAN_ENABLED", True):
            burst = _unanswered_burst(user_row.id)
            if burst and burst != incoming_message:
                sleep_text = burst               # the held texts of a burst count too
        sleep_kind = classify_sleep_answer(sleep_text, prev_coach)
        if sleep_kind and any(extracted.get(k) for k in _SLEEP_FIELDS):
            logger.info("ONBOARDING_SLEEP_MODEL_GUESS_DROPPED user=%s kind=%s extracted=%s", user_row.id, sleep_kind,
                        {k: extracted.get(k) for k in _SLEEP_FIELDS if extracted.get(k)})
            for k in _SLEEP_FIELDS:
                extracted.pop(k, None)
    # "I already told you (about the knees)" when injuries is the open field: the answer is
    # the joint work-around they gave earlier, already in memory (live 2026-10-11 19:07).
    if (getattr(config, "ONBOARDING_INJURIES_FROM_MEMORY_ENABLED", True) and not user_row.injuries
            and not extracted.get("injuries") and _ALREADY_TOLD_RE.search(incoming_message or "")):
        from_mem = _injuries_from_memory(user_row)
        if from_mem:
            extracted["injuries"] = from_mem
            logger.info("ONBOARDING_INJURIES_FROM_MEMORY user=%s value=%r", user_row.id, from_mem[:80])
    # A bare major answering the major question IS their occupation (live 2026-10-13, user
    # 51: "Cs" → nothing stored → "what u do" was coming again).
    if (not user_row.occupation and not extracted.get("occupation") and prev_coach
            and re.search(r"\bmajor\b", prev_coach, re.I)):
        bare = (incoming_message or "").strip().strip(".!")
        if bare and len(bare.split()) <= 3 and not re.search(r"\d|\?", bare) and not _ALREADY_TOLD_RE.search(bare):
            extracted["occupation"] = f"{bare.lower()} student"
            logger.info("ONBOARDING_MAJOR_AS_OCCUPATION user=%s value=%r", user_row.id, extracted["occupation"])
    # "Most days" / "depending on the day" is not seven days (TARGETS_FIT_PERSON_ENABLED): four are assumed, the
    # summary says so and asks which days. Named days or a count later replace the guess.
    try:
        import macro_calculator as _mc
        if _mc.fit_person():
            on_file = (user_row.workout_days or "").strip()
            open_to_a_guess = not on_file or training_days_estimated(user_row)
            if open_to_a_guess and (vague_training_days(incoming_message)
                                    or invented_every_day(extracted.get("workout_days"), incoming_message)):
                extracted["workout_days"] = str(TRAINING_DAYS_ASSUMED)
                _note_training_days(user_row.id, assumed=True, words=incoming_message)
                logger.info("ONBOARDING_TRAINING_DAYS_ASSUMED user=%s days=%s", user_row.id, TRAINING_DAYS_ASSUMED)
            elif (extracted.get("workout_days") or (code_found or {}).get("workout_days")) and training_days_estimated(user_row):
                _note_training_days(user_row.id, assumed=False)      # they named days or gave a count: no longer a guess
    except Exception as e:  # noqa: BLE001 — never cost a setup turn
        logger.warning("ONBOARDING_TRAINING_DAYS_FAILED user=%s err=%s", user_row.id, e)
    non_null = {k: v for k, v in extracted.items() if v is not None}
    if non_null:
        _store_extracted_data(user_row.id, extracted)
        session = get_session()
        try:
            user_row = session.get(UserModel, user.id)
        finally:
            session.close()

    # A vague sleep answer is final: pin an estimate, say it, never ask again.
    assumption_note = None
    if (config.ONBOARDING_SLEEP_ESTIMATE_ENABLED and not (user_row.wake_time or user_row.sleep_time)):
        kind = sleep_kind
        if kind:
            pinned = pin_sleep_estimate(user_row.id, kind)
            if pinned:
                assumption_note = _assumption_note(*pinned)
                session = get_session()
                try:
                    user_row = session.get(UserModel, user.id)
                finally:
                    session.close()

    # A pasted routine (several "3x10" lines) becomes their own card templates — the
    # extractor only keeps "ppl"; the exercises would be lost once history scrolls.
    try:
        from workouts.routine import looks_like_routine, save_routine
        if looks_like_routine(incoming_message):
            r = save_routine(user_row.id, incoming_message, source="onboarding")
            logger.info("ROUTINE_ONBOARDING user=%s result=%s", user_row.id, r)
            session = get_session()
            try:
                user_row = session.get(UserModel, user.id)
            finally:
                session.close()
    except Exception as e:  # noqa: BLE001 — never block the reply on it
        logger.warning("ROUTINE_ONBOARDING_FAILED user=%s err=%s", user_row.id, e)

    # A message that IS a day list ("chest and biceps, back and triceps, legs and
    # shoulders") is their split whether or not the extractor caught it. Live
    # 2026-09-22 (user 43): this exact message survived only as "bro_split" → the
    # card fell to full_body. Code parses; nothing is guessed from partial matches.
    try:
        if not (user_row.split_days or []):
            from workouts.routine import maybe_capture_split_days
            r = maybe_capture_split_days(user_row.id, incoming_message, source="onboarding")
            if r:
                logger.info("SPLIT_DAYS_ONBOARDING user=%s result=%s", user_row.id, r)
                session = get_session()
                try:
                    user_row = session.get(UserModel, user.id)
                finally:
                    session.close()
    except Exception as e:  # noqa: BLE001 — never block the reply on it
        logger.warning("SPLIT_DAYS_ONBOARDING_FAILED user=%s err=%s", user_row.id, e)

    # A stated lift ("i bench 135", "squat 185 for 5") is the first card's calibration.
    # Onboarding has no tools, so code catches the stating forms (never goals).
    try:
        from workouts.calibrate import maybe_capture_stated_anchors
        r = maybe_capture_stated_anchors(user_row.id, incoming_message, source="onboarding")
        if r and r.get("saved"):
            logger.info("LIFT_ANCHORS_ONBOARDING user=%s saved=%s", user_row.id, r["saved"])
    except Exception as e:  # noqa: BLE001 — never block the reply on it
        logger.warning("LIFT_ANCHORS_ONBOARDING_FAILED user=%s err=%s", user_row.id, e)

    # An explicit "remind me / ping me" is a promise: onboarding has no tools, so a
    # small extraction sets (or corrects) the reminder in code and the prompt shows it.
    # (The loop path has set_reminder itself — it passes capture_reminder=False.)
    if capture_reminder:
        try:
            from reminders import maybe_capture_onboarding_reminder
            maybe_capture_onboarding_reminder(user_row.id, incoming_message, _conversation_so_far(user_row.id))
        except Exception as e:  # noqa: BLE001 — never block the reply on it
            logger.warning("REMINDER_ONBOARDING_CAPTURE_FAILED user=%s err=%s", user_row.id, e)

    missing_after = _get_missing_fields(user_row)

    # ── First reply to the hook: they're in conversation mode now → step 2 ──
    if (user_row.onboarding_step or 0) == 1:
        session = get_session()
        try:
            u = session.get(UserModel, user.id)
            if u:
                u.onboarding_step = 2
                session.commit()
        finally:
            session.close()

    return Absorbed(user_row, code_found, extracted, assumption_note, prev_coach, missing_after,
                    incoming_message=incoming_message)


def _goal_first(user) -> bool:
    try:
        import goal_first
        return goal_first.enabled_for(user)
    except Exception:  # noqa: BLE001
        return False


def close_state(missing_after: list, incoming_message: str, user_id=None, *, strict: bool = False) -> tuple[bool, list, bool]:
    """(wants_workout, card_missing, early): they asked for the workout (in this text, or
    clearly in the last half hour: workout_owed); which card-critical basics are still
    unknown; and whether setup can close NOW because they want the card and the
    card-critical basics are in (the rest is learned later)."""
    # strict (the goal-first conversation): only a clear request counts. The loose check fires on
    # "i wanna look like i lift", which is someone stating their goal, not asking for a workout.
    wants_workout = is_workout_request(incoming_message) if strict else _wants_workout(incoming_message)
    if not wants_workout and missing_after and workout_owed(user_id):
        wants_workout = True
        logger.info("ONBOARDING_WORKOUT_STILL_OWED user=%s", user_id)
    card_missing = [f for f in missing_after if f[0] in CARD_CRITICAL]
    early = bool(missing_after) and wants_workout and not card_missing
    return wants_workout, card_missing, early


def maybe_complete(absorbed: "Absorbed", incoming_message: str, *, system_prompt: str | None = None,
                   continuation: bool = False) -> bool:
    """Done — or they want the workout and the card-critical basics are in — → the friend's
    reaction bubble, then the code summary + completion in the SAME turn (founder,
    2026-10-01: no "sound right?" round trip). Returns True when onboarding closed on this
    turn, False when setup continues (the caller writes the reply)."""
    user_row = absorbed.user_row
    missing_after = absorbed.missing_after
    wants_workout, _card_missing, early = close_state(missing_after, incoming_message, user_row.id,
                                                      strict=_goal_first(user_row))
    if missing_after and not early:
        return False
    if system_prompt is None:
        system_prompt = _build_system_prompt(user_row)
    prev_coach = absorbed.prev_coach
    assumption_note = absorbed.assumption_note
    # A continuation turn (the text landed while the previous reply was going out)
    # that completes onboarding: the previous reply was the reaction — a second
    # bubble restates it (live 2026-10-10: "yeah cs sleep is always cooked lol. ima
    # just peg u at…" twice, 13s apart, with different numbers). Summary only.
    quiet = bool(continuation and prev_coach and getattr(config, "ONBOARDING_BURST_SCAN_ENABLED", True))
    reaction = None
    if quiet:
        logger.info("ONBOARDING_CONTINUATION_COMPLETION user=%s reaction=skipped prev=%r",
                    user_row.id, (prev_coach or "")[:80])
    if not quiet and (not _is_bare_answer(incoming_message, absorbed.code_found) or wants_workout):
        try:
            text = _build_completion_reaction(user_row, incoming_message, system_prompt, early=early,
                                              assumption_note=assumption_note)
        except Exception as e:  # noqa: BLE001 — the summary still goes out
            logger.warning("ONBOARDING_COMPLETION_REACTION_FAILED user=%s err=%s", user_row.id, e)
            text = ""
        if text and text.strip() and assumption_note and getattr(config, "ONBOARDING_SLEEP_CLAUSE_IN_CODE_ENABLED", True):
            text = _reconcile_sleep_guess(user_row, text)
        import week_one
        if text and text.strip() and week_one.enabled_for(user_row):
            reaction = text.strip()          # rides in the close's first bubble (two bubbles, not three)
        elif text and text.strip():
            send_sms(user_row.phone, text, user_id=user_row.id, message_type="onboarding", as_written=True)
    if early:
        logger.info("ONBOARDING_EARLY_EXIT user=%s wants_workout=True learned_later=%s",
                    user_row.id, [f[0] for f in missing_after])
        if any(f[0] == "goal_talk" for f in missing_after):
            try:
                import goal_invite
                goal_invite.carry_from_setup(user_row.id, prev_coach, incoming_message)
            except Exception as e:  # noqa: BLE001 — never cost them the workout they asked for
                logger.warning("GOAL_CARRY_FAILED user=%s err=%s", user_row.id, e)
    return _complete_onboarding(user_row, incoming_message, early=early, reaction=reaction)


def shape_reply(absorbed: "Absorbed", text: str, *, mode: str, privacy: bool = False) -> tuple[str | None, str]:
    """The code-owned guards every NON-continuation setup reply passes, whichever agent
    wrote it: the half-answered re-ask / follow-up / moving-on exemptions, the repeat-
    question suppression inside the window, the code-pinned sleep clause, and the always-
    ask backstop. Returns (text, action): ("…", "send") — the reply to send; ("…", "kept")
    — the question was a repeat and only the reaction survives (no ONBOARDING_REPLY line);
    (None, "thumbs") — nothing worth a bubble, react 👍 instead."""
    user_row = absorbed.user_row
    prev_coach = absorbed.prev_coach
    missing_after = absorbed.missing_after
    assumption_note = absorbed.assumption_note
    stored = absorbed.stored_this_turn
    # A bare sentinel is the model saying "no text": a reaction, never a bubble, and never a
    # bubble with a question glued on ("[silent] also, roughly how many steps…", sim 2026-12-04).
    if (getattr(config, "ONBOARDING_ASK_LIMIT_ENABLED", True)
            and (text or "").strip().lower() in _BARE_SENTINELS):
        logger.info("ONBOARDING_SENTINEL_REACTED user=%s", user_row.id)
        return None, "thumbs"
    # Repeat-question guard for NORMAL turns too: a text that landed seconds after the coach's
    # question (not folded as a continuation) must not get that question again. Live
    # 2026-10-10 02:29 (user 49): the big ask asked food; 25s later a friend reply asked food
    # again. Keep the reaction, drop the question; nothing left → 👍.
    reask = set()
    if (mode != "big_ask" and prev_coach and text
            and getattr(config, "ONBOARDING_HALF_ANSWERED_REASK_ENABLED", True)):
        reask = unanswered_half_reask(text, prev_coach, stored, missing_after)
        shared = question_topics(text) & question_topics(prev_coach)
        if shared and shared <= reask:
            logger.info("ONBOARDING_HALF_ANSWERED_REASK user=%s topics=%s", user_row.id, sorted(shared))
            reask = shared
        else:
            reask = set()
    if (not reask and mode != "big_ask" and prev_coach and text
            and getattr(config, "ONBOARDING_FOLLOWUP_NOT_REPEAT_ENABLED", True)):
        shared = question_topics(text) & question_topics(prev_coach)
        if shared and shared <= followup_topics(text, prev_coach, absorbed.incoming_message, missing_after):
            logger.info("ONBOARDING_FOLLOWUP_NOT_REPEAT user=%s topics=%s", user_row.id, sorted(shared))
            reask = shared
        elif shared and (moved := moving_on_topics(text, prev_coach, missing_after)):
            logger.info("ONBOARDING_MOVING_ON user=%s shared=%s new=%s", user_row.id, sorted(shared), sorted(moved))
            reask = shared
        elif (stored_now := sorted(k for k, v in stored.items()
                                   if v not in (None, "", [], {}))) and not _same_ask_wording(text, prev_coach):
            # Their text ANSWERED something (stored this turn) — they're replying, not mid-burst;
            # only the same words again is a repeat (live 2026-10-28, user 89: "A lot. Especially
            # going from the dorm to campus" → "u know roughly how many steps u get a day?" scored
            # 0.46 against "how much do u walk around on a normal day" and was dropped).
            logger.info("ONBOARDING_ANSWERED_FOLLOWUP user=%s topics=%s stored=%s", user_row.id, sorted(shared), stored_now)
            reask = shared or {"answered_this_turn"}
    if (mode != "big_ask" and prev_coach and text and not reask
            and is_duplicate_question(text, prev_coach, topics=not _goal_first(user_row))):
        age = _last_coach_message_age_s(user_row.id)
        if age is not None and age <= config.ONBOARDING_DUP_QUESTION_WINDOW_S:
            kept = strip_questions(text)
            logger.info("ONBOARDING_REPEAT_QUESTION_SUPPRESSED user=%s age_s=%d kept=%r dropped=%r",
                        user_row.id, age, kept[:80], text[:120])
            return (kept, "kept") if kept else (None, "thumbs")
    # Backstop (founder, 2026-10-13: "cs, so ur basically living in soda." — no question, the
    # whole thing on the user): while fields are unknown, a reply must carry a question. The
    # model's reply had none → append the plain ask for the next field.
    if assumption_note and text and getattr(config, "ONBOARDING_SLEEP_CLAUSE_IN_CODE_ENABLED", True):
        text = _reconcile_sleep_guess(user_row, text)
    if (getattr(config, "ONBOARDING_ALWAYS_ASK_ENABLED", True) and text and missing_after
            and mode != "big_ask" and not privacy and not _question_part(text)
            and not said_later(absorbed.incoming_message) and not reply_puts_it_off(text)
            and not deferred_recently(user_row.id)):
        field = next_ask_field(user_row, missing_after)
        if field is not None:
            # The ask opens a sentence of its own unless the reply runs straight into it ("nice 💪 also, …").
            opens = "\n" in text.strip() or text.rstrip()[-1:] in ".!?…"
            appended = f"{'Also' if opens else 'also'}, {_plain(field, user_row)}?"
            logger.info("ONBOARDING_QUESTION_APPENDED user=%s field=%s reply=%r", user_row.id, field[0], text[:80])
            # Under a reply of several lines the ask is its own line, not the tail of the last one.
            text = f"{text.rstrip()}\n\n{appended}" if "\n" in text.strip() else f"{text.rstrip()} {appended}"
    return text, "send"


def handle_onboarding_reply(user, incoming_message: str, *, continuation: bool = False) -> bool:
    """
    Called from webhook on every message while onboarding_step < 3 (the intake agent;
    intake.py is the same turn with the reply written by the agent loop instead).

    Flow:
      step 1 — hook sent. First reply: record first_reply_at, extract data, reply as
               the friend (one woven question at most), advance to step 2.
      step 2 — getting to know them. Stats parsed in code, then the extractor; reply
               as the friend. Nothing still unknown — or they ask for a workout with
               the card-critical basics in — → the summary + completion in the same
               message, then the first card.
      step 3 — complete (set by _complete_onboarding).

    continuation — the text landed while the previous reply was still going out (or
    seconds after): more of the same thought. Data is stored as usual; the reply is
    the continuation mode of the friend reply (may be nothing + a 👍), and a reply
    whose question repeats the one just sent is suppressed.

    Returns True if onboarding is now complete.
    """
    continuation = bool(continuation and config.ONBOARDING_CONTINUATION_FOLD_ENABLED)
    absorbed = absorb_turn(user, incoming_message)
    if absorbed is None:
        return False
    user_row = absorbed.user_row
    prev_coach = absorbed.prev_coach
    assumption_note = absorbed.assumption_note
    missing_after = absorbed.missing_after
    system_prompt = _build_system_prompt(user_row)

    # ── Done — or they want the workout and the card-critical basics are in ──
    if maybe_complete(absorbed, incoming_message, system_prompt=system_prompt, continuation=continuation):
        return True

    # ── They want the workout but the card can't be built yet → ask for exactly that ──
    wants_workout, card_missing, _early = close_state(missing_after, incoming_message, user_row.id,
                                                      strict=_goal_first(user_row))
    if wants_workout and card_missing:
        text = _build_card_ask(user_row, incoming_message, system_prompt, card_missing)
        send_sms(user_row.phone, text, user_id=user_row.id, message_type="onboarding", as_written=True)
        logger.info("ONBOARDING_REPLY mode=card_ask user=%s still_unknown=%s card_missing=%s",
                    user_row.id, [f[0] for f in missing_after], [f[0] for f in card_missing])
        return False

    # ── Still getting to know them ──────────────────────────────────────────
    # Friend reply by default (one woven question max). The big ask and the
    # two-field bundle are kept for when a list is the right move — see
    # _intake_mode(): they asked for it, the conversation has run long with most
    # fields unknown, or one/two are left to close out.
    mode = _intake_mode(incoming_message, missing_after, _coach_turns(user_row.id),
                        big_ask_sent=_big_ask_sent(user_row.id))
    out_type = "onboarding"
    remaining_names = [f[0] for f in missing_after]
    privacy_turn = mode not in ("big_ask",) and is_privacy_question(incoming_message)
    if privacy_turn:
        logger.info("ONBOARDING_PRIVACY_TURN user=%s text=%r", user_row.id, (incoming_message or "")[:80])
    if continuation and prev_coach and not assumption_note:
        # More of the same thought: the previous reply's question is still on the floor.
        mode = "continuation"
        text = _build_friend_reply(user_row, incoming_message, system_prompt, missing_after,
                                   continuation_prev=prev_coach)
        if not text or SKIP_SENTINEL in text.strip().lower() or is_duplicate_question(text, prev_coach):
            reason = "skip" if (not text or SKIP_SENTINEL in (text or "").lower()) else "dup_question"
            logger.info("ONBOARDING_CONTINUATION_SUPPRESSED user=%s reason=%s reply=%r still_unknown=%s",
                        user_row.id, reason, (text or "")[:120], remaining_names)
            _react_thumbs(user_row.id)
            return False
        send_sms(user_row.phone, text, user_id=user_row.id, message_type=out_type, as_written=True)
        logger.info(f"ONBOARDING_REPLY mode={mode} user={user_row.id} still_unknown={remaining_names}")
        return False
    if mode == "big_ask":
        text = _build_big_ask_message(user_row, incoming_message, system_prompt, missing_after)
        out_type = BIG_ASK_MESSAGE_TYPE
    elif mode == "bundle":
        text = _bundle_gap_questions(missing_after, user_row, incoming_message, system_prompt)
    else:
        text = _build_friend_reply(user_row, incoming_message, system_prompt, missing_after,
                                   assumption_note=assumption_note, privacy=privacy_turn)
    text, action = shape_reply(absorbed, text, mode=mode, privacy=privacy_turn)
    if action == "thumbs":
        _react_thumbs(user_row.id)
        return False
    send_sms(user_row.phone, text, user_id=user_row.id, message_type=out_type)
    if action == "send":
        logger.info(f"ONBOARDING_REPLY mode={mode} user={user_row.id} still_unknown={remaining_names}"
                    f"{' sleep_estimated=True' if assumption_note else ''}")
    return False


def _lifting_program_assumed(user) -> bool:
    """A lifting program may be assumed for them (what_they_train.lifting, fail-open to today's behaviour)."""
    try:
        import what_they_train
        return what_they_train.lifting(user)
    except Exception:  # noqa: BLE001
        return True


def _finalize_onboarding_profile(user_row):
    """
    Copy profile fields to their confirmed counterparts at onboarding completion.
    Runs once inside _complete_onboarding before commit. No DB session needed —
    caller passes the already-open user_row object.
    """
    # confirmed_workout_time: copy directly from workout_time (never re-extract
    # from conversation — risk of grabbing coach's own message times)
    if user_row.workout_time and not user_row.confirmed_workout_time:
        user_row.confirmed_workout_time = user_row.workout_time

    # confirmed_training_days: only copy if workout_days contains specific days
    # (letters). If it's a count like "4" or range "3-5", leave NULL and let
    # the inference system fill it in over time.
    if user_row.workout_days and not user_row.confirmed_training_days:
        import re
        if re.search(r'[a-z]', user_row.workout_days.lower()):
            user_row.confirmed_training_days = user_row.workout_days

    # confirmed_training_split: prefer explicit current_split from onboarding conversation,
    # fall back to deriving from workout_days count
    if not user_row.confirmed_training_split:
        if user_row.current_split and user_row.current_split != "none":
            user_row.confirmed_training_split = user_row.current_split
        elif user_row.workout_days and _lifting_program_assumed(user_row):
            try:
                import re
                nums = re.findall(r'\d+', user_row.workout_days)
                if nums:
                    count = int(nums[0])
                    if count <= 3:
                        user_row.confirmed_training_split = f"{count}x/week"
                    elif count <= 4:
                        user_row.confirmed_training_split = "upper/lower or PPL 4x"
                    elif count <= 5:
                        user_row.confirmed_training_split = "PPL or 5x/week"
                    else:
                        user_row.confirmed_training_split = f"{count}x/week"
            except Exception:
                pass


def _complete_onboarding(user, incoming_message: str, *, early: bool = False, reaction: str | None = None) -> bool:
    """Finalize onboarding: bound any self-stated targets, compute the rest, store
    confirmed decisions, send the summary (code-authored, every number real) and the
    rundown. Then setup_sequence.py: the connect offers, the water yes/no, and the first
    card LAST — right now only when `early` (they asked for a workout) or the sequence is off."""
    from models import get_session, User as UserModel, Message

    clamp_note = _reconcile_user_targets(user.id)   # "staying under 2000 cals" said mid-chat → bounded
    session = get_session()
    try:
        user = session.get(UserModel, user.id)
        session.expunge(user)
    finally:
        session.close()
    targets = calculate_targets(user)

    session = get_session()
    try:
        user_row = session.get(UserModel, user.id)

        if getattr(user_row, "targets_source", None) == "user" and user_row.calorie_target and user_row.protein_target:
            # They named numbers during the conversation (bounded above) — keep their pick.
            targets = dict(targets, calories=user_row.calorie_target, protein=user_row.protein_target)
        else:
            user_row.calorie_target = targets["calories"]
            user_row.protein_target = targets["protein"]
            user_row.targets_source = "computed"
        user_row.calorie_target_computed = calculate_targets(user)["calories"]
        user_row.protein_target_computed = calculate_targets(user)["protein"]
        user_row.confirmed_goal_priority = targets.get("goal_label", user_row.goal)
        user_row.coaching_branch = _determine_coaching_branch(user_row)
        user_row.onboarding_step = 3  # complete
        user_row.onboarding_completed_at = datetime.now(timezone.utc).replace(tzinfo=None)

        # Copy profile fields to confirmed counterparts
        _finalize_onboarding_profile(user_row)

        session.commit()
        first_out = (session.query(Message.created_at)
                     .filter(Message.user_id == user_row.id, Message.direction == "out",
                             Message.message_type.in_(("onboarding", BIG_ASK_MESSAGE_TYPE)))
                     .order_by(Message.id).first())
        minutes = (round((datetime.now(timezone.utc).replace(tzinfo=None) - first_out[0]).total_seconds() / 60, 1)
                   if first_out and first_out[0] else None)
        still = [f[0] for f in _get_missing_fields(user_row)]
        logger.info(f"Onboarding complete for {user_row.name} — {targets['calories']} cal, {targets['protein']}g protein, "
                    f"bmr={targets['bmr']} ({targets.get('bmr_formula', 'mifflin')}), tdee={targets['tdee']}, "
                    f"goal_pct={targets.get('goal_pct')}, limits={targets.get('goal_limits')}, ramp={targets.get('ramp')}, "
                    f"source={user_row.targets_source}, branch={user_row.coaching_branch}, "
                    f"turns={_coach_turns(user_row.id)}, minutes={minutes}, learned_later={still}")

        import week_one
        week_one_close = week_one.enabled_for(user_row)
        if not week_one_close:
            text = _build_confirmation_summary(user_row, clamp_note=clamp_note)
            send_sms(user_row.phone, text, user_id=user_row.id, message_type="onboarding")
        system_prompt = _build_system_prompt(user_row)
        rundown_user = user_row
        wants_program = bool(user_row.workout_days) and (user_row.coaching_branch or "") != "nutrition_only"

    finally:
        session.close()

    if week_one_close:
        # "here's your week one" (week_one.py): the numbers and the week in two bubbles with one
        # question, or the numbers and then the card when a workout is owed. Nothing else goes
        # now: no exercise list, no "how it moves", no rundown, no offer.
        try:
            week_one.send_close(user.id, targets, clamp_note=clamp_note, reaction=reaction, early=early)
        except Exception as e:  # noqa: BLE001 — never leave setup closed with nothing said
            logger.error("WEEK_ONE_CLOSE_FAILED user=%s err=%s", user.id, e, exc_info=True)
            send_sms(rundown_user.phone, _build_confirmation_summary(rundown_user, clamp_note=clamp_note),
                     user_id=user.id, message_type="onboarding")
        _start_onboarding_digest(user.id)
        return True

    # The program (workouts/program.py, founder 2026-10-18): the code builds their week and the
    # coach explains it — split, days, exercises, how it progresses — ending on the days
    # question. Their answer is code-handled (handle_days_reply) and only then does the first
    # setup step go out (the brief is a STEP_TYPE: the sequence waits for an inbound).
    brief_sent = False
    if wants_program and not early and getattr(config, "PROGRAM_BRIEF_ENABLED", True):
        try:
            from workouts.program import send_program_brief
            brief_sent = send_program_brief(user.id)
        except Exception as e:  # noqa: BLE001
            logger.warning("PROGRAM_BRIEF_FAILED user=%s err=%s", user.id, e)

    # Second: the card setup step (workouts/card_setup.py) — extension framing, their
    # first card, the tour — for iMessage users. Before the rundown: the card is the
    # point, the rundown can wait its beat. The water offer then comes by its sweep
    # (~HEARTBEAT_ACTIVE_CONVO_MINUTES after the conversation goes quiet): one
    # code-answered question on the floor at a time. Flag off → the water offer at
    # kickoff as before (water_offer.py, one line, once, answered in code).
    card_now = config.CARD_SETUP_ENABLED and (early or not config.SETUP_SEQUENCE_ENABLED)
    if card_now:
        try:
            from workouts.card_setup import run_onboarding_setup
            logger.info("CARD_SETUP_KICKOFF user=%s early=%s result=%s", user.id, early, run_onboarding_setup(user.id))
        except Exception as e:  # noqa: BLE001
            logger.warning("CARD_SETUP_KICKOFF_FAILED user=%s err=%s", user.id, e)
    elif config.CARD_SETUP_ENABLED:
        logger.info("CARD_SETUP_DEFERRED user=%s — last step of the setup sequence", user.id)
    elif config.WATER_OFFER_ENABLED:
        try:
            from water_offer import send_offer as _water_offer
            _water_offer(user.id, source="kickoff")
        except Exception as e:  # noqa: BLE001
            logger.warning("WATER_OFFER_KICKOFF_FAILED user=%s err=%s", user.id, e)

    # Then, a beat later: either the FIRST SETUP STEP as a thing to do (founder, 2026-10-12:
    # "first thing: connect ur google calendar … tap this" + the link — no rundown, no
    # waiting for their next text), or the capability rundown (directive steps off).
    directive = (getattr(config, "SETUP_STEPS_DIRECTIVE_ENABLED", True)
                 and getattr(config, "SETUP_SEQUENCE_ENABLED", True) and config.CARD_SETUP_ENABLED
                 and not early)
    if directive and brief_sent:
        logger.info("ONBOARDING_SETUP_KICKOFF_DEFERRED user=%s reason=program_brief", user.id)
    elif directive:
        try:
            from setup_sequence import kickoff as _setup_kickoff
            if config.ONBOARDING_RUNDOWN_DELAY_S > 0:
                import time
                time.sleep(config.ONBOARDING_RUNDOWN_DELAY_S)
            logger.info("ONBOARDING_SETUP_KICKOFF user=%s result=%s", user.id, _setup_kickoff(user.id))
        except Exception as e:  # noqa: BLE001
            logger.warning("ONBOARDING_SETUP_KICKOFF_FAILED user=%s err=%s", user.id, e)
    else:
        try:
            _send_capability_rundown(rundown_user, system_prompt)
        except Exception as e:  # noqa: BLE001
            logger.warning("ONBOARDING_RUNDOWN_FAILED user=%s err=%s", user.id, e)

    # The onboarding conversation is the richest life-context the coach will ever
    # get about this person (their classes, where they eat, who they went to SF
    # with) and until now NONE of it survived into coaching: onboarding turns ran
    # no memory extraction, and the coach loop's history window rolls past a
    # bursty onboarding within a day. Digest it NOW (force past the quiet gate) so
    # RECENT LIFE CONTEXT carries it forward. Background; never blocks the kickoff.
    _start_onboarding_digest(user.id)
    return True


def _start_onboarding_digest(user_id: int) -> None:
    """Digest the setup conversation into RECENT LIFE CONTEXT, in the background."""
    if not config.EPISODIC_ENABLED:
        return

    def _digest():
        try:
            from episodic import digest_user
            res = digest_user(user_id, force=True)
            logger.info("ONBOARDING_DIGEST user=%s result=%s", user_id, res)
        except Exception as e:  # noqa: BLE001
            logger.warning("ONBOARDING_DIGEST_FAILED user=%s err=%s", user_id, e)
    threading.Thread(target=_digest, daemon=True).start()
