"""One page on each person, rewritten every night (PERSON_PAGE_ENABLED).

What the coach knows about a person is spread over a dozen places, each written by a different job: saved facts,
a rolling summary, lessons, training decisions, a style note, flags. They disagree, they only grow, and a wrong
line stays for good:

  2026-12-15 (user 108)  the rolling summary recorded a "5:30pm poll" that never existed (it read UTC as local).
                         The bug was fixed; the line is still in her summary and was read back two days later.
  2026-12-14 to 12-16    the lesson writer added 26 lessons in a day and a half: a list, not a read of anyone.

The founder, 2026-12-17, after reading how another assistant keeps one short page on him that it rewrites each
night ("who this user is and how to act for them", what he wants to hear about unasked, each line marked as said
or inferred): go on the build. So each night, for anyone whose thread moved, the coach rewrites one page from the
thread itself:

  HOW TO COACH THEM            who they are, how they talk, how much they know, who makes the calls
  HEALTH                       what bears on their health and is not theirs alone to wave off (added 2026-12-24)
  BOUNDARIES                   what not to do with this person
  WHAT WE GOT WRONG            a miss and what to do instead
  TEXTS THEY DIDN'T ASK FOR    which are welcome, which are not, and when
  NOT KNOWN YET                what the coach might assume and should not

The page describes the person. How hard to push, and every other principle, stays in the coach's own guidance,
said once; the page says who is in front of it. Anything about what they want is marked (said, date) or
(inferred, dates): silence on its own is never a lasting preference.

It is built from the thread and from counts code can make (which kinds of unasked text they answered), never from
the older notes that went stale. Yesterday's page is handed back so what still holds carries forward.

HEALTH was added after an audit of 14 real pages on 2026-12-22: pages said "she makes the calls, help her do it
her way" for people whose threads held a doctor-managed condition, runs of days under 700 calories, and in one case
words about harming herself, and had nowhere to put any of it. The founder, 2026-12-24: "do this".

Shadow first: pages are written and shown in the admin console. The coach does not read them until
PERSON_PAGE_SHOWN_ENABLED, after the founder has read a few.

  write(user_id)            tonight's page for one person, or None (nothing moved, or the page failed its checks)
  write_all()               the nightly pass
  latest(session, user_id)  the newest page row
  context_block(user, s)    the page as the coach would read it (only when shown)
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger(__name__)

SECTIONS = ("HOW TO COACH THEM", "HEALTH", "BOUNDARIES", "WHAT WE GOT WRONG", "TEXTS THEY DIDN'T ASK FOR", "NOT KNOWN YET")
NO_HEALTH = "Nothing in the thread."
TARGET_WORDS = 300         # what the page is asked for
MAX_WORDS = 400            # asked for 300 (real pages come back near 330); over this it is asked once to cut
FIRST_THREAD = 300         # messages read for a first page
OVERLAP = 30               # earlier messages re-read on a rewrite, for context
MAX_THREAD_CHARS = 70_000
LINE_CHARS = 500
KEEP_PAGES = 30            # per person
LEDGER_DAYS = 14
ANSWER_HOURS = 6
NO_REPLY_ASKED = ("nightly_recap", "stat_card_progress", "stat_card_macros", "workout_review", "pings_stopped",
                  "last_message", "reminder", "water_reminder")       # kinds that ask the person for nothing

# Texts Cued starts on its own, by the name the coach would use. A kind not listed here is a reply.
UNASKED = {
    "heartbeat": "check-in",
    "nightly_recap": "nightly recap",
    "sunday_review": "Sunday review",
    "gym_dead": "quiet-gym nudge",
    "follow_up": "follow-up on something they said they'd do",
    "workout_review": "note after a workout",
    "stat_card_progress": "progress card",
    "stat_card_macros": "macros card",
    "connect_offer": "offer to connect something",
    "water_offer": "offer of water pings",
    "onboarding_nudge": "setup nudge",
    "onboarding_nudge_more": "setup nudge",
    "last_message": "last message before going silent",
    # They set these up themselves.
    "reminder": "reminder they asked for",
    "water_reminder": "water ping they turned on",
    "reminder_checkin": "check on a reminder they asked for",
    "pings_stopped": "notice that their pings were paused",
}
THEIR_OWN = ("reminder", "water_reminder", "reminder_checkin", "pings_stopped")

SYSTEM = """You keep one page on a person you coach by text (training and food). You read this page before every reply and before every text you start on your own. Tonight you rewrite it.

