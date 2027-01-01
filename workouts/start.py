"""
start_workout_session — the coach's "push day" move (Phase 3) and its fallback
(Phase 5). Infers the template from the split pointer when not named, builds the
session, marks it active, then:
  iMessage user → ONE text ("push day. 4 sets bench, then the usual. tap as you
  go — text me if a set goes different.") + the card. Never a per-set prompt.
  SMS / breaker tripped / card refused → one message per exercise
  ("bench · 185 × 5 × 4"); each message's id is stored on the exercise's sets as
  provider_message_ref so a 👍 on it marks them done (Phase 5).
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

import config
from models import get_session, User, WorkoutSession, SetLog
from sms import send_sms, _resolve_channel
from workouts.plan import build_session
from workouts.templates import normalize_template_key, TEMPLATES, day_label, day_template
from workouts.session_ops import active_session_id
from plain_voice import cap_first

logger = logging.getLogger("cued.workouts")


NO_SPLIT = {None, "", "none"}


def trained_today(user, *, now: datetime | None = None) -> bool:
    """A session they finished today (a done card, or a logged non-cardio workout row) — the
    thing a first card must not be built for. Reads the local day; never raises."""
    try:
        from timefmt import local_day_bounds
        from models import Workout
        day0, day1 = local_day_bounds(user, now=now)
        session = get_session()
        try:
            done = (session.query(WorkoutSession.id)
                    .filter(WorkoutSession.user_id == user.id, WorkoutSession.status == "done",
                            WorkoutSession.finished_at >= day0, WorkoutSession.finished_at < day1).first())
            if done:
                return True
            logged = (session.query(Workout.id)
                      .filter(Workout.user_id == user.id, Workout.deleted_at.is_(None), Workout.completed.is_(True),
                              Workout.workout_type != "cardio", Workout.date >= day0, Workout.date < day1).first())
            return logged is not None
        finally:
            session.close()
    except Exception as e:  # noqa: BLE001
        logger.info("TRAINED_TODAY_CHECK_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return False


def program_next_key(user, *, now: datetime | None = None) -> str | None:
    """The code-built program's day for the NEXT session: today's mapped day when today is a
    training day they haven't trained yet, else the first mapped weekday after today. None
    without a program. Live 2026-10-27 (user 77): the brief said "mon push · tue pull · wed
    legs"; the first card, built on a Tuesday with no pointer, was "push · tue" — the
    cycle's first day — for a day he had already trained that morning."""
    prog = getattr(user, "program", None)
    days = (prog or {}).get("days") if isinstance(prog, dict) else None
    if not days:
        return None
    from zoneinfo import ZoneInfo
    from workouts.program import DAYS
    tz = ZoneInfo(getattr(user, "user_timezone", None) or "America/Los_Angeles")
    local = (now or datetime.now(timezone.utc)).astimezone(tz)
    today = DAYS[local.weekday()]
    if today in days and not trained_today(user, now=now):
        return normalize_template_key(days[today])
    for i in range(1, 8):
        d = DAYS[(local.weekday() + i) % 7]
        if d in days:
            return normalize_template_key(days[d])
    return None


def infer_template(user, *, now: datetime | None = None) -> str | None:
    """Named day → itself. Else the day AFTER the split pointer in the user's cycle;
    no pointer → the program's day for the next session (program_next_key) when a program
    exists, else the cycle's first day. No split at all (never trained / asked us to
    build one) → full_body, the starting program. A split we can't map (a "custom"
    routine with no days, an unknown label) → None: the caller tells the model, who
    asks what days they run. Live 2026-09-22 (user 43): a stated bro split silently
    became a full-body card."""
    from split_pointer import cycle_for
    cycle = [k for k in (normalize_template_key(d) for d in cycle_for(user)) if k]
    if not cycle:
        split = (user.current_split or user.confirmed_training_split or "").strip().lower()
        return "full_body" if split in NO_SPLIT else None
    last = user.split_pointer_day
    if last in cycle:
        return cycle[(cycle.index(last) + 1) % len(cycle)]
    if getattr(config, "SETUP_CARD_PROGRAM_DAY_ENABLED", True):
        key = program_next_key(user, now=now)
        if key in cycle:
            return key
    return cycle[0]


def _fmt(w) -> str:
    return f"{float(w):g}"


def _when(workout_time) -> str:
    """'18:00' → '6pm', '18:30' → '6:30pm'; a description ('afternoon') as-is; else ''."""
    t = (workout_time or "").strip()
    if not t:
        return ""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", t)
    if not m:
        return t
    h, mm = int(m.group(1)), int(m.group(2))
    suffix = "am" if h < 12 else "pm"
    h12 = h % 12 or 12
    return f"{h12}{suffix}" if mm == 0 else f"{h12}:{mm:02d}{suffix}"


