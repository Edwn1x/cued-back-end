"""
Card setup — how someone meets the workout card (founder, 2026-09-24).

Before this, nothing in the product said the card needs the Spectrum iMessage
extension: the site promises "no app", the first card landed as an unexplained
bubble, and the tap dead-ended on Apple's install sheet at the gym. The founder's
sister opened one and "didn't know what it was for or why it mattered".

Three code-sent pieces, each once, all flag-gated (CARD_SETUP_ENABLED):
  - EXTENSION_INTRO: right before their first card — it's an iMessage extension, the
    same kind of thing as GamePigeon, one tap to add, nothing on the home screen,
    they never leave Messages; texting sets still works, the card is the full
    version. Sent again only as the one-line EXTENSION_REMINDER while
    users.card_opened_at is still empty (the card page's first fetch sets it).
  - The card itself at onboarding completion (run_onboarding_setup), so the install
    happens at home and the numbers get checked before workout time. If nothing is
    known about their lifts, the first-card ask goes first (code-sent, by level) and
    the answer sends the card through the existing pending-card pre-pass.
  - BREAKDOWN: after the first card lands — ONE line offering the walkthrough (the tour
    itself is hidden; the coach gives it in TOUR's words only if they ask), plus what
    happens next at setup. users.card_explained_at.

SMS users see none of this (no extension, per-exercise texts as before).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import config

logger = logging.getLogger("cued.card_setup")

MESSAGE_TYPE = "card_setup"

# Founder 2026-10-09 (change 11): GamePigeon by name for anyone who's played iMessage
# games; the install is the tap on the card itself (there is no store link).
EXTENSION_INTRO = (
    "Last thing: your workouts show up right here as a card you tap as you go",
    "If you're familiar with iMessage games, you know gamepigeon. We got a similar extension. One tap to add, "
    "nothing on your home screen, and you never leave messages for any of it. Tap the card below to add it",
)
# Someone who moved to iMessage after setup (founder 2026-12-08, his words for user 110).
LATE_MOVE_INTRO = ("Oh also add this extension, it'll make tracking your workouts easier. Tap the card below to add it",)
# Founder (2026-09-24): the browser link (PR #113) is offered ONLY when they push back on
# installing — never up front. The framing is a confident ask; the model holds the link.
EXTENSION_REMINDER = "Heads up, the card needs that iMessage extension (like gamepigeon, one tap to add)"
# The tour is HIDDEN (founder 2026-10-09: the setup thread was too long on a phone). After
# the first card, ONE line offers it; the coach explains in TOUR's words only if they ask
# (context_line hands it over). At setup a second line says what happens next, because
# "So what now" ×2 is what the founder's own run ended on.
TOUR_OFFER = "Let me know if the layout's confusing or you want me to walk you through it"
SETUP_NEXT_TRAINING = "Nothing to do right now — when you're heading to the gym just say so and this card's ready"
SETUP_NEXT = SETUP_NEXT_TRAINING + ". Til then, text me what you eat"
BREAKDOWN = (TOUR_OFFER,)                       # after a first card at gym time
BREAKDOWN_SETUP = (TOUR_OFFER, SETUP_NEXT)      # after the setup card, at home
TOUR = (
    "Each block is an exercise, each row is a set, weight × reps",
    "Tap a row when you finish the set. Number off? Tap it, fix it, save. + set adds one, swap changes the exercise",
    "Slide the bar at the bottom when you're done and I log the whole thing. That's how next week's "
    "numbers come from what you actually lifted, not guesses",
)
ASK_TRAINED = "Before I build your first card, what do you bench and squat for like 5?"
ASK_NEW = ("Before I build your first card, got any number at all? Heaviest you've benched or squatted, "
           "even just the bar. 'no clue' is fine too")
REFUSED_LINE = "Card didn't go through on my end. No stress, I'll text you the exercises when you lift"


def _naive_utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def enabled() -> bool:
    return bool(config.CARD_SETUP_ENABLED)


def _user(user_id: int):
    from models import get_session, User
    s = get_session()
    try:
        return s.get(User, user_id)
    finally:
        s.close()


def _stamp(user_id: int, column: str) -> None:
    from models import get_session, User
    s = get_session()
    try:
        u = s.get(User, user_id)
        if u is not None and not getattr(u, column, None):
            setattr(u, column, _naive_utcnow())
            s.commit()
    finally:
        s.close()


def send_extension_intro_if_due(user_id: int, phone: str) -> list[str]:
    """Before a card: the full framing the first time, the one-line reminder after
    that, nothing once the card has ever been opened. Returns what was sent."""
    if not enabled():
        return []
    u = _user(user_id)
    if u is None or getattr(u, "card_opened_at", None):
        return []
    if getattr(u, "prefers_card_link", False) and config.CARD_LINK_FALLBACK_ENABLED:
        return []          # they chose the browser link (PR #113): no extension talk at all
    from sms import send_sms
    lines = list(EXTENSION_INTRO) if not getattr(u, "card_setup_at", None) else [EXTENSION_REMINDER]
    feats = u.features_introduced if isinstance(getattr(u, "features_introduced", None), dict) else {}
    if (not getattr(u, "card_setup_at", None) and feats.get("moved_to_imessage_at")
            and getattr(config, "CARD_AFTER_MOVE_ENABLED", False)):
        lines = list(LATE_MOVE_INTRO)
    for line in lines:
        send_sms(phone, line, user_id=user_id, message_type=MESSAGE_TYPE)
    _stamp(user_id, "card_setup_at")
    logger.info("CARD_SETUP_EXTENSION_SENT user=%s lines=%d", user_id, len(lines))
    return lines


def needs_add_on(user_id: int) -> bool:
    """True while they have never opened a card and have not chosen the browser link: the card is an iMessage
    add-on they have not added yet."""
    u = _user(user_id)
    if u is None or getattr(u, "card_opened_at", None):
        return False
    return not (getattr(u, "prefers_card_link", False) and config.CARD_LINK_FALLBACK_ENABLED)


def first_card_goes_alone(user_id: int) -> bool:
    """Their first card would go out by itself with the coach's reply as its only words (workouts/start.py): the
    switch is on, they are on iMessage and no card has ever been sent to them. While this holds, the answer to the
    first-card question is the coach's to read (workouts.calibrate.handle_pending_card_reply steps aside)."""
    if not getattr(config, "FIRST_CARD_ALONE_ENABLED", False):
        return False
    u = _user(user_id)
    if u is None or getattr(u, "card_setup_at", None):
        return False
    from sms import _resolve_channel
    return _resolve_channel(user_id) == "imessage"