Write it from the thread below and nothing else. The thread is the record. Yesterday's page, when there is one, is your own earlier read: keep what still holds, fix what the thread has since shown to be wrong, drop what no longer matters. If something is not in the thread or on yesterday's page, it goes under NOT KNOWN YET or nowhere. Never guess.

Write who this person is, so that you act well with them. Not a log of what happened, and not rules for yourself in general: how hard to push, how to word things, and every other principle of yours lives elsewhere. This page says who is in front of you. For who makes the calls, describe them: do they ask to be led, or do they decide and want help doing it their way, and how much do they know? Say what you saw, not what you should therefore do.

Anything about what they want carries a mark: (said, MM-DD) when they said it outright, or (inferred, MM-DD to MM-DD) when you are reading it from what they did. (said) is for their own typed words, and only as far as those words go: "not gonna finish the rice" at one lunch is not "he leaves rice"; "not rn" is not "never"; a tap on a poll or a thumbs-up on your text is something they did, so it is (inferred). One time is one time: write it as that day's event, not as a habit, until it has happened again. A text they did not answer tells you little on its own; several of the same kind unanswered while they keep answering other things tells you something. "Not welcome" needs one of two things: they said so, or a kind of text that asks them something went out several times on days they were texting you and they never picked it up. It is never for a kind that asks for no reply (a recap, a card), never from a stretch when they were silent across the board (exams, travel, being ill), and never for something they asked for or that their goal depends on. When you cannot tell, write "not clear yet". A line here is read before texts go out to them, so a wrong "not welcome" makes you go quiet on someone who wanted to hear from you. Silence on its own is never a lasting preference, so an inference stays marked as one.

Do not record what is sent on a schedule, what tools or features exist, their numbers for today, or anything that changes by the hour. Do not record a reminder or ping as something they want unless they asked for it.

Plain words, short sentences. At most 300 words in total. Use exactly these six headings, each on its own line, in this order:

HOW TO COACH THEM
One short paragraph: who they are, what they came for, how they talk, how much they know, who makes the calls. "Makes their own calls" is about how they train and eat day to day. It never reaches what is under HEALTH: when there is something there, say in this paragraph where their call stops.

HEALTH
What in the thread bears on their health and is not theirs alone to wave off: something a doctor is managing, an injury, a medication, a run of days on very little food, a goal weight or a pace of loss that would hurt them, words about harming themselves or hating their body. Up to 4 bullets. Each says what they said or what the log shows, with its date, as fact. No diagnosis and no label of your own: "three days under 700 cal (12-15 to 12-18)", never a name for a condition they did not use. Keep a line here for as long as it could still matter, even when they have not raised it again. An ordinary cut, one missed meal, a hard week, soreness or a joke is not health: most people have nothing here, and then the section is exactly "Nothing in the thread." Nothing on this page, no boundary and no "not welcome", stops you from following up on what is in this section.

BOUNDARIES
Up to 4 bullets: things not to do with this person, each with its mark. Each one has to leave you able to do the job they came for: "don't set his loads from a guess" is a boundary; "build loads only from numbers he gives" would leave him with no plan.

WHAT WE GOT WRONG
Up to 4 bullets: a miss of yours in the thread, and what to do instead from now on. Leave out a miss that was a fault in the app and not in how you coached. "Nothing yet." when there is none.

TEXTS THEY DIDN'T ASK FOR
Welcome: which kinds, with the mark.
Not welcome: which kinds, with the mark.
When: the hours they are around, taken only from the times on their own texts in the thread (the earliest and the latest you can see).

