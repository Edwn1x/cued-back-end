"""
The Sunday sit-down (build plan step 4.3).

Founder, 2026-12-04: "the sunday recap, since its a bigger recap, should be like a sit-down
session with a real coach, so it should ask something like 'hey got 10 minutes to talk about
this'" ... "on the 'no' response, the coach shouldnt just dry send the card but also be like 'ok
well heres your week at a glance for whenever you feel like reviewing it' ... something small,
clear, brief, and direct".

sweep() runs every few minutes:
  - Sunday afternoon (their time), once a week, for someone whose goal has been on file at least
    MIN_GOAL_AGE_DAYS: a poll, "got 10 min to go over ur week?" (in words when the poll cannot go)
  - four hours on with no text from them: one line and the week card, from code. No line, no card.

Their answer is a normal coach turn; the block below (reply turns only) says how to take it:
  - yes   → the review, a few texts, ending with next week's target on the goal
            (update_goal_milestones; that is what marks the review done)
  - later → sunday_review_answer(later, when): it comes back then
  - no    → sunday_review_answer(no), then one small line that fits what they said and the card

State: users.features_introduced["sunday_review"] = {week, asked_at, status, later_at, card_at}.
SUNDAY_REVIEW_ENABLED off (or goals off) = nothing here runs.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import config
import went_out

logger = logging.getLogger("cued.sunday")

KEY = "sunday_review"
MESSAGE_TYPE = "sunday_review"
POLL_TITLE = "Got 10 min to go over your week?"
POLL_OPTIONS = ["Yeah", "Later today", "Not this week"]
WORDS = f"{POLL_TITLE} Say yeah, later, or not this week"
ASK_WINDOW_LOCAL = (16, 19)                  # the ask goes between 4 and 7pm their time
NO_ANSWER_AFTER = timedelta(hours=4)
NO_FALLBACK_LINE = "All good. Here's your week at a glance for whenever you feel like looking"
ASK_LAPSES_AFTER = timedelta(hours=30)
MIN_GOAL_AGE_DAYS = 4


def enabled() -> bool:
    if not getattr(config, "SUNDAY_REVIEW_ENABLED", False):
        return False
    import goals
    return goals.enabled()


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


def _t(value) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if value else None
    except Exception:  # noqa: BLE001
        return None


def state(user) -> dict:
    f = getattr(user, "features_introduced", None)
    s = (f or {}).get(KEY) if isinstance(f, dict) else None
    return dict(s) if isinstance(s, dict) else {}


def _save(user_id: int, st: dict) -> None:
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        u = session.get(User, user_id)
        if not u:
            return
        f = dict(u.features_introduced) if isinstance(u.features_introduced, dict) else {}
        f[KEY] = st
        u.features_introduced = f
        flag_modified(u, "features_introduced")
        session.commit()
    finally:
        session.close()


def _local(user, now: datetime) -> datetime:
    from timefmt import resolve_tz
    return now.replace(tzinfo=timezone.utc).astimezone(resolve_tz(user))


def _eligible(user, now: datetime) -> bool:
    import goals
    if not enabled() or (user.onboarding_step or 0) < 3 or not user.active or getattr(user, "opted_out", False):
        return False
    g = goals.get(user)
    if not g:
        return False
    set_at = _t(g.get("set_at"))
    return set_at is None or now - set_at >= timedelta(days=MIN_GOAL_AGE_DAYS)


def _this_sunday(user, now: datetime):
    local = _local(user, now)
    return local.date() if local.weekday() == 6 else None


def _open(st: dict, now: datetime) -> bool:
    """The ask is on the floor: asked recently and not settled, or a 'later' whose time has come."""
    asked = _t(st.get("asked_at"))
    if not asked or now - asked > ASK_LAPSES_AFTER:
        return False
    if st.get("status") == "asked":
        return True
    later = _t(st.get("later_at"))
    return st.get("status") == "later" and later is not None and now >= later


def settle(user_id: int, now: datetime | None = None) -> None:
    """Mark the review done once the goal was reviewed after the ask (update_goal_milestones)."""
    import goals
    from models import get_session, User
    session = get_session()
    try:
        u = session.get(User, user_id)
        if not u:
            return
        st, g = state(u), goals.get(u) or {}
    finally:
        session.close()
    asked, reviewed = _t(st.get("asked_at")), _t(g.get("reviewed_at"))
    if st.get("status") in ("asked", "later") and asked and reviewed and reviewed > asked:
        st["status"] = "done"
        _save(user_id, st)
        logger.info("SUNDAY_REVIEW_DONE user=%s", user_id)
        try:
            import commitments                       # a "later" for it is moot now
            commitments.close_by_source(user_id, LEDGER_SOURCE, "the sit-down happened before the time came")
        except Exception:  # noqa: BLE001
            pass


def own_promises(user, session, now: datetime | None = None) -> list[str]:
    """What the coach said it would come back to and has not yet, as the lines OPEN COMMITMENTS shows them.

    Founder, 2026-12-27, on a coach promise to "review the 1,400-1,500 cal week" that was due three hours after
    the same week's sit-down began: "that should be folded into this current sit down session and removed from
    later". Code cannot tell which promise a sit-down covers, so the coach is shown them next to the sit-down
    and closes the ones it covers. The sit-down's own "later" is not one of them: it is the sit-down."""
    if session is None or not getattr(config, "SUNDAY_REVIEW_FOLDS_PROMISES_ENABLED", True):
        return []
    try:
        import commitments
        if not commitments.enabled():
            return []
        now = now or _utcnow()
        tz = commitments._tz(user)
        out = []
        for r in commitments.open_items(user.id, session):
            if r.who != "coach" or r.source == LEDGER_SOURCE:
                continue
            if r.due_at is None:
                due = "no time set"
            else:
                due = ("was due " if r.due_at <= now else "due ") + commitments._when(r.due_at, tz, now)
            out.append(f"[c{r.id}] {r.what} ({due})")
        return out
    except Exception as e:  # noqa: BLE001 — the sit-down still runs without it
        logger.warning("SUNDAY_REVIEW_PROMISES_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return []


def folded_promises(user, session) -> list[str]:
    """What the coach said it would come back to and closed since this sit-down's ask went out. Once closed, a
    promise is off OPEN COMMITMENTS, and with it what it promised to look at ("weight trend and intake"): this
    keeps that in front of the coach until the sit-down is done."""
    if session is None or not getattr(config, "SUNDAY_REVIEW_FOLDS_PROMISES_ENABLED", True):
        return []
    try:
        import commitments
        from models import Commitment
        asked = _t(state(user).get("asked_at"))
        if not commitments.enabled() or asked is None:
            return []
        rows = (session.query(Commitment)
                .filter(Commitment.user_id == user.id, Commitment.who == "coach", Commitment.status == "done",
                        Commitment.closed_at.isnot(None), Commitment.closed_at >= asked)
                .order_by(Commitment.closed_at, Commitment.id).all())
        return [r.what for r in rows if r.source != LEDGER_SOURCE]
    except Exception as e:  # noqa: BLE001 — the sit-down still runs without it
        logger.warning("SUNDAY_REVIEW_FOLDED_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return []


def _promises_part(promises: list[str] | None, folded: list[str] | None = None) -> str:
    out = ""
    if promises:
        out += ("Still open from before, what you said you'd come back to: " + "; ".join(promises) + ". If they say "
                "yes, the sit-down is where a look back at their week happens, so one of these that is about their "
                "week or how they are doing is now part of this sit-down, not a separate thing for later. Close it "
                "(close_commitment, as done and not dropped, since the review is happening here; say it is folded "
                "into the sit-down) in this reply, not at the end, and cover what it promised over the sit-down's "
                "texts. Left open, it goes off on its own at its time as a second review of the same week. One that "
                "is about something else stays open.\n")
    if folded:
        out += ("Closed since this sit-down began, so it will not come back on its own: " + "; ".join(folded) + ". "
                "If it was folded into the sit-down, this is the only place it happens now: go over each thing it "
                "promised as part of the sit-down, before you set next week's target.\n")
    return out


def poll_follows_reply(user_id: int, now: datetime | None = None) -> bool:
    """A poll the coach sends while a sit-down is open goes out after its reply, not before it: the poll is the
    confirm at the end of the coach's read (agent_tools.handle_send_poll)."""
    if not enabled() or not getattr(config, "SUNDAY_REVIEW_LANDS_ENABLED", True):
        return False
    from models import get_session, User
    session = get_session()
    try:
        u = session.get(User, user_id)
        return bool(u) and _open(state(u), now or _utcnow())
    finally:
        session.close()


def _yes_part(standing: str | None) -> str:
    """How a yes is run. Production 2026-12-27 (user 110): the sit-down as first written ("one question at a time…
    propose it, and when they agree") ran to nine questions in fifty minutes, followed her from the week into sweets
    and then reminders, and stopped when she stopped typing: next week's target never saved, the weight never
    mentioned, no recap. Its one proposal sat at the end of a bubble and was passed over. The founder finished it by
    hand, and this is the shape of what he sent: the work she did, what stays, what the numbers mean, the number,
    the one action from her own habits with the pattern as its reason, a short list of everything agreed, and the
    confirm as a poll."""
    where = f"own words{(' (' + standing + ')') if standing else ''}"
    if not getattr(config, "SUNDAY_REVIEW_LANDS_ENABLED", True):
        return (
            "- yes → run it like a sit-down with a real coach: a few texts, one question at a time. Your FIRST reply is "
            "about the week itself, nothing else (no small talk, no other setup question): say where it stands in your "
            f"{where} and ask how it went or what got in the way. A day "
            "with nothing logged is unknown: ask, don't assume. Name one thing that went right before what "
            "didn't. Over the next few texts, one at a time, cover what the founder covers in his weekly check-ins: "
            "the measure you agreed with them, if there is one (the jeans, a waist, their lifts: ask for this week's "
            "reading), what you noticed from their logs across the week (a pattern, not a single day), and what you "
            "change, if anything: a week that worked is kept as it was. Then next week's target, "
            "sized from what they actually did: propose it, and when they agree, close the review. End by calling "
            "update_goal_milestones(week_target=…, note=…), with focus/approach too if what they are working on should "
            "change. If the destination itself should change, ask, then set_goal.\n")
    return (
        "- yes → run it like a sit-down with a real coach. It has two halves, and you are the one who lands it.\n"
        "  LISTEN FIRST, briefly. Your FIRST reply is about the week itself, nothing else (no small talk, no other "
        f"setup question): say where it stands in your {where}, name one thing that went right, and ask how it went "
        "or what got in the way. A day with nothing logged is unknown: ask, don't assume. After that, at most two "
        "more questions in the whole sit-down, and only ones whose answer changes what you will tell them: this "
        "week's reading of the measure you agreed with them (the jeans, a waist, their lifts), or what was behind a "
        "pattern you see. If they take the talk somewhere else (a craving, a reminder they want), help with that, "
        "then come back: a sit-down is not over because the talk moved on, it is over when you have closed it.\n"
        "  THEN YOUR READ, in one reply, as statements, not questions. You have watched their week, so you "
        "prescribe; do not ask permission for each piece. Each numbered part below is its own short bubble: put a "
        "line of --- between them (a blank line does not make a new bubble; two very short parts can share one). "
        "In this order: "
        "(1) the work they did this week, in specifics. "
        "(2) What stays as it is, starting with what they are proud of. "
        "(3) What the numbers mean: the measure you agreed with them, and, where one number is stuck while another "
        "moved, what that may be and what they will see in a few weeks if the things they control hold. "
        "(4) What changes, if anything: a week that worked is kept as it was, and you say so. A number that changes "
        "is said plainly, from and to, sized from what they actually did. "
        "(5) The ONE new action for next week, built from foods and routines they already have, with the pattern "
        "in their log that is the reason for it. "
        "(6) A short list of everything agreed in this conversation, what was settled along the way included. "
        "Then the confirm as a poll (send_poll: one short question, a yes and a not-quite), not a typed question. "
        "Call send_poll first and write the read after it: the poll is held and goes out as the last bubble, "
        "after your read.\n"
        "  WHEN THEY CONFIRM, close the review: call update_goal_milestones(week_target=…, note=…), with "
        "focus/approach too if what they are working on should change, and say one short line. If it is not quite "
        "right for them, change that one thing and confirm again. If the destination itself should change, ask, "
        "then set_goal.\n")


def context_block(user, now: datetime | None = None, *, standing: str | None = None,
                  promises: list[str] | None = None, folded: list[str] | None = None) -> str | None:
    """For a reply turn while the ask is open. `standing`: where the week stands, in one line.
    `promises`: what the coach said it would come back to and has not yet (own_promises).
    `folded`: the ones it closed since the ask went out (folded_promises)."""
    now = now or _utcnow()
    if not enabled():
        return None
    st = state(user)
    import goals
    g = goals.get(user) or {}
    asked, reviewed = _t(st.get("asked_at")), _t(g.get("reviewed_at"))
    if asked and reviewed and reviewed > asked:
        return None
    if not _open(st, now):
        return None
    lead = ("They said later and that time has come." if st.get("status") == "later"
            else "You asked if they have 10 minutes to go over their week.")
    return (
        "## SUNDAY SIT-DOWN\n"
        f"{lead} Take their answer:\n"
        + _yes_part(standing) +
        "- later → ask when, then sunday_review_answer(answer='later', when_local='YYYY-MM-DD HH:MM').\n"
        "- no / not this week → sunday_review_answer(answer='no'), then ONE small line that fits what they said "
        "(\"all good, here's ur week at a glance for whenever u feel like looking\") and send_stat_card(kind='progress'). "
        "No questions, no pitch. Never the card without the line.\n"
        + _promises_part(promises, folded) +
        "If their text is about something else entirely, deal with that first; the question stays open.")


def for_reply_turn(user, session=None) -> str | None:
    try:
        settle(user.id)
        standing = None
        if session is not None:
            try:
                import week_progress
                standing = week_progress.line(week_progress.progress(user, session))
            except Exception:  # noqa: BLE001
                standing = None
        block = context_block(user, standing=standing, promises=own_promises(user, session),
                              folded=folded_promises(user, session))
        if block:
            # Their standing reminders and what happened after each (reminder_review.py): the sit-down is where the
            # coach asks about one that looks spent. A second section, so the sit-down's own text is untouched.
            import reminder_review
            extra = reminder_review.block(user, session)
            if extra:
                block += "\n\n" + extra
        return block
    except Exception as e:  # noqa: BLE001 — never cost a turn
        logger.warning("SUNDAY_REVIEW_BLOCK_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return None


LEDGER_SOURCE = "sunday_review"


def heartbeat_signal(user, now: datetime | None = None) -> str | None:
    now = now or _utcnow()
    if not enabled():
        return None
    import commitments
    if commitments.enabled():
        return None                      # the ledger comes back at the time; the check-in must not do it as well
    st = state(user)
    later = _t(st.get("later_at"))
    if st.get("status") != "later" or later is None or now < later or not _open(st, now):
        return None
    return ("## SUNDAY SIT-DOWN THEY ASKED YOU TO COME BACK TO\nThey said later to going over their week, and that time "
            "has come. If you speak on this tick, this is what to raise: one line asking if now works.")


def answer(user_id: int, what: str, *, when_utc: datetime | None = None) -> dict:
    from models import get_session, User
    what = (what or "").strip().lower()
    if what not in ("later", "no"):
        return {"ok": False, "error": "answer must be 'later' or 'no' (for yes, just run the review)"}
    session = get_session()
    try:
        u = session.get(User, user_id)
        if not u:
            return {"ok": False, "error": "user not found"}
        st = state(u)
    finally:
        session.close()
    now = _utcnow()
    if what == "no":
        st.update(status="no", later_at=None)
    else:
        if when_utc is None or when_utc <= now:
            when_utc = now + timedelta(hours=3)
        st.update(status="later", later_at=_iso(when_utc))
    st.setdefault("asked_at", _iso(now))
    _save(user_id, st)
    import commitments                   # "later" is a promise to come back: on the ledger when there is one
    if what == "later":
        # Simulated 2026-12-05: at the time they picked, the coach opened with "Food didn't happen. No meals logged
        # all week." instead of asking. The come-back is ONE line asking if now works; the week waits for their yes.
        commitments.promise(user_id, LEDGER_SOURCE, "come back to the Sunday sit-down they put off: ONE line asking if "
                            "now works. Nothing about their week until they say yes; nothing logged is unknown, not a miss",
                            when_utc)
    else:
        commitments.close_by_source(user_id, LEDGER_SOURCE, "they said no to the sit-down this week")
    logger.info("SUNDAY_REVIEW_ANSWER user=%s answer=%s later_at=%s", user_id, what, st.get("later_at"))
    return {"ok": True, "state": st}


# The coach's own bookkeeping, said out loud (live check 2026-12-04, to "not this week, got finals": "i didn't
# save anything, since you didn't give a date for finals and i don't want to make one up." / "when r ur finals").
_BOOKKEEPING = __import__("re").compile(
    r"\b(i (didn'?t|did not|won'?t|can'?t|couldn'?t) (save|log|add|store|put)|didn'?t give (me )?a date|make one up|"
    r"nothing (was )?saved)\b", __import__("re").I)


_ABOUT_THEM = __import__("re").compile(r"\b(he|she|they)\b[^.?!]{0,30}\b(said|says|asked|mentioned|texted|wants?|didn'?t|only)\b"
                                        r"|\b(ask|tell|give|send) (him|her|them)\b", __import__("re").I)


def shape_no_reply(text: str | None) -> str:
    """The reply to "not this week", held to what was asked for: one small line, no question, nothing
    about the coach's own bookkeeping. If nothing usable is left, a plain line stands in, because the
    card that follows must never go alone."""
    import re
    from nightly_recap import _one_bubble
    t = re.split(r"\s*---\s*", (text or "").strip())[0]
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+", t) if p.strip()]
    keep = [p for p in parts if not p.endswith("?") and not _BOOKKEEPING.search(p)]
    line = _one_bubble(" ".join(keep))
    if _ABOUT_THEM.search(line):
        return NO_FALLBACK_LINE          # a note to itself, about them in the third person: never sent
    return line or NO_FALLBACK_LINE


def no_line(user, their_text: str) -> str:
    """The one small line for "not this week", from a call that has only this job. The reply turn's own
    text is not used for it: twice in live checks it came back as a note to itself ("he only said
    'finals coming up' … better to ask him for the date"). Always returns something sendable."""
    from workouts.review import _call, _system
    instruction = (
        "You asked if they had ten minutes to go over their week and they said not this week. Their words: "
        f"\"{(their_text or '').strip()[:200]}\".\n\n"
        "Write the ONE small line you text back. It takes their reason in stride and hands them their week card, "
        "which follows your line. For \"got finals\": \"All good, finals first. Here's your week at a glance for "
        "whenever you feel like looking.\" Speak TO them (you / your), never about them. No question, nothing to save "
        "or look up, no dates, no advice, no '---'. One line.")
    try:
        raw = _call(user.id, "sunday.no_line", _system(user.name or "them", getattr(user, "user_timezone", None)),
                    instruction, max_tokens=300)
    except Exception as e:  # noqa: BLE001
        logger.warning("SUNDAY_REVIEW_NO_LINE_FAILED user=%s err=%s", user.id, e)
        raw = None
    return shape_no_reply(raw)


def mark_no_turn(user_id: int) -> None:
    """Tell the reply path this turn is the answer to a Sunday "no": shape the line, guarantee the card."""
    try:
        from agent_tools import _TURN_STATE
        _TURN_STATE.setdefault(user_id, {})["sunday_no"] = True
    except Exception:  # noqa: BLE001
        pass


def blocks_recap(user, d0: datetime) -> bool:
    """The Sunday ask or its card went today: no nightly recap on top of it."""
    st = state(user)
    return any(t is not None and t >= d0 for t in (_t(st.get("asked_at")), _t(st.get("card_at"))))


# ── what code sends ───────────────────────────────────────────────────────────

def write_line(user, progress: dict) -> str | None:
    """The one line that goes with the week card when they never answered. None = send nothing."""
    import goals
    import week_progress
    from workouts.review import _call, _system
    g = goals.get(user) or {}
    instruction = (
        "They did not answer when you asked for ten minutes to go over their week. Write the ONE small line that goes "
        "with their week card, which follows your line. Something like \"No stress, here's your week at a glance for "
        "whenever you feel like looking\", in your words, fitted to their week.\n\n"
        f"Their goal: \"{g.get('destination')}\". This week's target: {((g.get('week') or {}).get('text')) or 'none set'}.\n"
        f"The week: {week_progress.line(progress)}.\n\n"
        "One short line. No question, no guilt, no list, no '---', and do not re-list what the card shows. A day with "
        "nothing logged is unknown, not a miss.")
    try:
        return _call(user.id, "sunday.line", _system(user.name or "them", getattr(user, "user_timezone", None)), instruction,
                     max_tokens=400)
    except Exception as e:  # noqa: BLE001
        logger.warning("SUNDAY_REVIEW_LINE_FAILED user=%s err=%s", user.id, e)
        return None


def _send_ask(user_id: int, sunday, now: datetime) -> bool:
    import polls
    from models import get_session, User
    from sms import send_sms
    out = polls.send_poll_to_user(user_id, POLL_TITLE, POLL_OPTIONS, topic="sunday review", source="sunday_review")
    if not str(out).startswith("ok"):
        session = get_session()
        try:
            u = session.get(User, user_id)
            phone = u.phone if u else None
        finally:
            session.close()
        if not phone:
            return False
        send_sms(phone, WORDS, user_id=user_id, message_type=MESSAGE_TYPE)
    _save(user_id, {"week": sunday.isoformat(), "asked_at": _iso(now), "status": "asked", "later_at": None, "card_at": None})
    logger.info("SUNDAY_REVIEW_ASKED user=%s poll=%s", user_id, str(out).startswith("ok"))
    return True


def _send_fallback(user_id: int, now: datetime) -> bool:
    import stat_cards
    import week_progress
    from models import get_session, User
    from nightly_recap import _one_bubble
    from sms import send_sms
    session = get_session()
    try:
        user = session.get(User, user_id)
        progress = week_progress.progress(user, session, now=now)
        st = state(user)
        session.expunge(user)
    finally:
        session.close()
    line = _one_bubble(write_line(user, progress))
    if not line:
        logger.info("SUNDAY_REVIEW_FALLBACK_SKIPPED user=%s reason=no_line", user_id)
        return False
    send_sms(user.phone, line, user_id=user_id, message_type=MESSAGE_TYPE)
    st.update(status="no_answer", card_at=_iso(now))
    _save(user_id, st)
    try:
        stat_cards.send_stat_card(user_id, "progress", now_utc=now.replace(tzinfo=timezone.utc))
    except Exception as e:  # noqa: BLE001
        logger.warning("SUNDAY_REVIEW_CARD_FAILED user=%s err=%s", user_id, e)
    logger.info("SUNDAY_REVIEW_FALLBACK_SENT user=%s", user_id)
    return True


@went_out.sent_by(MESSAGE_TYPE)
def sweep(now: datetime | None = None) -> int:
    if not enabled():
        return 0
    now = now or _utcnow()
    from heartbeat import guardrail_reason
    from models import get_session, User, Message
    session = get_session()
    asks, fallbacks = [], []
    try:
        users = session.query(User).filter(User.active.is_(True), User.onboarding_step >= 3,
                                           User.goal_record.isnot(None)).all()
        for u in users:
            if not _eligible(u, now):
                continue
            st = state(u)
            asked = _t(st.get("asked_at"))
            if st.get("status") == "asked" and asked and NO_ANSWER_AFTER <= now - asked <= ASK_LAPSES_AFTER:
                heard = (session.query(Message.id).filter(Message.user_id == u.id, Message.direction == "in",
                                                          Message.created_at > asked).first())
                if heard is None and not guardrail_reason(u, session, now=now):
                    fallbacks.append(u.id)
                continue
            sunday = _this_sunday(u, now)
            if sunday is None or st.get("week") == sunday.isoformat():
                continue
            if not (ASK_WINDOW_LOCAL[0] <= _local(u, now).hour < ASK_WINDOW_LOCAL[1]):
                continue
            reason = guardrail_reason(u, session, now=now)
            if reason:
                logger.info("SUNDAY_REVIEW_HELD user=%s reason=%s", u.id, reason)
                continue
            asks.append((u.id, sunday))
    finally:
        session.close()
    n = 0
    for uid, sunday in asks:
        try:
            n += 1 if _send_ask(uid, sunday, now) else 0
        except Exception as e:  # noqa: BLE001
            logger.warning("SUNDAY_REVIEW_ASK_FAILED user=%s err=%s", uid, e)
    for uid in fallbacks:
        try:
            n += 1 if _send_fallback(uid, now) else 0
        except Exception as e:  # noqa: BLE001
            logger.warning("SUNDAY_REVIEW_FALLBACK_FAILED user=%s err=%s", uid, e)
    return n


SUNDAY_REVIEW_ANSWER_TOOL = {
    "name": "sunday_review_answer",
    "description": (
        "Record their answer to the Sunday sit-down ask (10 minutes to go over their week): 'later' (with when_local "
        "if they named a time; you are brought back to it then) or 'no' (not this week). For 'no', follow it in the "
        "same turn with ONE small line that fits what they said and send_stat_card(kind='progress'): never the card "
        "without the line. If they said yes, don't call this: run the review and end it with update_goal_milestones."),
    "input_schema": {"type": "object", "properties": {
        "answer": {"type": "string", "enum": ["later", "no"]},
        "when_local": {"type": "string", "description": "'YYYY-MM-DD HH:MM' in their local time, when they named one"}},
        "required": ["answer"]},
}


def tools() -> list[dict]:
    return [SUNDAY_REVIEW_ANSWER_TOOL] if enabled() else []


def handle_sunday_review_answer(user_id: int, tool_input: dict, *, message_id=None) -> str:
    if not enabled():
        return "error: not switched on"
    when = None
    raw = (tool_input.get("when_local") or "").strip()
    if raw:
        try:
            from zoneinfo import ZoneInfo
            from models import get_session, User
            session = get_session()
            try:
                u = session.get(User, user_id)
                tz = ZoneInfo((u.user_timezone if u else None) or "America/Los_Angeles")
            finally:
                session.close()
            when = datetime.strptime(raw, "%Y-%m-%d %H:%M").replace(tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None)
        except Exception:  # noqa: BLE001
            return "error: when_local must look like 2026-12-13 20:00"
    r = answer(user_id, tool_input.get("answer"), when_utc=when)
    if not r["ok"]:
        return f"error: {r['error']}"
    if r["state"].get("status") == "later":
        return "noted: you'll be brought back to it then. Tell them when, in a few words."
    mark_no_turn(user_id)
    return ("noted. Now, in this same turn: one small line that fits what they said, then send_stat_card(kind='progress'). "
            "Your whole reply is that ONE line: no question, nothing to save or look up, nothing about dates. For "
            "\"got finals\": \"all good, finals first. here's ur week at a glance for whenever u feel like looking\".")