def intro_line(ws_state_exercises: list, key: str, *, first: bool = False, estimated: bool = False,
               setup: bool = False, workout_time=None, replan_from: str | None = None, bubbles: bool = False,
               one_off: bool = False, title: str | None = None) -> str:
    """The one text before the card. `first` = their first card ever: there is no
    "usual" yet, so say where the numbers came from and point at the edit affordance.
    `estimated` = nothing known about their lifts, the loads are from their stats.
    `setup` = the onboarding setup step: they're at home, not at the gym — the card is
    to open now (install the extension, check the numbers) so they're set for later.
    `title` = the name the coach gave this card: the text calls the session that, in place of the day."""
    called = title or f"{day_label(key)} day"
    lead = ws_state_exercises[0] if ws_state_exercises else None
    loaded = bool(lead and lead["sets"] and (lead["sets"][0].get("planned_weight") or 0)
                  and lead.get("kind") in (None, "load"))      # "starting you at 35 on pull-ups" is not what +35 means
    if setup:
        when = _when(workout_time)
        later = f" so you're set for {when}" if when else " so you're set for when you lift"
        if replan_from:
            # They just reported today's session: the setup card they were holding was for a
            # day they've now done, so it's re-planned in place (live 2026-10-27, user 77).
            return (f"You already got {day_label(replan_from)} in today, so your card's now {day_label(key)} day"
                    f"{' for ' + when if when else ' for next time'}. Same deal: the sets are for when you lift")
        # "just open it": live 2026-10-27 (user 77) tapped a set row at home two minutes after
        # "tap it now" and a 165×5 he never did was logged as done.
        if loaded:
            w = float(lead["sets"][0]["planned_weight"])
            src = ("weights are my best guess from your stats" if estimated else "weights are off what you told me")
            return (f"Here's your first card, {called}. Starting you at {_fmt(w)} on {lead['label']} — {src}. "
                    f"Tap it now{later} (just open it — the sets are for when you lift). Fix any number that's off, I'll remember.")
        return f"Here's your first card, {called}. Tap it now{later} (just open it — the sets are for when you lift)."
    # A one-off plan (their own list for today) is not a day of their split. Production 2026-12-07 (user 110): she
    # listed hip thrusts, lunges and hip machines and the text opened "Upper day."
    day = cap_first(title) if title else ("Today's session" if one_off else f"{cap_first(day_label(key))} day")
    if first and loaded:
        w = float(lead["sets"][0]["planned_weight"])
        if bubbles:
            # No card on this channel: the exercises arrive as texts, so there is nothing to tap. Simulated on
            # plain SMS 2026-12-05: "first card … Tap a set and change the number if it's off".
            src = ("first one, so the weights are my best guess from your stats" if estimated
                   else "first one, weights are off what you told me")
            return (f"{day}. Starting you at {_fmt(w)} on {lead['label']} — {src}. "
                    f"If a number's off, text me the right one and I'll remember.")
        src = ("first card, so the weights are my best guess from your stats" if estimated
               else "first card, weights are off what you told me")
        return (f"{day}. Starting you at {_fmt(w)} on {lead['label']} — {src}. "
                f"Tap a set and change the number if it's off, I'll remember.")
    # Founder 2026-10-09: "3 sets bench press, then the usual" meant nothing to the reader,
    # and a description of the card isn't needed either — the card is right below.
    return "Here it is, let me know if you want me to change anything"


ROUTINE_NOTE_TYPE = "routine_capture_offer"


def defaults_note(key: str, *, has_routine: bool = True) -> str:
    """The one line that says a generic day is generic. Code-sent cards (the first-card
    ask answered in code, the onboarding kickoff) have no model turn to say it, so the
    user-31 incident — a default pull day passed off as 'their card' — repeated on the
    from-zero account (2026-10-05, user 48).

    `has_routine=False` (experience none / no split): "tell me what u actually run" is
    unanswerable for someone who has never run anything — live 2026-10-17 (user 40) the
    founder had to follow it up by hand with "or tell me what kind of workouts you're
    already doing and we can build from that". The ask becomes what they'd rather do."""
    d = day_label(key)
    if not has_routine:
        return (f"One thing — those are starter {d} day exercises. Anything on there you'd rather "
                f"not do, or something you'd rather do instead, tell me and I'll swap it")
    return (f"One thing — those are starter {d} day exercises, not yours yet. Tell me what you "
            f"actually run on {d} day and I'll swap em in")


def _user_row(user_id: int):
    session = get_session()
    try:
        return session.get(User, user_id)
    finally:
        session.close()


def is_novice(user) -> bool:
    """They have NEVER trained (experience 'none' / unknown): there is nothing to ask them
    for — the card is the program you prescribe. An intermediate lifter with no split on
    file is a different case: they run something, they just haven't told us (ask)."""
    try:
        import what_they_train
        if what_they_train.experienced(user) is True:
            return False       # the form's "none" was about lifting; they have said they are experienced at what they do
    except Exception:  # noqa: BLE001
        pass
    exp = (getattr(user, "experience", None) or "").strip().lower()
    return exp in ("", "none")


def has_routine(user) -> bool:
    """They have SOMETHING they already run: a split on file and an experience level above
    'none'. False for the brand-new lifter the defaults note should not quiz."""
    split = (getattr(user, "current_split", None) or "").strip().lower()
    exp = (getattr(user, "experience", None) or "").strip().lower()
    return bool(split) and split != "none" and exp != "none"


def send_defaults_note(user_id: int, sr: dict | None) -> bool:
    """After a code-sent card: when the day was the GENERIC default (sr['used_default']),
    text the defaults_note. Returns True when it went out. Never raises."""
    if not sr or not sr.get("used_default"):
        return False
    if sr.get("alone"):         # the card went out by itself; the coach is told the exercises are defaults
        return False
    if sr.get("defaults_noted_today"):
        logger.info("ROUTINE_CAPTURE_NOTE_SKIPPED user=%s key=%s reason=already_today", user_id, sr.get("template_key"))
        return False
    try:
        session = get_session()
        try:
            u = session.get(User, user_id)
            phone = u.phone if u else None
            routine = has_routine(u) if u else True
        finally:
            session.close()
        if not phone:
            return False
        send_sms(phone, defaults_note(sr["template_key"], has_routine=routine), user_id=user_id,
                 message_type=ROUTINE_NOTE_TYPE)
        logger.info("ROUTINE_CAPTURE_NOTE_SENT user=%s key=%s session=%s", user_id, sr["template_key"], sr.get("session_id"))
        return True
    except Exception as e:  # noqa: BLE001 — the card already went out; the note is extra
        logger.warning("ROUTINE_CAPTURE_NOTE_FAILED user=%s err=%s", user_id, e)
        return False