NOT KNOWN YET
Up to 3 bullets: things you might assume about them and should not."""


def enabled() -> bool:
    return bool(getattr(config, "PERSON_PAGE_ENABLED", False))


def shown(user=None) -> bool:
    """The coach reads the page: for everyone (the switch), or for this person (the trial list)."""
    if not enabled():
        return False
    if bool(getattr(config, "PERSON_PAGE_SHOWN_ENABLED", False)):
        return True
    uid = getattr(user, "id", user)
    return uid is not None and uid in (getattr(config, "PERSON_FIRST_TRIAL_USER_IDS", None) or ())


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def latest(session, user_id: int):
    from models import PersonPage
    return (session.query(PersonPage).filter(PersonPage.user_id == user_id)
            .order_by(PersonPage.id.desc()).first())


def _kind(m) -> str:
    if m.direction == "in":
        return "them"
    name = UNASKED.get(m.message_type or "")
    return f"you, unasked ({name})" if name else "you"


def thread(session, user, after_id: int | None = None) -> tuple[str, int | None]:
    """The thread, oldest first, each line dated in their time and saying who wrote it and, for a text Cued started,
    what kind it was. After a page exists: what came since, with a little before it. Returns (text, last message id)."""
    from models import Message
    from timefmt import resolve_tz
    tz = resolve_tz(user)
    q = session.query(Message).filter(Message.user_id == user.id, Message.message_type != "reaction")
    if after_id:
        new = q.filter(Message.id > after_id).order_by(Message.id.desc()).limit(FIRST_THREAD).all()
        old = q.filter(Message.id <= after_id).order_by(Message.id.desc()).limit(OVERLAP).all()
        rows = (new + old)[::-1]
    else:
        rows = q.order_by(Message.id.desc()).limit(FIRST_THREAD).all()[::-1]
    lines, size = [], 0
    for m in reversed(rows):                                  # newest first, so the cap drops the oldest
        when = (m.created_at.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%m-%d %a %-I:%M%p").lower()
                if m.created_at else "")
        line = f"{when} {_kind(m)}: {' '.join((m.body or '').split())[:LINE_CHARS]}"
        size += len(line) + 1
        if size > MAX_THREAD_CHARS:
            break
        lines.append(line)
    return "\n".join(reversed(lines)), (rows[-1].id if rows else None)


def unasked_ledger(session, user, now: datetime | None = None) -> str:
    """Counted by code: of each kind of text Cued started in the last LEDGER_DAYS, how many went and after how many
    they texted within ANSWER_HOURS. Said as what happened, not as "answered": a later text is not always an answer,
    and a recap or a card asks for none. The coach reads what it means.

    An audit of 14 real pages on 2026-12-22 found the first version (a 3-hour window, the word "answered") behind
    most wrong "not welcome" lines: someone who answers an 8am check-in at noon read as never answering."""
    from models import Message
    now = now or _utcnow()
    since = now - timedelta(days=LEDGER_DAYS)
    rows = (session.query(Message.direction, Message.message_type, Message.created_at)
            .filter(Message.user_id == user.id, Message.created_at >= since)
            .order_by(Message.created_at).all())
    ins = [r.created_at for r in rows if r.direction == "in" and r.created_at]          # a tapback from them counts
    counts: dict[str, list[int]] = {}
    for r in rows:
        name = UNASKED.get(r.message_type or "") if r.direction == "out" else None
        if not name or not r.created_at:
            continue
        c = counts.setdefault(name, [0, 0])
        c[0] += 1
        if any(r.created_at < t <= r.created_at + timedelta(hours=ANSWER_HOURS) for t in ins):
            c[1] += 1
    if not counts:
        return ""
    asks_nothing = {UNASKED[k] for k in NO_REPLY_ASKED}
    lines = [f"- {name}: {sent} sent; they texted within {ANSWER_HOURS} hours after {ans}"
             + (" (this kind asks for no reply, so silence after it says nothing)" if name in asks_nothing else "")
             for name, (sent, ans) in sorted(counts.items(), key=lambda kv: -kv[1][0])]
    days_in = len({t.date() for t in ins})
    return (f"## TEXTS YOU STARTED, LAST {LEDGER_DAYS} DAYS (counted by code)\n" + "\n".join(lines)
            + f"\nThey texted you on {days_in} of those {LEDGER_DAYS} days.")


def due(session, user, page) -> bool:
    """A page is rewritten when a text has gone either way since it was written."""
    from models import Message
    q = session.query(Message.id).filter(Message.user_id == user.id, Message.message_type != "reaction")
    if page is None:
        return q.filter(Message.direction == "in").first() is not None     # someone who has texted at least once
    return q.filter(Message.id > (page.last_message_id or 0)).first() is not None


_MARK_RE = re.compile(r"\((?:said|inferred)[^)]*\)", re.IGNORECASE)


def shaped(text: str | None) -> str | None:
    """The page with its headings tidied, or None when one of the five is missing or out of order."""
    body = (text or "").strip()
    if not body:
        return None
    names = "|".join(re.escape(s) for s in SECTIONS)
    # A heading with its first words on the same line ("HEALTH: Nothing in the thread.") is put on its own line.
    body = re.sub(r"^[#* \t]*(" + names + r")\**[ \t]*[:\u2014-][ \t]*\**[ \t]*(\S.*)$", lambda m: m.group(1).upper() + "\n" + m.group(2),
                  body, flags=re.MULTILINE | re.IGNORECASE)
    body = re.sub(r"^[#* \t]*(" + "|".join(re.escape(s) for s in SECTIONS) + r")[*: \t]*$",
                  lambda m: m.group(1).upper(), body,
                  flags=re.MULTILINE | re.IGNORECASE)
    at = -1
    for s in SECTIONS:
        m = re.search(r"^" + re.escape(s) + r"$", body, flags=re.MULTILINE | re.IGNORECASE)
        if not m or m.start() < at:
            return None
        at = m.start()
    return body


def valid(text: str | None) -> str | None:
    """The page as it will be saved, or None: all six headings in order, and not over MAX_WORDS."""
    body = shaped(text)
    return body if body is not None and len(body.split()) <= MAX_WORDS else None


def _ask(user, session, page, now: datetime) -> tuple[str, int | None]:
    from timefmt import resolve_tz
    # A page from before HEALTH (or any older shape) is rewritten from the whole thread once, not only from what came
    # since: something said weeks ago that belongs under HEALTH was never on that page to be carried forward.
    reread = page is not None and shaped(page.body) is None
    text, last_id = thread(session, user, after_id=(page.last_message_id if page is not None and not reread else None))
    local = now.replace(tzinfo=timezone.utc).astimezone(resolve_tz(user))
    parts = [f"Their name: {user.name or 'not given'}. Tonight is {local.strftime('%A %m-%d')}, their time."]
    if page is not None and (page.body or "").strip():
        parts.append(f"## YESTERDAY'S PAGE (your own earlier read)\n{page.body.strip()}")
    ledger = unasked_ledger(session, user, now)
    if ledger:
        parts.append(ledger)
    head = ("## THE THREAD SINCE THEN (oldest first, with a little from before)" if page is not None and not reread
            else "## THE THREAD (oldest first)")
    parts.append(f"{head}\n{text}")
    if page is not None and (page.words or 0) > TARGET_WORDS:
        # Five nights in production, 2026-12-18 to 12-22: the average page went from 314 to 342 words and its marks
        # from 4.6 to 7.9. A rewrite was adding more than it dropped.
        parts.append(f"Yesterday's page ran to {page.words} words. Rewriting is not adding: tonight's page is "
                     f"{TARGET_WORDS} words or fewer (HEALTH is the one section never cut to make room). Whatever is new takes the place of what now matters least: "
                     "a miss already fixed, a detail that would not change how you act, a line that says twice what "
                     "another says. One mark per line is enough.")
    parts.append("Write the page.")
    return "\n\n".join(parts), last_id


def _call(user_id: int, instruction: str) -> str | None:
    from agent_loop import _join_text
    from cost_tracking import track
    from llm_client import make_client
    model = getattr(config, "PERSON_PAGE_MODEL", None) or config.AGENT_LOOP_MODEL
    resp = make_client().messages.create(model=model, max_tokens=4000, system=SYSTEM,
                                         thinking={"type": "adaptive"}, output_config={"effort": "medium"},
                                         messages=[{"role": "user", "content": instruction}])
    try:
        track(user_id, "person_page.write", model, resp)
    except Exception as e:  # noqa: BLE001
        logger.warning("PERSON_PAGE_COST_TRACK_FAILED user=%s err=%s", user_id, e)
    if getattr(resp, "stop_reason", None) == "max_tokens":
        logger.warning("PERSON_PAGE_TRUNCATED user=%s", user_id)
        return None
    return (_join_text(resp.content) or "").strip() or None


def write(user_id: int, now: datetime | None = None, *, force: bool = False) -> str | None:
    """Tonight's page for one person. None when nothing moved since the last one, or the page failed its checks
    (yesterday's stays)."""
    from models import PersonPage, User, get_session
    now = now or _utcnow()
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is None:
            return None
        page = latest(session, user_id)
        if not force and not due(session, user, page):
            return None
        instruction, last_id = _ask(user, session, page, now)
        if last_id is None:
            return None
        raw = _call(user_id, instruction)
        body = valid(raw)
        if body is None and shaped(raw) is not None:           # right shape, too long: asked once to cut it
            n = len(shaped(raw).split())
            logger.info("PERSON_PAGE_TOO_LONG user=%s words=%s; asking for a cut", user_id, n)
            body = valid(_call(user_id, f"{instruction}\n\n## YOUR PAGE, WHICH RAN TO {n} WORDS\n{shaped(raw)}\n\n"
                                        "Cut it to 300 words or fewer. Keep the six headings, everything under HEALTH, and "
                                        "the marks. Drop "
                                        "the lines that would change least about how you act with them. Reply with "
                                        "only the page."))
        if body is None:
            logger.warning("PERSON_PAGE_REFUSED user=%s (missing a heading, or too long); the last page stays", user_id)
            return None
        session.add(PersonPage(user_id=user_id, body=body, words=len(body.split()), last_message_id=last_id,
                               marks=len(_MARK_RE.findall(body))))
        session.commit()
        old = (session.query(PersonPage.id).filter(PersonPage.user_id == user_id)
               .order_by(PersonPage.id.desc()).offset(KEEP_PAGES).all())
        if old:
            session.query(PersonPage).filter(PersonPage.id.in_([o.id for o in old])).delete(synchronize_session=False)
            session.commit()
        logger.info("PERSON_PAGE_WRITTEN user=%s words=%s first=%s", user_id, len(body.split()), page is None)
        return body
    except Exception as e:  # noqa: BLE001 — a page must never cost the night's other jobs
        session.rollback()
        logger.warning("PERSON_PAGE_FAILED user=%s err=%s", user_id, e)
        return None
    finally:
        session.close()


def write_all() -> int:
    """The nightly pass: everyone active whose thread moved. Returns how many pages were written."""
    if not enabled():
        return 0
    from models import User, get_session
    session = get_session()
    try:
        ids = [u.id for u in session.query(User.id).filter(User.active.is_(True)).all()]
    finally:
        session.close()
    n = 0
    for uid in ids:
        if write(uid):
            n += 1
    logger.info("PERSON_PAGE_NIGHT wrote=%s of=%s", n, len(ids))
    return n


def context_block(user, session) -> str:
    """The page as the coach reads it. Empty until PERSON_PAGE_SHOWN_ENABLED, and when there is no page yet."""
    if not shown(user):
        return ""
    try:
        from timefmt import resolve_tz
        page = latest(session, user.id)
        if page is None or not (page.body or "").strip():
            return ""
        when = page.created_at.replace(tzinfo=timezone.utc).astimezone(resolve_tz(user)).strftime("%a %m-%d")
        return (f"## YOUR PAGE ON THEM (your own read, rewritten {when}; what they say now wins over it)\n"
                f"{page.body.strip()}")
    except Exception as e:  # noqa: BLE001
        logger.warning("PERSON_PAGE_BLOCK_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return ""
