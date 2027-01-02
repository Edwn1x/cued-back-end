"""The check-in decision reads who it is texting (CHECKIN_READS_PERSON_ENABLED).

The check-in's standing instructions were written in October to cure a coach that stayed silent on people who
were answering it. They say so in terms that are wrong for anyone who is not:

  "DON'T RATION YOURSELF ... do NOT hold back out of fear of nagging"
  "A question YOU asked that has sat unanswered for HOURS ... is SPEAK material (nudge it ...)"
  "The longer a warranted nudge goes unsent, the MORE worth sending it is"
  "A warranted accountability nudge is almost never unwelcome"

Production read on 2026-12-16: check-ins to people silent 3 to 7 days were answered 3 times in 24; after 7
days, 0 in 17. On 2026-12-16 the person's state was added to this decision as facts and nothing changed (6 of 6
still texted someone a week silent): the instructions outranked the facts.

The founder, 2026-12-17, on quiet people: "not a 'real coach', what would a real person, not just a coach do",
and on a day 3/7/14/21 rhythm: "we could perhaps put that as a fallback but generally you have the right idea
... this is more of a social intelligence issue".

So, with the switch on:

  prompt(base)        the same instructions with the "don't ration" paragraph replaced by one that puts the person
                      first: someone answering gets everything above; a text of ours left unanswered means the
                      next needs a reason about them that is new; days of silence means a friend stops.
  context(...)        the page on them (person_page.py), their silence as counted facts, and which kinds of our
                      texts they answer.
  held(...)           the fallback, in code, as a ceiling and never a schedule: in a stretch of silence (days 3 to
                      7, 7 to 14, 14 to 21) at most one text the coach started goes. From day 21 the one text left
                      is the last message (gone_quiet.py), and with this switch on it no longer waits for six
                      unanswered texts first: the ceiling means six would never pile up (last_message_after).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger(__name__)

LAST = 21                                        # from here the one text left is the last message (gone_quiet.py)
STRETCHES = ((3, 7), (7, 14), (14, LAST), (LAST, 100_000))    # days since their last text; one text of ours at most in each
HELD_REASON = "silence_stretch_text_sent"

# The paragraph this replaces, exactly as it stands in heartbeat.HEARTBEAT_PROMPT (pinned by a test, so an edit
# there cannot quietly leave both in).
RATION = ("DON'T RATION YOURSELF. The limits on over-texting are enforced in CODE, not by you: at most one "
          "unanswered proactive nudge at a time (an anti-stack window) and a hard daily cap. You cannot over-text "
          "past those. So do NOT hold back out of fear of nagging — that is already handled. Your only job is the "
          "single judgment call: is THIS worth a text right now? Answer that honestly and act on it.")
UNWELCOME = "A warranted accountability nudge is almost never unwelcome; generic warmth"

PERSON_FIRST = """WHO YOU ARE TEXTING COMES FIRST, and it outranks everything above. Read THEIR SILENCE and TEXTS YOU STARTED below (and YOUR PAGE ON THEM, when there is one) before anything else, then decide the way a person who cares about them would, not the way a service with a schedule would.
- They answer this kind of text from you: everything above stands as written. A real gap, a win, something coming up for them is each reason enough, and fear of nagging is not a reason to hold it.
- Someone who is answering you (they texted in the last day or so) gets a short good morning on most days when MORNING OPEN is below: good morning, the weather if it matters for their day, and what today is for them (the workout, the goal, the one thing on), in a line or two. That is reason enough on its own: it needs no gap and no news. It is not for someone in a stretch of silence; the lines below still decide for them.
- You have no history with them yet: everything above stands as written.
- They are around but leave this kind unanswered (TEXTS YOU STARTED shows they rarely text after your check-ins while they keep logging, or keep picking up another kind of text): that pattern is their answer. Keep what you have for a moment they open, which is their next text or the kind of text they do answer. Do not send another of the kind they skip.
- A text you started is sitting unanswered since they last texted: another one needs a reason that is about them and is NEW since that text. Their exam was today. The thing they said they would do is due. They asked you to follow up. The same gap standing a day longer is not new, and a question of yours they did not answer is not an open thread to nudge.
- Days of silence with several texts of yours unanswered: a friend stops and lets them come back. Stay silent unless something of theirs lands that a friend would not let pass, and then it is one short line about that and only that: it asks nothing of them and does not bring training, food or the plan back up.
In a stretch of their silence nothing goes because time has passed, and being asked is not a reason: you are asked now and then whether anything is worth saying, and for someone silent "no" is the usual answer. The limits in code (one unanswered nudge at a time, a daily cap, one text at most in a stretch of silence) are a ceiling, not a target."""


def on_trial(user) -> bool:
    """On the founder's trial list (config.PERSON_FIRST_TRIAL_USER_IDS). Takes a user or an id."""
    uid = getattr(user, "id", user)
    return uid is not None and uid in (getattr(config, "PERSON_FIRST_TRIAL_USER_IDS", None) or ())


def enabled(user=None) -> bool:
    """On for everyone (the switch), or for this person (the trial list)."""
    return bool(getattr(config, "CHECKIN_READS_PERSON_ENABLED", False)) or (user is not None and on_trial(user))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def prompt(base: str) -> str:
    """The check-in's instructions with the person put first. Unchanged when the paragraph it replaces is gone."""
    if RATION not in base:
        logger.warning("CHECKIN_PERSON_PROMPT_DRIFT the paragraph to replace is no longer in the instructions")
        return base + "\n\n" + PERSON_FIRST
    return base.replace(RATION, PERSON_FIRST).replace(UNWELCOME, "Generic warmth")