def _place_for(user, place: str | None) -> str | None:
    """The place a card is for (training_places.py): the coach's words, cleaned, for people places are on for."""
    try:
        import training_places
        if not place or not training_places.on(user):
            return None
        return training_places._clean(place, training_places.NAME_MAX) or None
    except Exception as e:  # noqa: BLE001 — a place never stops a card
        logger.warning("CARD_PLACE_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None


def _needs_list_for(user, place: str | None, exercises) -> None:
    """A card for a place with less than their usual equipment (a home gym, a small gym) and no list of its own would
    be built from their usual days: a barbell day for a pair of dumbbells. Live 2026-12-28 on Sol: "send me today's
    workout", the coach picked home (right: their latest card was there) and code built bench press and barbell rows.
    So the coach is asked for the list, with what the place has; it writes it and calls again."""
    if not place or exercises is not None:
        return
    import training_places
    p = training_places.find(user, place)
    eq = (p or {}).get("equipment")
    usual = (getattr(user, "equipment", None) or "").strip().lower()
    if eq in ("home_gym", "limited_gym") and eq != usual:
        has = p.get("has") or eq.replace("_", " ")
        raise ValueError(f"{p['name']} has {has}, and their usual days are for {usual.replace('_', ' ') or 'a gym'}: "
                         f"give `exercises` that fit what is there (or a blank card with exercises=[])")


def first_card_zeros() -> bool:
    """A first card with nothing known about what they lift goes out with 0 on the loaded lifts (FIRST_CARD_ZEROS).
    Production 2026-12-28: someone showing the coach to a friend asked for a card and was asked what they bench
    first. Founder, the same day: "what if we just give them the either an empty card or cards with exercises and
    zeros for place holders". What they put in is what the next card builds from."""
    return bool(getattr(config, "FIRST_CARD_ZEROS_ENABLED", False))


def zero_the_lifts(session_id: int) -> int:
    """Every loaded working set of this session to 0 lb, and its warm-ups out (they are worked off a weight that is
    not there). Holds, timed and distance rows, and bodyweight rows keep their numbers. Returns sets zeroed."""
    from models import SetLog
    session = get_session()
    try:
        rows = session.query(SetLog).filter(SetLog.session_id == session_id).all()
        n = 0
        for r in rows:
            if (r.kind or "load") != "load":
                continue
            if getattr(r, "warmup", False):
                session.delete(r)
                continue
            if (r.planned_weight or 0) > 0:
                r.planned_weight = 0.0
                n += 1
        session.commit()
        logger.info("WORKOUT_SESSION_ZEROED session=%s sets=%s", session_id, n)
        return n
    finally:
        session.close()


def first_card_would_ask(user_id: int) -> bool:
    """Would sending their first card now stop to ask what they lift (NeedsAnchors) instead of sending it?
    The same test start_workout_session makes, without sending anything. False on any doubt."""
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is None:
            return False
        from workouts.calibrate import has_any_lift_evidence
        key = infer_template(user)
        if first_card_zeros() or not key or not _is_first_card(session, user_id) or has_any_lift_evidence(session, user):
            return False
        return bool(_wants_anchor_ask(session, user, key))
    except Exception as e:  # noqa: BLE001
        logger.info("FIRST_CARD_WOULD_ASK_FAILED user=%s err=%s", user_id, e)
        return False
    finally:
        session.close()


def _is_first_card(session, user_id: int) -> bool:
    """No session with a completed set yet — a planned-and-abandoned card doesn't count."""
    from models import SetLog
    q = (session.query(SetLog.id).join(WorkoutSession, SetLog.session_id == WorkoutSession.id)
         .filter(WorkoutSession.user_id == user_id, SetLog.done.is_(True)))
    return not session.query(q.exists()).scalar()


class NeedsAnchors(ValueError):
    """First loaded card for someone who trains: ask what they lift before guessing."""


def _wants_anchor_ask(session, user, key: str) -> bool:
    """True when this would be the user's FIRST loaded card and they've told us
    nothing about what they lift. Everyone gets asked — a beginner too (founder,
    2026-09-23: "some kind of anchor weight is still helpful even for complete
    beginners"); only the WORDING differs (see _anchor_ask_text). A bodyweight day
    has nothing to anchor."""
    from workouts.calibrate import has_any_lift_evidence
    # Weight added to a bodyweight move, or to a hold, is not a lift to calibrate (workouts/kinds.py): only a row
    # that is a loaded lift (every row, before rows had kinds) has a working weight to ask about.
    if not any(t.default_weight for t in day_template(user, key) if (t.kind or "load") == "load"):
        return False
    return not has_any_lift_evidence(session, user)


def _anchor_ask_text(user, lifts: list[str] | None = None) -> str:
    """The tool's instruction for the ask, by level. Trained: their working numbers.
    New: ANY number they have — the heaviest they've benched / squatted / leg-pressed,
    even the empty bar counts — and an easy out. `lifts` = the loaded lifts on a list the
    coach wrote that is now waiting on this answer: the question is about those (a climber
    whose card is hangs and one row is not asked what they bench), and the list is kept."""
    lvl = (user.experience or "").strip().lower()
    if lifts:
        named = ", ".join(lifts[:4])
        return (f"first card and nothing is known about what they lift — ask in ONE line what weight they use for "
                f"{named} (the only {'lifts' if len(lifts) > 1 else 'lift'} on your list with a weight to pick; "
                f"friend tone, and make 'no clue' an easy answer), then set_lift_anchors with what they say (the "
                f"card goes out on its own) — or, if they don't know / say just start light, call "
                f"start_workout_session with no_anchors=true. Your list is kept for this card either way: the "
                f"card that goes out is that list, so leave `exercises` out unless the list itself changes")
    if lvl in ("intermediate", "advanced"):
        what = "what they bench and squat for ~5 (or the main lifts of today's day)"
    else:
        what = ("whether they have ANY number — the heaviest they've benched, squatted or leg-pressed, "
                "even just the empty bar (45), or a dumbbell they've pressed — friend tone, not a form, "
                "and make 'no clue' an easy answer")
    return (f"first card and nothing is known about what they lift — ask in ONE line {what}, then "
            f"set_lift_anchors with what they say (the card goes out on its own) — or, if they don't "
            f"know / say just start light, call start_workout_session with no_anchors=true")


def _untouched(session, session_id: int) -> bool:
    """No completed set on the session — a card they only looked at (the onboarding
    setup card, a day they never started). Not something to refuse a new session over,
    and its bubble is worth reusing rather than stacking a second one."""
    return session.query(SetLog.id).filter(SetLog.session_id == session_id, SetLog.done.is_(True)).first() is None


def one_off_templates(rows: list[dict], user=None) -> list:
    """The coach's ad-hoc exercise list → ExerciseTemplates for ONE session. Each row:
    name (required), sets, reps, weight (optional: a library default for a known movement,
    else 0 = bodyweight / whatever they pick on the card). Nothing is saved.

    For someone row kinds are on for (pass `user`), a row may say what a set of it is: `kind` (workouts/kinds.py),
    with `seconds` for a hold, `distance_m` for an interval and a `detail` shown under the name. Those numbers are
    the plan as passed. A row whose kind or numbers are not allowed is planned the way a row always was; the tool
    that takes the list checks it first and says what is allowed.

    For someone the coach's side of the card is on for, a row of any kind may carry `rest`: the seconds the coach
    planned between its sets (row_rest). One code cannot take is no rest, never an error."""
    from dataclasses import replace
    from workouts.templates import ExerciseTemplate, slug_for_name, their_label, _all_templates, exercise_id
    from workouts.exercise_names import links_of
    links = links_of(user)                  # the coach's fixes for their names (workouts/exercise_links.py)
    known = {}
    for group in _all_templates():          # yields each day's LIST of templates
        for t in (group if isinstance(group, (list, tuple)) else [group]):
            known.setdefault(getattr(t, 'slug', None), t)
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        name = str(r.get("name") or "").strip()
        if not name:
            continue
        # exercise_id and [:60] = the SetLog column widths (live 2026-10-28: a 41-char slug crashed the build)
        slug = slug_for_name(name, links) or exercise_id(name)
        if not slug:
            continue
        base = known.get(slug)
        try:
            sets = max(1, min(int(r.get("sets") or (base.sets if base else 3)), 10))
            reps = max(1, min(int(r.get("reps") or (base.reps if base else 10)), 50))
        except (TypeError, ValueError):
            sets, reps = 3, 10
        w = r.get("weight")
        try:
            weight = float(w) if w is not None and str(w).strip() != "" else (base.default_weight if base else 0.0)
        except (TypeError, ValueError):
            weight = base.default_weight if base else 0.0
        step = base.plate_step if base else (5.0 if weight else 0.0)
        rep_step = base.rep_step if base else (2 if not weight else 0)
        rest = row_rest(r, user)
        warm = row_warmup(r, user)
        kinded = _kinded_row(r, user, name, slug, their_label(name, slug, links)[:60], sets)
        if kinded is not None:
            if kinded.kind == "load" and warm:
                kinded = replace(kinded, warmup=warm)
            out.append(replace(kinded, rest=rest) if rest else kinded)
            continue
        out.append(ExerciseTemplate(slug, their_label(name, slug, links)[:60], sets, reps, weight, step, rep_step, rest=rest,
                                    warmup=warm))
    return out


def row_rest(r: dict, user) -> int:
    """The rest a row of the coach's list plans between its sets, in seconds; 0 when it plans none, when the number
    is not one code takes (a whole number, 5 to 600), or when the coach's side of the card is not on for them: the
    field is only in the tools of people it is on for, and it is not read for anyone else."""
    import card_layout
    from workouts import kinds
    rest = kinds.clean_rest(r.get("rest")) if isinstance(r, dict) else None
    return rest if rest and card_layout.coach(user) else 0


def row_warmup(r: dict, user) -> int:
    """How many warm-ups a row of the coach's list plans before its working sets (workouts/warmups.py): 0 when none,
    when the number is not a whole number 0 to 4, or when warm-ups are not on the coach's tools for them."""
    from workouts import warmups
    n = warmups.clean_count(r.get("warmup")) if isinstance(r, dict) else None
    return n if n and warmups.coach(user) else 0


def _list_lifts(rows, user) -> list[str]:
    """The rows of the coach's list that are a loaded lift with a weight on it, by the name the card gives them:
    what a first card can be a guess about. A hang, a weighted pull-up, a bodyweight move and a row that is done
    with nothing on it are not."""
    return [t.label for t in one_off_templates([r for r in rows or [] if isinstance(r, dict)], user)
            if (t.kind or "load") == "load" and t.default_weight]


def _no_lift_to_guess(rows, user) -> bool:
    """No row of the coach's list is a loaded lift (_list_lifts), and each can go on their card as given."""
    from workouts import kinds
    if not rows or not kinds.enabled(user):
        return False
    if any(not isinstance(r, dict) or kind_row_error(r, user) for r in rows):
        return False
    return not _list_lifts(rows, user)


def _day_has_no_lift(user, key: str) -> bool:
    """Their saved day is rows that each say a kind other than a loaded lift (a climber's pull and hang day)."""
    from workouts import kinds
    if not kinds.enabled(user):
        return False
    try:
        day = day_template(user, key)
    except KeyError:
        return False
    return bool(day) and all(t.kind in ("reps", "added", "hold", "dist") for t in day)


def _done_before(user, slug: str, kind: str) -> bool:
    """They have a done set of this exercise as this kind of row: there is a last time to repeat."""
    from workouts import kinds
    from workouts.plan import _last_session_sets
    session = get_session()
    try:
        return any(kinds.stored(x) == kind and kinds.did(x) for x in _last_session_sets(session, user.id, slug))
    finally:
        session.close()


def _row_slug(r: dict, user) -> tuple[str, str]:
    """(slug, label) a row of the coach's list lands on, with its kind taken into account."""
    from workouts.templates import slug_for_name, their_label, own_name_for_kind, exercise_id
    from workouts.exercise_names import links_of
    links = links_of(user)
    name = str(r.get("name") or "").strip()
    slug = slug_for_name(name, links) or exercise_id(name) or ""
    label = their_label(name, slug, links)[:60]
    kind = str(r.get("kind") or "").strip().lower() or None
    return own_name_for_kind(name, slug, kind, user) or (slug, label)


def kind_row_error(r: dict, user) -> str | None:
    """Why a row of a coach's exercise list cannot go on this person's card as asked, or None. Says what is allowed."""
    from workouts import kinds
    kind = str(r.get("kind") or "").strip().lower() or None
    extra = [k for k in ("seconds", "distance_m", "detail") if r.get(k) not in (None, "")]
    if kind is None and not extra:
        return None
    if not kinds.enabled(user):
        return "kind, seconds, distance_m and detail are not available for them: give name, sets, reps and weight"
    if kind is None:
        return f"{', '.join(extra)} needs `kind`: " + ", ".join(f"{k} ({kinds.NAMES[k]})" for k in kinds.offered(user))
    try:
        w = float(r["weight"]) if r.get("weight") not in (None, "") else None
        reps = int(r["reps"]) if r.get("reps") not in (None, "") else None
        secs = int(float(r["seconds"])) if r.get("seconds") not in (None, "") else None
        dist = float(r["distance_m"]) if r.get("distance_m") not in (None, "") else None
    except (TypeError, ValueError):
        return "weight, reps, seconds and distance_m are numbers"
    if kind == "hold" and secs is None and kind in kinds.offered(user) and _done_before(user, _row_slug(r, user)[0], kind):
        secs = 1                 # no length passed: it repeats the hold of their last session
    err = kinds.check(kind, weight=w, reps=reps, seconds=secs, distance_m=dist, detail=r.get("detail"),
                      allowed=kinds.offered(user))
    if err and kind == "hold" and r.get("seconds") in (None, ""):
        return err + " (they have not done this hold before, so there is no last time to repeat)"
    return err


def _kinded_row(r: dict, user, name: str, slug: str, label: str, sets: int):
    """The template for a row that names its kind, or None (no kind on it, not allowed, or the build is off)."""
    from workouts import kinds
    from workouts.templates import ExerciseTemplate
    kind = str(r.get("kind") or "").strip().lower() or None
    if kind is None or user is None or kind_row_error(r, user):
        return None
    slug, label = _row_slug(r, user)
    num = lambda k, cast, d: cast(float(r[k])) if r.get(k) not in (None, "") else d   # noqa: E731
    timed = kinds.timed(kind)
    weight = num("weight", float, 0.0) if kind != "reps" else 0.0
    reps = 0 if timed else num("reps", int, 10)
    if label.endswith(" (sec)") and timed:
        label = label[:-6]
    # Numbers that were passed are the plan (`given`); a row that names only its kind (or only an interval's
    # distance, which says which interval it is) repeats their last session of it.
    passed = any(r.get(k) not in (None, "") for k in ("weight", "reps", "seconds"))
    return ExerciseTemplate(slug, label, sets, reps, weight, 5.0 if kind == "load" else 0.0, 2 if kind == "reps" else 0,
                            kind=kind, seconds=num("seconds", int, 0) if timed else 0,
                            detail=kinds.clean_detail(r.get("detail"))[:kinds.MAX_DETAIL],
                            distance_m=num("distance_m", float, 0.0) if kind == "dist" else 0.0, given=passed)


def start_workout_session(user_id: int, template_key: str | None = None, *, no_anchors: bool = False,
                          setup: bool = False, one_off: list[dict] | None = None,
                          replan_from: str | None = None, by_code: bool = False, title: str | None = None,
                          place: str | None = None) -> dict:
    """→ {"session_id", "template_key", "surface": "card"|"messages"|"refused", "sets", "first", "setup"}.
    Raises ValueError on an unknown template, and NeedsAnchors (a ValueError) on a trained
    user's first loaded card when nothing is known about their lifts — unless `no_anchors`
    (they don't know / said start light).
    Open-session handling (RESET_SESSION_TOOL_ENABLED, the gym-deadlock fix): an EMPTY open
    session (planned setup card OR an active 'heading to the gym' card with no logged sets) is
    abandoned and its bubble reused for today's day instead of dead-ending. An open session
    WITH logged sets raises ValueError telling the model to finalize it (reset_workout_session)
    or keep logging — logged work is never discarded to send a new card.
    `setup` = the onboarding setup step (workouts/card_setup.py): 'tap it now' intro, no
    per-exercise fallback. `replan_from` = the day key of an untouched setup card being
    re-planned in place after they reported today's session (replan_setup_card): the intro
    says so, and the extension line / tour offer don't repeat.
    `title` = the name the coach gave this card ("hangboard" on a pull day), for someone the coach's side of the card
    is on for: the session is called that wherever its name is read (workouts.templates.session_name). One that is
    not a short single line is no title; the session is still filed under its day."""
    from workouts.templates import clean_title, session_name
    title = clean_title(title)
    if one_off is None and no_anchors and not setup:
        # "no clue, just start me light" after the first-card ask, and the coach calls this again with no list:
        # the card that was waiting is the list it wrote before the ask (calibrate.pending_rows), not the day's
        # default lifts. Only while that ask is pending, and only for the day it was asked about. The name it gave
        # that card waited with it.
        from workouts.calibrate import peek_pending_card, pending_rows, pending_title
        waiting = peek_pending_card(user_id)
        if waiting and (not template_key or normalize_template_key(template_key) == waiting):
            held = pending_rows(user_id, waiting)
            held_title = pending_title(user_id, waiting) if title is None else None
            if held:
                template_key, one_off = waiting, held
            if held_title:
                template_key, title = waiting, held_title
    blank = one_off is not None and len(one_off) == 0      # an empty list = a card they fill in themselves
    placeholders = False                                   # 0 on every loaded lift: nothing known (first_card_zeros)
    session = get_session()
    try:
        user = session.get(User, user_id)
        if not user:
            raise ValueError("user not found")
        if title:
            import card_layout
            if not card_layout.coach(user):       # the field is only in the tools of people it is on for
                title = None
        open_id = active_session_id(user_id)
        reuse_from = None
        if open_id:
            old = session.get(WorkoutSession, open_id)
            untouched = _untouched(session, open_id)
            if not config.RESET_SESSION_TOOL_ENABLED:
                # Legacy guard (flag off): only a PLANNED untouched setup card yields; an active
                # one dead-ends, else a double "starting push" re-sends the whole day.
                if old.status != "planned" or not untouched:
                    raise ValueError(f"a session is already open (#{open_id}) — finish or abandon it first")
                reuse_from = open_id
            elif not untouched:
                # HAS logged sets — never silently discard. Tell the model to confirm + finalize
                # (reset_workout_session) or keep logging, so a re-card can't drop real work.
                n = session.query(SetLog.id).filter(SetLog.session_id == open_id, SetLog.done.is_(True)).count()
                raise ValueError(
                    f"a {session_name(old)} session (#{open_id}) is already open with {n} "
                    f"logged set{'s' if n != 1 else ''} — don't drop it: confirm with them, then "
                    f"reset_workout_session finalizes it (summary sends) so a fresh card can go out, "
                    f"or they keep logging into this one")
            else:
                # Empty session — a PLANNED setup card they only looked at OR an ACTIVE 'heading to
                # the gym' card they never logged on. Replace it instead of dead-locking: abandon it,
                # reuse its bubble for today's day. This kills the gym deadlock (2026-09-27).
                reuse_from = open_id
        else:
            # The newest session timed out untouched (the 6h abandon sweep) but its bubble
            # is still in the thread → edit that bubble to today's card instead.
            latest = (session.query(WorkoutSession).filter(WorkoutSession.user_id == user_id)
                      .order_by(WorkoutSession.id.desc()).first())
            if latest is not None and latest.status == "abandoned" and latest.card_session and _untouched(session, latest.id):
                reuse_from = latest.id
        key = normalize_template_key(template_key) if template_key else infer_template(user)
        if not key:
            if template_key:
                raise ValueError(f"unknown template {template_key!r}")
            raise ValueError("their split isn't mapped to days yet — ask which days they run "
                             "(e.g. chest+bis / back+tris / legs+shoulders) and save it with "
                             "save_routine(split_days=[...]), or have them name today's day")
        from workouts.calibrate import has_any_lift_evidence
        first = _is_first_card(session, user_id)
        estimated = first and not has_any_lift_evidence(session, user)
        no_lifts = _no_lift_to_guess(one_off, user) if one_off else _day_has_no_lift(user, key)
        if estimated and no_lifts:
            # A list in which no row is a loaded lift (a climber's pull-ups and hangs, each with the numbers it was
            # given): nothing on this card is a guess from their stats, and there is no lift to ask about first.
            estimated = False
        # No second ask when they already answered it for the card being replaced.
        if (estimated and not no_anchors and not blank and not reuse_from and first_card_zeros()
                and _wants_anchor_ask(session, user, key)):
            # Nothing is known about what they lift: the card goes now with 0 on every loaded lift, for them to
            # put in what they use, instead of a question that holds the card back (first_card_zeros).
            placeholders = True
            logger.info("WORKOUT_SESSION_PLACEHOLDERS user=%s key=%s setup=%s", user_id, key, setup)
        elif estimated and not no_anchors and not blank and not reuse_from and _wants_anchor_ask(session, user, key):
            logger.info("WORKOUT_SESSION_NEEDS_ANCHORS user=%s key=%s setup=%s", user_id, key, setup)
            from workouts.calibrate import set_pending_card
            # A list the coach wrote waits with the day (someone row kinds are on for): the answer sends that
            # list. Everyone else's waiting card is the day's name, as it always was.
            from workouts import kinds as _kinds
            kept = [r for r in (one_off or []) if isinstance(r, dict)] if _kinds.enabled(user) else []
            # the answer (set_lift_anchors) sends this day's card in code, under the name it was given
            set_pending_card(user_id, key, setup=setup, rows=kept or None, title=title)
            raise NeedsAnchors(_anchor_ask_text(user, _list_lifts(kept, user)))
        if reuse_from:
            old = session.get(WorkoutSession, reuse_from)
            if old.status in ("planned", "active"):
                old.status = "abandoned"
                old.closed_via = "replaced"
                old.finished_at = datetime.now(timezone.utc).replace(tzinfo=None)
                session.commit()
            logger.info("WORKOUT_SESSION_REPLANNED user=%s old=%s key=%s", user_id, reuse_from, key)
        # No saved routine for this day → the card is the GENERIC default. Surface it so the
        # coach labels it "starting defaults" and offers to capture their real exercises,
        # instead of silently passing off the default day as theirs (live incident user 31).
        from workouts.templates import custom_templates_for
        used_default = bool(config.ROUTINE_CAPTURE_OFFER_ENABLED and key not in custom_templates_for(user))
        # …but say it ONCE a day per day-type. A second card for the same day (a swap, a
        # re-send after they tapped Finish) carries the same generic defaults, and the
        # coach relayed the ask again 4 minutes later (live 2026-10-14, user 53: "whats ur
        # actual pull day?" twice in five minutes). Any earlier session today with this key
        # already carried the note (tool result or code-sent).
        defaults_noted_today = False
        if used_default:
            from timefmt import local_day_bounds
            day0, _day1 = local_day_bounds(user)
            earlier = (session.query(WorkoutSession.id)
                       .filter(WorkoutSession.user_id == user_id, WorkoutSession.template_key == key,
                               WorkoutSession.date >= day0)
                       .first())
            defaults_noted_today = earlier is not None
            if defaults_noted_today:
                logger.info("DEFAULTS_NOTE_ALREADY_TODAY user=%s key=%s earlier_session=%s", user_id, key, earlier[0])
        phone, workout_time = user.phone, user.workout_time
        had_card = bool(getattr(user, "card_setup_at", None))    # a card has gone out to them before
    finally:
        session.close()

    if blank and _resolve_channel(user_id) != "imessage":
        raise ValueError("a blank card needs iMessage and they're on SMS: have them text each lift with its sets as "
                         "they go and log it")
    adhoc = one_off_templates(one_off, user) if one_off else []
    if one_off and not adhoc:
        raise ValueError("the one-off plan had no usable exercises (each needs a name)")
    if adhoc or blank:
        used_default = False                    # a plan they just got is not "generic defaults"
        logger.info("WORKOUT_SESSION_ONE_OFF user=%s key=%s exercises=%s", user_id, key, [t.slug for t in adhoc])
    from workouts.calibrate import pop_pending_card
    pop_pending_card(user_id)                   # a card is going out; any parked ask is moot
    place = _place_for(user, place)
    ws = build_session(user, key, exercises=[] if blank else (adhoc or None), title=title, place=place)
    if placeholders:
        zero_the_lifts(ws.id)
    session = get_session()
    try:
        row = session.get(WorkoutSession, ws.id)
        from card_page import _utcnow
        if not setup:                       # the setup card is planned, not started — they're at home
            row.status = "active"
            row.started_at = _utcnow()
        session.commit()
        from card_page import build_state
        # In pounds whatever their card reads (workouts/units.py): these numbers go into the coach's tool result
        # and into lines written in the coach's voice, and the coach's numbers are pounds.
        state = build_state(session, row, pounds=True)
    finally:
        session.close()

    surface = "messages"
    intro = None                                # the coach's plan text, when one went out (iMessage only)
    alone = went_alone = needs_add_on = False   # a first card that went out with nothing around it
    if _resolve_channel(user_id) == "imessage":
        from workouts.card import send_workout_card
        from workouts import card_setup
        from photon_cards import CardError
        # A first card goes out by itself: no add-on lines, no note, no layout line. What the person has not
        # been told goes to the coach in the tool result instead (alone / needs_add_on below). That holds for
        # the at-home setup card too (production 2026-12-27, user 137: his answer to the lift question got three
        # texts, the card and three more, all from code, telling someone who had just said he was lifting today
        # to be "set for 8am" with "nothing to do right now"). Only a card that arrives as a new bubble and is
        # the first one they have ever been sent: a card edited in place (reuse_from) needs its line, or nothing
        # new appears in the thread at all. And only when the coach's reply goes with it: `by_code` is a send
        # with no reply around it (the setup sweep), which keeps its words.
        alone = bool(first and not had_card and not by_code and not blank and not replan_from and not reuse_from
                     and getattr(config, "FIRST_CARD_ALONE_ENABLED", False))
        # Every card goes out by itself (CARD_WORDS_FROM_COACH_ENABLED, founder 2026-12-28): the coach's reply is
        # the words with it, a card edited in place included (the reply is what is new in the thread). Code-sent
        # texts around a card are what the founder saw confuse the coach (production 2026-12-28, a new person: a
        # plan text and a video link from code, then the coach's own lines on top). Not a card code sends with no
        # reply around it (`by_code`: the setup sweep) or a setup card re-planned in place: those keep their line.
        every = bool(getattr(config, "CARD_WORDS_FROM_COACH_ENABLED", False) and not by_code and not replan_from)
        alone = alone or every
        needs_add_on = card_setup.needs_add_on(user_id) if alone else False
        # Extension framing (once in full, then a one-liner) until the card has ever been opened.
        if not replan_from and not alone:
            card_setup.send_extension_intro_if_due(user_id, phone)
        if alone:
            intro = None
        elif blank:
            intro = f"Here's a blank {title or day_label(key)} card. Add each lift as you go"
        elif not setup:
            from workouts.review import pre_session_plan
            intro = pre_session_plan(ws.id, first=first, estimated=estimated)
        if not alone:
            send_sms(phone, intro or intro_line(state["exercises"], key, first=first, estimated=estimated,
                                                setup=setup, workout_time=workout_time, replan_from=replan_from,
                                                one_off=bool(adhoc), title=title),
                     user_id=user_id, message_type="workout_intro")
        try:
            send_workout_card(ws.id, reuse_from=reuse_from)
            surface = "card"
        except CardError as e:
            logger.warning("WORKOUT_CARD_REFUSED user=%s session=%s err=%s — %s", user_id, ws.id, e,
                           "setup: one line, no exercise texts" if setup else "per-exercise messages instead")
        if surface == "card" and alone:
            if not had_card:
                card_setup.mark_went_alone(user_id)
            went_alone = True
        elif surface == "card" and not replan_from:
            card_setup.send_breakdown_if_due(user_id, phone, setup=setup)   # the tour offer, once ever
    if surface == "messages" and blank:
        # Refused (their phone, the line): with no lifts there is nothing to send one by one.
        session = get_session()
        try:
            row = session.get(WorkoutSession, ws.id)
            row.status, row.closed_via = "abandoned", "replaced"
            session.commit()
        finally:
            session.close()
        raise ValueError("the blank card could not be sent; have them text each lift with its sets and log it")
    if surface == "messages":
        if setup:
            from workouts import card_setup
            card_setup.setup_card_refused(user_id, phone, ws.id)
            surface = "refused"
        else:
            # `alone` and the card was refused: the note that normally goes ahead of it was skipped, so the
            # per-exercise texts carry their own first line.
            _send_exercise_messages(user_id, phone, ws.id, state,
                                    intro=(alone or _resolve_channel(user_id) != "imessage"),
                                    first=first, estimated=estimated, one_off=bool(adhoc), title=title)
    logger.info("WORKOUT_SESSION_STARTED user=%s session=%s template=%s surface=%s sets=%s first=%s estimated=%s setup=%s reuse_from=%s plan_text=%s alone=%s",
                user_id, ws.id, key, surface, state["set_count"], first, estimated, setup, reuse_from, bool(intro),
                went_alone)
    return {"session_id": ws.id, "template_key": key, "surface": surface, "sets": state["set_count"],
            "first": first, "estimated": estimated, "placeholders": placeholders, "place": place, "no_lifts": no_lifts, "setup": setup, "used_default": used_default,
            # A first card that went out by itself (FIRST_CARD_ALONE_ENABLED): nothing was texted around it.
            # needs_add_on: they have never opened a card, so the add-on is not on their phone yet.
            "alone": went_alone, "needs_add_on": bool(went_alone and needs_add_on),
            # the first card they have ever been sent (what the coach's note about an add-on and a guess is for)
            "first_card": bool(first and not had_card), "edited_in_place": bool(reuse_from),
            # what moved since last time and why (the last review's targets), for the coach's words with the card
            "moved": moved_lines(user_id, ws.id) if went_alone and not blank else [],
            "defaults_noted_today": defaults_noted_today and not adhoc,
            "one_off": bool(adhoc), "blank": blank, "has_routine": has_routine(_user_row(user_id)),
            "novice": is_novice(_user_row(user_id)),
            # The coach's own plan text (workouts/review.pre_session_plan) went out with this card —
            # the tool result tells the model so it adds nothing (live 2026-10-22, user 40: the plan
            # said leg press 175, the model's extra line said 165).
            "plan_text": bool(intro) and not blank, "card": card_numbers(state),
            **({"title": title} if title else {})}          # the name the card went out under, when it has one


def planned_untouched_session(user_id: int) -> tuple[int, str] | None:
    """(session_id, template_key) of a PLANNED session with no completed set — the setup card
    they're holding for later; None otherwise."""
    session = get_session()
    try:
        ws = (session.query(WorkoutSession)
              .filter(WorkoutSession.user_id == user_id, WorkoutSession.status == "planned")
              .order_by(WorkoutSession.id.desc()).first())
        if ws is None or not _untouched(session, ws.id):
            return None
        return ws.id, ws.template_key
    finally:
        session.close()


def replan_setup_card(user_id: int) -> dict | None:
    """After a standalone log of TODAY's session while an untouched setup card waits: the card
    was built for a day they've now done (or the pointer has moved past it), so re-plan it in
    place — same bubble, the next day, one line saying so. None when there is no such card or
    its day is already right. Live 2026-10-27 (user 77): "this morning I did 3x10 of 135 on
    bench" landed INSIDE the push setup card built a minute earlier; the card stayed push."""
    if not getattr(config, "PAST_REPORT_SKIPS_PLANNED_CARD_ENABLED", True):
        return None
    held = planned_untouched_session(user_id)
    if not held:
        return None
    sid, old_key = held
    user = _user_row(user_id)
    new_key = infer_template(user)
    if not new_key or new_key == old_key:
        return None
    try:
        r = start_workout_session(user_id, new_key, setup=True, no_anchors=True, replan_from=old_key)
    except ValueError as e:
        logger.info("SETUP_CARD_REPLAN_SKIPPED user=%s old=%s new=%s why=%s", user_id, old_key, new_key, e)
        return None
    logger.info("SETUP_CARD_REPLANNED user=%s old_session=%s old=%s new_session=%s new=%s surface=%s",
                user_id, sid, old_key, r.get("session_id"), new_key, r.get("surface"))
    return dict(r, replanned_from=old_key)


def moved_lines(user_id: int, session_id: int) -> list[str]:
    """'bench press 115×5: hit every rep at 110' for each lift on this card whose number came from the last
    review's target (workouts/review.store_decisions; plan.py takes it and marks it used). The reasons the plan text
    used to carry, given to the coach instead when the card goes out by itself."""
    try:
        session = get_session()
        try:
            u = session.get(User, user_id)
            dec = dict(getattr(u, "training_decisions", None) or {})
            rows = (session.query(SetLog).filter(SetLog.session_id == session_id).order_by(SetLog.id).all())
        finally:
            session.close()
        out, seen = [], set()
        for r in rows:
            d = dec.get(r.exercise) or {}
            if r.exercise in seen or r.warmup or not d.get("consumed"):     # taken by this card's build
                continue
            if d.get("weight") is None or r.planned_weight is None or float(d["weight"]) != float(r.planned_weight):
                continue
            seen.add(r.exercise)
            why = str(d.get("why") or "").strip()
            out.append(f"{(r.exercise_label or r.exercise).lower()} {float(r.planned_weight):g}×{r.planned_reps}"
                       + (f": {why}" if why else ""))
        return out[:4]
    except Exception as e:  # noqa: BLE001 — the reasons are extra; the card already went
        logger.warning("MOVED_LINES_FAILED user=%s session=%s err=%s", user_id, session_id, e)
        return []


def card_numbers(state: dict) -> list[str]:
    """'leg press 175×10' per exercise from the card state — the numbers the card shows, for
    the tool result (so anything the model says matches the card) and the loop's conflict guard."""
    out = []
    for ex in state.get("exercises") or []:
        sets = ex.get("sets") or []
        if not sets:
            continue
        w = sets[0].get("planned_weight") or 0
        r = sets[0].get("planned_reps") or 0
        label = (ex.get("label") or ex.get("slug") or "").lower()
        if ex.get("kind") in ("added", "hold", "dist"):      # the row as the card reads it: "+35 × 5", "10 s"
            out.append(f"{label} {sets[0].get('text') or ''}".strip())
            continue
        out.append(f"{label} {float(w):g}×{r}" if w else f"{label} ×{r}")
    return out


def _send_exercise_messages(user_id: int, phone: str, session_id: int, state: dict, *, intro: bool,
                            first: bool = False, estimated: bool = False, one_off: bool = False,
                            title: str | None = None) -> None:
    """Phase 5: one message per exercise; its provider id lands on that exercise's sets."""
    if intro:
        send_sms(phone, intro_line(state["exercises"], state["session"]["template_key"], first=first, estimated=estimated,
                                   bubbles=True, one_off=one_off, title=title)
                 + " 👍 an exercise when it's done as planned.",
                 user_id=user_id, message_type="workout_intro")
    for ex in state["exercises"]:
        sets = ex["sets"]
        if not sets:
            continue
        w, r = sets[0]["planned_weight"], sets[0]["planned_reps"]
        # bodyweight: "pushup · 10 × 3" (reps × sets) — never "0 × 10 × 3"
        name = cap_first(ex["label"])
        text = f"{name} · {r} × {len(sets)}" if not (w or 0) else f"{name} · {_fmt(w)} × {r} × {len(sets)}"
        if ex.get("kind") in ("added", "hold", "dist"):
            # "Dead hang (20 mm edge) · 10 s, 6 sets": a hold has no reps to multiply
            detail = f" ({ex['detail']})" if ex.get("detail") else ""
            text = f"{name}{detail} · {sets[0].get('text') or ''}, {len(sets)} set{'s' if len(sets) != 1 else ''}"
        sid = send_sms(phone, text, user_id=user_id, message_type="workout_exercise")
        if sid:
            session = get_session()
            try:
                for s in session.query(SetLog).filter(SetLog.session_id == session_id, SetLog.exercise == ex["slug"]).all():
                    s.provider_message_ref = str(sid)
                session.commit()
            finally:
                session.close()