def pending_ask_line(user) -> str | None:
    """What the coach is told while a first-card question waits on their answer and the card will go out alone.
    Facts and what each tool does; the reading of their answer is the coach's."""
    uid = getattr(user, "id", None)
    if not uid or not first_card_goes_alone(uid):
        return None
    from workouts.calibrate import peek_pending_card, peek_pending_setup
    key = peek_pending_card(uid)
    if not key:
        return None
    from workouts.templates import day_label
    asked = ""
    try:
        from workouts.calibrate import _PENDING_KEY
        at = datetime.fromisoformat(((user.lift_anchors or {}).get(_PENDING_KEY) or {}).get("at"))
        mins = max(0, int((_naive_utcnow() - at).total_seconds() // 60))
        asked = (f" {mins} minutes ago" if mins < 120 else f" about {mins // 60} hours ago" if mins < 2880
                 else f" {mins // 1440} days ago")
    except Exception:  # noqa: BLE001 — the age is a help, not a need
        asked = ""
    at_home = (" It was asked as the setup step, so the card that goes out is for their next session: planned, not "
               "started. When they say they are heading in, start_workout_session makes that same card live."
               if peek_pending_setup(uid) else "")
    # A list the coach wrote is what is waiting (calibrate.pending_rows; someone row kinds are on for): the question
    # was the coach's own, about the lifts on that list, and the card that goes out is that list.
    question, what = f": \"{ask_text(user)}\"", ""
    try:
        from workouts.calibrate import pending_rows
        from workouts.start import _list_lifts
        rows = pending_rows(uid, key)
        if rows:
            lifts = ", ".join(_list_lifts(rows, user)[:4])
            names = ", ".join(str(r.get("name") or "").strip() for r in rows[:10])
            question = f" what weight they use for {lifts} (your own question, about the list you wrote for this card)."
            what = (f" It is the list you wrote ({names}), not their saved day: leave `exercises` out unless the list "
                    "itself changes.")
    except Exception:  # noqa: BLE001 — the line as it always was
        question, what = f": \"{ask_text(user)}\"", ""
    return ("## THEIR FIRST CARD IS WAITING ON AN ANSWER\n"
            f"they were asked{asked}{question} Nothing else has been sent: no card, nothing about how it "
            "works. "
            f"The {day_label(key)} card is held until that is answered.{what} set_lift_anchors with the numbers they give "
            "sends it the moment they are saved (only lifts they named: something they say they do not do is not a "
            "number). start_workout_session with no_anchors=true sends it starting light when they have no number. "
            "Either way the card goes out by itself and your reply is the only words they get with it." + at_home +
            " If what they sent is not an answer to that question, answer what they sent; the card keeps waiting.")


def mark_went_alone(user_id: int) -> None:
    """A first card went out with nothing around it (config.FIRST_CARD_ALONE_ENABLED). The two-line add-on framing
    and the layout line are once-ever texts keyed on these stamps; stamped here, neither arrives late with a second
    card. A later card to someone who still has not opened one keeps its one-line reminder."""
    _stamp(user_id, "card_setup_at")
    _stamp(user_id, "card_explained_at")


def send_breakdown_if_due(user_id: int, phone: str, *, setup: bool = False) -> list[str]:
    """After the first card lands: the one-line tour OFFER, once ever (+ what's next at setup)."""
    if not enabled():
        return []
    u = _user(user_id)
    if u is None or getattr(u, "card_explained_at", None):
        return []
    from sms import send_sms
    lines = BREAKDOWN_SETUP if setup else BREAKDOWN
    try:
        import goals
        if setup and not goals.food_now(u):
            # "til then, text me what u eat" to someone who is here for their workouts only
            lines = (TOUR_OFFER, SETUP_NEXT_TRAINING)
    except Exception:  # noqa: BLE001
        pass
    for line in lines:
        send_sms(phone, line, user_id=user_id, message_type=MESSAGE_TYPE)
    _stamp(user_id, "card_explained_at")
    logger.info("CARD_SETUP_BREAKDOWN_SENT user=%s setup=%s", user_id, setup)
    return list(lines)


def context_line(user) -> str | None:
    """The loop's WORKOUT CARD block. A card was sent and never opened → the extension
    isn't installed yet, and that is what 'it won't open' means (live 2026-09-24, 0/3:
    left to itself the model asked 'u on iphone?' and suggested force-quitting Messages)."""
    if not enabled():
        return None
    if getattr(user, "prefers_card_link", False) and config.CARD_LINK_FALLBACK_ENABLED:
        return ("## WORKOUT CARD\nthey get their card as a plain browser link (no extension) — their choice. "
                "set_card_delivery mode='card' switches back to the tappable in-thread card if they ask.")
    if not getattr(user, "card_setup_at", None):
        return None
    tour_note = ("\nHOW THE CARD WORKS — they were offered a walkthrough, not given one. ONLY if they ask "
                 "(confusing / how does it work / what do the numbers mean), explain in these words, "
                 "2-3 short bubbles, nothing else: " + " | ".join(TOUR))
    setup_note = ""
    if _has_planned_setup_card(getattr(user, "id", None)):
        setup_note = ("\ntheir first card is a SETUP card for their NEXT session — planned, not started; they're at "
                      "home and that is exactly right. Never tell them to start it now, never treat it as a workout "
                      "in progress. There is NOTHING to clear, cancel, or take back and nothing to apologize for: "
                      "never say 'cleared it', 'my bad', or 'sorry' about the card — 'not going to the gym rn' is "
                      "fine, the card just waits ('that's just sitting ready for later'). 'so what now' = nothing "
                      "til they lift: when they say they're heading in, that card is the one they use (say so). "
                      "Til then it's food and questions.")
    if getattr(user, "card_opened_at", None):
        return ("## WORKOUT CARD\nthey've opened a card before — the iMessage extension is installed. "
                "'won't open' now is a real glitch: say to try the tap again, and offer to take their sets by text."
                + tour_note + setup_note)
        return ("## WORKOUT CARD\nthey've opened a card before — the iMessage extension is installed. "
                "'won't open' now is a real glitch: say to try the tap again, and offer to take their sets by text.")
    return ("## WORKOUT CARD\nsent, NEVER opened on their phone — the iMessage extension isn't added yet. "
            "'it won't open' / 'nothing happens' / 'what is this' = that, not a bug: tapping the card offers "
            "the one-tap add (like GamePigeon), nothing on their home screen, they stay in Messages. Say that "
            "once. Do NOT offer the browser link unprompted — only if they push back on installing (don't want "
            "it, won't, 'can't i just…', ask for a link) → set_card_delivery mode='link'. Never troubleshoot "
            "(no 'are u on iphone', no 'restart messages' — the card only reaches iPhones)."
            + tour_note + setup_note)


def _has_planned_setup_card(user_id) -> bool:
    """A planned (never started) session with no logged sets = the setup card, waiting."""
    if not user_id:
        return False
    try:
        from models import get_session, WorkoutSession
        from workouts.session_ops import has_logged_sets
        s = get_session()
        try:
            ws = (s.query(WorkoutSession)
                  .filter(WorkoutSession.user_id == user_id, WorkoutSession.status == "planned")
                  .order_by(WorkoutSession.id.desc()).first())
            return bool(ws) and not has_logged_sets(s, ws.id)
        finally:
            s.close()
    except Exception as e:  # noqa: BLE001
        logger.info("CARD_SETUP_PLANNED_CHECK_FAILED user=%s err=%s", user_id, e)
        return False


def ask_text(user) -> str:
    lvl = (getattr(user, "experience", None) or "").strip().lower()
    return ASK_TRAINED if lvl in ("intermediate", "advanced") else ASK_NEW


def setup_card_refused(user_id: int, phone: str, session_id: int) -> None:
    """Photon refused the card during setup: one honest line, the session retired.
    Never the per-exercise texts — those are for workout time."""
    from sms import send_sms
    from models import get_session, WorkoutSession
    s = get_session()
    try:
        ws = s.get(WorkoutSession, session_id)
        if ws is not None and ws.status in ("planned", "active"):
            ws.status = "abandoned"
            s.commit()
    finally:
        s.close()
    send_sms(phone, REFUSED_LINE, user_id=user_id, message_type=MESSAGE_TYPE)
    logger.warning("CARD_SETUP_REFUSED user=%s session=%s", user_id, session_id)


def run_onboarding_setup(user_id: int, *, by_coach: bool = False) -> str:
    """The setup step at onboarding completion. Returns 'sent' (framing + card + tour
    went out), 'asked' (the first-card ask went out; the answer sends the rest through
    workouts.calibrate.handle_pending_card_reply), or 'skipped:<why>'."""
    if not enabled():
        return "skipped:flag"
    if not config.START_WORKOUT_TOOL_ENABLED:
        return "skipped:start_tool_off"
    from sms import _resolve_channel, send_sms
    if _resolve_channel(user_id) != "imessage":
        return "skipped:sms"
    from workouts.session_ops import active_session_id
    if active_session_id(user_id):
        return "skipped:open_session"
    from workouts.start import start_workout_session, NeedsAnchors, send_defaults_note
    u = _user(user_id)
    if u is None:
        return "skipped:no_user"
    try:
        # by_coach: the coach asked for the step this turn (setup_close.send_card_setup) and its reply went out
        # just before, so a first card goes alone. From the setup sweep there is no reply: the card keeps its words.
        r = start_workout_session(user_id, setup=True, by_code=not by_coach)
        send_defaults_note(user_id, r)
    except NeedsAnchors:
        send_sms(u.phone, ask_text(u), user_id=user_id, message_type=MESSAGE_TYPE)
        logger.info("CARD_SETUP_ASKED user=%s", user_id)
        return "asked"
    except ValueError as e:      # split not mapped to days, etc. — workout time handles it
        logger.info("CARD_SETUP_SKIPPED user=%s why=%s", user_id, e)
        return f"skipped:{e}"
    return "sent" if r.get("surface") == "card" else f"skipped:{r.get('surface')}"