def silence(session, user, now: datetime | None = None, *, view: bool = False) -> dict | None:
    """Their silence, counted: when they last texted, and the texts Cued started since (reminders and pings they
    set up themselves are not counted). None for someone who has never texted.

    `view`: count from the one view of what went out (went_out.py) instead of the UNASKED list. The ceiling (held)
    asks for it where SENT_VIEW_GATES_ENABLED is on; what the check-in is shown (silence_block) still counts the
    list, so its words do not change with this switch."""
    from models import Message
    from person_page import THEIR_OWN, UNASKED
    now = now or _utcnow()
    last_in = (session.query(Message.created_at).filter(Message.user_id == user.id, Message.direction == "in")
               .order_by(Message.created_at.desc()).first())
    if not last_in or not last_in[0]:
        return None
    import went_out
    if view:
        # The one view (went_out.py): every text the coach started on its own that reached them, by its type or by
        # the job that sent it, less what they set up themselves. Adds what the list below did not know: a check-in
        # sent as a poll, a gym beat other than the quiet-gym one, a setup step, a reminders notice; and a macros
        # card counts only when a job sent it, not when they asked for it.
        _, sent = went_out.since_last_inbound(session, user.id)
        rows = [s for s in sent if s.started and not s.their_own]
        names = [UNASKED.get(s.message_type or "") or s.kind for s in rows]
    else:
        rows = (session.query(Message.message_type, Message.created_at)
                .filter(Message.user_id == user.id, Message.direction == "out", Message.created_at > last_in[0],
                        Message.message_type.in_([k for k in UNASKED if k not in THEIR_OWN]))
                .order_by(Message.created_at).all())
        names = [UNASKED[r.message_type] for r in rows]
    kinds: dict[str, int] = {}
    for name in names:
        kinds[name] = kinds.get(name, 0) + 1
    days = (now - last_in[0]).total_seconds() / 86400.0
    stretch = next(((a, b) for a, b in STRETCHES if a <= days < b), None)
    in_stretch = 0
    if stretch:
        start = last_in[0] + timedelta(days=stretch[0])
        in_stretch = sum(1 for r in rows if _at(r) and _at(r) >= start)
    return {"last_in": last_in[0], "days": days, "started": len(rows), "kinds": kinds, "stretch": stretch,
            "in_stretch": in_stretch}


def _at(r):
    """When a counted text went: a row (created_at) or a went_out.Sent (at)."""
    return getattr(r, "created_at", None) or getattr(r, "at", None)


def held(session, user, now: datetime | None = None) -> str | None:
    """The fallback ceiling: a text the coach started has already gone in this stretch of their silence."""
    if not enabled(user):
        return None
    try:
        import went_out
        s = silence(session, user, now, view=went_out.gates_on(user))
        if s and s["stretch"] and s["in_stretch"] >= 1:
            if s["stretch"][0] >= LAST:
                import gone_quiet
                if gone_quiet.due(session, user, now):       # the last message is still owed: let the tick send it
                    return None
            return HELD_REASON
    except Exception as e:  # noqa: BLE001 — a guard must never break the tick
        logger.warning("CHECKIN_PERSON_HELD_FAILED user=%s err=%s", getattr(user, "id", None), e)
    return None


def last_message_after(default: int, user=None) -> int:
    """How many unanswered texts the last message waits for: one with this on for them, the setting otherwise."""
    return 1 if enabled(user) else default


def _ago(days: float) -> str:
    if days < 1:
        hours = int(days * 24)
        return "under an hour ago" if hours < 1 else f"{hours} hour{'' if hours == 1 else 's'} ago"
    return f"{int(days)} day{'' if int(days) == 1 else 's'} ago"


def silence_block(session, user, now: datetime | None = None) -> str:
    s = silence(session, user, now)
    if s is None:
        return ""                                    # no history: nothing to count, and nothing to read into it
    lines = [f"- They last texted {_ago(s['days'])}."]
    if s["started"]:
        what = ", ".join(f"{n} {k}{'s' if n > 1 and not k.endswith('s') else ''}" for k, n in s["kinds"].items())
        lines.append(f"- Since then you have started {s['started']} text{'' if s['started'] == 1 else 's'} "
                     f"({what}). None has been answered.")
    else:
        lines.append("- You have started no text since then.")
    if s["stretch"] and s["stretch"][0] >= LAST:
        lines.append(f"- They have been silent {LAST} days or more. The one text left is your last message, and it "
                     "is not this decision's to send.")
    elif s["stretch"]:
        a, b = s["stretch"]
        lines.append(f"- This is days {a} to {b} of their silence. At most one text of yours goes in this stretch, "
                     "and none is owed.")
    lines.append("- Reminders and pings they set up themselves are not counted here.")
    return "## THEIR SILENCE (counted by code)\n" + "\n".join(lines)


def context(user, session, now: datetime | None = None) -> str:
    """What the decision reads first, counted by code: their silence, and what happened after each kind of text
    Cued started. The page on them is not added here: it reaches the check-in the way it reaches a reply, through
    build_loop_context, and only for people it is shown for (person_page.shown). An audit of 14 real pages on
    2026-12-22 found "not welcome" lines built on miscounts, so the check-in for everyone runs on the counts alone."""
    import person_page
    parts = []
    for name, fn in (("silence", lambda: silence_block(session, user, now)),
                     ("ledger", lambda: person_page.unasked_ledger(session, user, now))):
        try:
            block = fn()
            if block:
                parts.append(block)
        except Exception as e:  # noqa: BLE001
            logger.warning("CHECKIN_PERSON_CONTEXT_FAILED user=%s part=%s err=%s", user.id, name, e)
    return "\n\n".join(parts)
