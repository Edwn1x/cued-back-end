"""
The nightly recap, written by the coach (RECAP_FROM_COACH_ENABLED: off for everyone, on for the trial list).

The nightly recap was written by a short call of its own (nightly_recap.write_recap): the day's log, the week's target
and the voice, and nothing the coach knows about the person. Two things went wrong because of it:

  - the coach had told someone their recaps would show carbs and fat, and minerals; the recap writer never saw that
    ask, and its facts gave calories and protein only, though every meal row has carbs and fat.
  - the recap wished someone "a good leg session tonight" nine minutes before a follow-up asked "how did legs go?":
    the writer was handed the commitment's due time (when to ask how it went) as if it were when legs would happen,
    and the follow-up went on its own, a second text from a second writer.

So with this on for someone, when their recap is due (nightly_recap.due: the window, once a day, a day something
happened, the fade, the heartbeat's guardrails, all unchanged) the coach is handed the event with its whole context
(build_loop_context: what it remembers, its lessons, the conversation, their commitments) and the day's facts: every
food row with carbs and fat, the day's totals, sessions, what else was on their day, the commitments of tonight with
what they said and the follow-up time as two separate facts, and every text that went to them today (went_out.py).
It writes the recap, or decides tonight needs none. It can close or open a commitment while it is at it. The layout
everyone gets (labelled lines: FOOD, TRAINING, ALSO, TOMORROW) is guidance to it, not a separate writer; what they
asked for in their recaps is its to honour.

A follow-up due within FOLD_MINUTES of the recap is folded into it: the event says so, and the coach either asks it in
the recap (and names its id, so code counts it as asked) or leaves it to go on its own at its time. A "how did it go"
about their own plans that comes due in the hour before tonight's recap waits for the recap (hold_for_recap, read by
commitments.run_due). A check the coach promised for a set time is never held for it.

  on(user)                 the switch, or the trial list (trial.py)
  send(user_id, now)       called by nightly_recap.send for the people it is on for: True sent, False decided not to
                           send, None could not decide (nightly_recap.send then writes it the old way)
  hold_for_recap(...)      when a due follow-up about their own plans should wait for tonight's recap
  context_line(user)       what the coach is told about the automatic recap on every turn, so it promises only what
                           will happen
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone

import config

logger = logging.getLogger(__name__)

SWITCH = "RECAP_FROM_COACH_ENABLED"
FOLD_MINUTES = 60
SENT_TODAY_SHOWN = 24
TICK = "[nightly recap: decide, then send_recap or no_recap]"

SEND_RECAP_TOOL = {
    "name": "send_recap",
    "description": (
        "Send tonight's recap: the one text, as they will read it. The card of their week goes right after it, in code. "
        "followed_up: the ids ([c12]) of the follow-ups due within the hour that this text asks about or settles, so "
        "they do not also go on their own; leave one out and it goes at its time."),
    "input_schema": {"type": "object", "properties": {
        "text": {"type": "string", "description": "the recap, laid out as the event says"},
        "followed_up": {"type": "array", "items": {"type": "string"},
                        "description": "ids of the due-within-the-hour follow-ups this text covers, like c12"}},
        "required": ["text"]},
}
NO_RECAP_TOOL = {
    "name": "no_recap",
    "description": "Send nothing tonight: no recap and no card. Say why in a few words.",
    "input_schema": {"type": "object", "properties": {"reason": {"type": "string"}}, "required": ["reason"]},
}

RECAP_PROMPT = """It is their evening and tonight's recap is due. Nobody texted you: this is the recap Cued sends on its own most evenings, a text about their day with a card of their week right after it. You write it, as yourself, with everything above and the facts of their day below. There is no other writer.

DECIDE FIRST. Send it when it helps them see their day. Send nothing (no_recap) when it would land wrong: they asked you to back off or to stop the recaps, you are in the middle of something else with them, or their day has already been summed up today (by you in a reply, or a recap they asked for). A day with nothing logged is unknown, not a miss: never tell them off for it and never say they ate nothing.

WHAT THEY ASKED FOR STANDS. Anything they asked you to put in their recaps or keep out of them is in what you remember, your lessons or the conversation. Follow it tonight: more numbers or fewer, carbs and fat, a different order, no food at all. If you told them their recap would show something, show it; if it is not in the facts below, do not make it up: say plainly it is not on file.

COMMITMENTS. Each one below gives what was said and, separately, the time set for the follow-up. The follow-up time is when to ask how it went, chosen for after it would be done; it is not when they planned to do it. Read when a plan happens from what they said, never from the follow-up time: a plan whose time has passed is not wished luck, and a plan still ahead is not asked about. A follow-up due within the hour is yours to fold in: ask it in this text and list its id in followed_up, or leave it out and it goes on its own later. Never both. If the day already settled one (they told you how it went), close it.

WHAT WENT OUT TODAY is every text that reached them today, with the time and the part that sent it. Do not repeat what a text today already said, and do not ask what they already answered.

THE LAYOUT everyone gets, unless they asked for something else:
{how}
Those are the defaults: what they asked for in their recaps (carbs and fat beside the totals, fewer numbers, another order) wins over them.
At most {max_chars} characters in all. No greeting, no sign-off, no '---', nothing before the first labelled line.

Then call send_recap with the text, or no_recap. Write the text only inside send_recap."""


def on(user) -> bool:
    import trial
    return trial.on(SWITCH, user)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _clock(at: datetime, tz) -> str:
    return at.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%I:%M%p").lstrip("0").lower()


def _g(v) -> str:
    return f"{v:g}" if isinstance(v, float) else str(v or 0)


# ── the facts ─────────────────────────────────────────────────────────────────

def _food(session, user, d0, d1, tz) -> tuple[list[str], tuple]:
    """Every row they logged today with all four numbers, and the four totals."""
    from models import Meal
    import day_recap
    meals = (session.query(Meal).filter(Meal.user_id == user.id, Meal.deleted_at.is_(None),
                                        Meal.eaten_at >= d0, Meal.eaten_at < d1).order_by(Meal.eaten_at, Meal.id).all())
    rows = [f"{_clock(m.eaten_at, tz)} {day_recap._one_line(m.description)} ({m.calories or 0} cal, "
            f"{_g(m.protein_g)}g protein, {_g(m.carbs_g)}g carbs, {_g(m.fat_g)}g fat)"
            for m in meals[:day_recap.FOOD_ROWS]]
    if len(meals) > day_recap.FOOD_ROWS:
        rows.append(f"and {len(meals) - day_recap.FOOD_ROWS} more items")
    totals = tuple(sum(getattr(m, k) or 0 for m in meals) for k in ("calories", "protein_g", "carbs_g", "fat_g"))
    return rows, totals


def _commitments(session, user, d0, d1, now, tz) -> tuple[list[str], list[int]]:
    """Tonight's commitments as facts, and the ids of the follow-ups due within the hour (folded into the recap)."""
    from models import Commitment
    from sqlalchemy import or_, and_
    fold_until = now + timedelta(minutes=FOLD_MINUTES)
    rows = (session.query(Commitment)
            .filter(Commitment.user_id == user.id, Commitment.status == "open",
                    or_(and_(Commitment.due_at.isnot(None), Commitment.due_at >= d0, Commitment.due_at < d1),
                        and_(Commitment.next_check_at.isnot(None), Commitment.next_check_at <= fold_until)))
            .order_by(Commitment.due_at, Commitment.id).all())
    lines, folded = [], []
    for c in rows:
        said = (f'[c{c.id}] they said they would: "{c.what}" (their words; a time in them is when they planned it).'
                if c.who == "user" else f'[c{c.id}] you said you would come back to: "{c.what}".')
        check = c.next_check_at
        if check is not None:
            said += (f" The follow-up is set for {_clock(check, tz)}: when to ask how it went, chosen for after it would"
                     " be done. It is not when they planned to do it.")
            if check <= fold_until:
                folded.append(c.id)
                said += (" It is due within the hour, so it is yours to fold in tonight: ask it in this recap and list "
                         f"c{c.id} in followed_up, or leave it out and it goes on its own later, at "
                         f"{_clock(max(check, now), tz)} at the earliest.")
            else:
                said += (" It goes on its own after this recap, at that time at the earliest: do not ask how it went "
                         "tonight.")
        elif c.follow_ups:
            when = f" at {_clock(c.last_follow_up_at, tz)}" if c.last_follow_up_at else ""
            said += f" You already asked how it went{when}; no answer on file."
        elif c.due_at is not None and c.due_at <= now:
            said += " No outcome on file and no follow-up planned."
        lines.append(said)
    return lines, folded


def _sent_today(session, user, now) -> list[str]:
    import went_out
    sent = went_out.outbound_today(user, now=now, session=session)[-SENT_TODAY_SHOWN:]
    out = []
    for s in sent:
        body = " ".join((s.body or "").split())
        body = body if len(body) <= 160 else body[:157] + "..."
        out.append(f"- {s.local}, {s.kind}: {body}" + (" (they texted after it)" if s.answered else ""))
    return out


def event(session, user, now: datetime, *, first: bool) -> tuple[str, list[int]]:
    """The recap event, as the coach reads it, and the ids of the follow-ups folded into it."""
    import day_recap
    import nightly_recap
    from timefmt import resolve_tz
    tz = resolve_tz(user)
    d0, d1 = nightly_recap._evening_day_bounds(user, now)
    f = day_recap.facts(session, user, now=now, bounds=(d0, d1))
    food, (cal, pro, carb, fat) = _food(session, user, d0, d1, tz)
    if food:
        f["food"] = food
        if f.get("totals"):
            f["totals"] = f["totals"].replace(f"{cal} cal and {pro}g protein eaten",
                                              f"{cal} cal, {_g(pro)}g protein, {_g(carb)}g carbs and {_g(fat)}g fat eaten", 1)
    # Tonight's commitments are given below with the follow-up time as its own fact, not as "planned for".
    f["still_ahead"], f["not_heard"] = [], []
    lines = ["## TONIGHT'S RECAP (an event, not a text from them)",
             f"It is {now.replace(tzinfo=timezone.utc).astimezone(tz):%A} {_clock(now, tz)} their time.",
             "",
             "THEIR DAY, FROM THE LOG:",
             day_recap.render(f)]
    tomorrow = nightly_recap.tomorrow_training(user, now)
    if tomorrow:
        lines.append(tomorrow)
    try:
        import week_progress
        lines.append(f"THEIR WEEK SO FAR (the card that follows shows it): {week_progress.line(week_progress.progress(user, session, now=now))}")
    except Exception as e:  # noqa: BLE001 — the week is on the card either way
        logger.info("COACH_RECAP_WEEK_UNKNOWN user=%s err=%s", user.id, e)
    commits, folded = _commitments(session, user, d0, d1, now, tz)
    lines.append("COMMITMENTS OF TONIGHT:")
    lines += [f"- {c}" for c in commits] or ["- none"]
    lines.append("WHAT WENT OUT TODAY (every text that reached them, oldest first):")
    lines += _sent_today(session, user, now) or ["- nothing yet today"]
    if first:
        lines.append("This is their first nightly recap: after your text, code adds one line saying what it is and how "
                     "to turn it off. Do not explain it yourself.")
    return "\n".join(lines), folded


# ── the coach's turn ──────────────────────────────────────────────────────────

def _tools() -> list[dict]:
    import commitments
    return [SEND_RECAP_TOOL, NO_RECAP_TOOL, *commitments.tools()]


def _run_tool(user_id: int, name: str, tool_input: dict) -> str:
    import commitments
    if name == "close_commitment":
        return commitments.handle_close_commitment(user_id, tool_input)
    if name == "open_commitment":
        return commitments.handle_open_commitment(user_id, tool_input)
    return "error: not available here"


def decide(user_id: int, now: datetime, *, max_chars: int, first: bool) -> dict | None:
    """The coach's decision: {"send": text, "followed_up": [ids], "folded": [ids]} or {"none": reason}. None when no
    decision came back (an error, a cut-off answer): the caller writes the recap the old way."""
    import day_recap
    import openai_bridge
    from agent_loop import _join_text, _voice_prompt, build_loop_context, stable_cache_control
    from agent_tools import has_leaked_tool_xml
    from cost_tracking import track
    from llm_client import make_client
    from models import get_session, User
    session = get_session()
    try:
        user = session.get(User, user_id)
        ev, folded = event(session, user, now, first=first)
        context = build_loop_context(user, session)
    finally:
        session.close()
    standing = RECAP_PROMPT.format(how=day_recap.how_text(totals="text"), max_chars=max_chars)
    system = [{"type": "text", "text": _voice_prompt(user_id), "cache_control": stable_cache_control()},
              {"type": "text", "text": standing, "cache_control": stable_cache_control()},
              {"type": "text", "text": ev + "\n\n" + context}]
    tools = _tools()
    messages = [{"role": "user", "content": TICK}]
    on_openai = openai_bridge.on_for(user_id)
    client = None
    for _ in range(int(getattr(config, "AGENT_LOOP_MAX_TOOL_ITERS", 6))):
        # The reply's model, room and effort: the same coach that answers them writes it.
        kw = dict(model=config.AGENT_LOOP_MODEL, max_tokens=config.AGENT_LOOP_MAX_TOKENS,
                  thinking={"type": "adaptive"}, output_config={"effort": config.AGENT_LOOP_EFFORT},
                  system=system, messages=messages, tools=tools)
        resp = None
        if on_openai:
            try:
                resp = openai_bridge.create(**kw)
            except Exception as e:  # noqa: BLE001 — a refused key, spent credits, an outage: Claude decides
                openai_bridge.fallback(user_id, "recap.coach", e)
                on_openai = False
                messages[:] = openai_bridge.as_claude(messages)
                kw["messages"] = messages
        if resp is None:
            client = client or make_client()
            resp = client.messages.create(**kw)
        try:
            track(user_id, "recap.coach", openai_bridge.model_of(resp, config.AGENT_LOOP_MODEL), resp)
        except Exception:  # noqa: BLE001
            pass
        stop = getattr(resp, "stop_reason", None)
        if stop == "pause_turn":
            messages.append({"role": "assistant", "content": resp.content})
            continue
        if stop == "max_tokens":
            logger.warning("COACH_RECAP_TRUNCATED user=%s", user_id)
            return None
        uses = [b for b in resp.content if getattr(b, "type", None) == "tool_use"]
        sent = next((b for b in uses if b.name == "send_recap"), None)
        if sent is not None:
            text = ((sent.input or {}).get("text") or "").strip()
            if not text or has_leaked_tool_xml(text):
                return None
            ids = [int(m.group(1)) for x in ((sent.input or {}).get("followed_up") or [])
                   for m in [re.search(r"(\d+)", str(x))] if m]
            return {"send": text, "followed_up": [i for i in ids if i in folded], "folded": folded}
        none = next((b for b in uses if b.name == "no_recap"), None)
        if none is not None:
            return {"none": ((none.input or {}).get("reason") or "").strip() or "no reason given", "folded": folded}
        if uses:
            messages.append({"role": "assistant", "content": resp.content})
            messages.append({"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": b.id, "content": _run_tool(user_id, b.name, b.input or {})}
                for b in uses]})
            continue
        text = (_join_text(resp.content) or "").strip()      # ended with words instead of a tool: they are the recap
        if text and not has_leaked_tool_xml(text):
            return {"send": text, "followed_up": [], "folded": folded}
        logger.warning("COACH_RECAP_NO_DECISION user=%s stop=%s", user_id, stop)
        return None
    logger.warning("COACH_RECAP_LOOP_EXHAUSTED user=%s", user_id)
    return None


def _shape(text: str, max_chars: int) -> str:
    """The coach's text, laid out for a phone the way the recap always has been when it is in labelled lines."""
    import nightly_recap
    import day_recap
    laid = nightly_recap.shape_recap(text, max_chars=max_chars)
    if laid:
        return laid
    t = text.strip()
    if any(day_recap._SECTION_RE.match(l) for l in t.split("\n")):     # one labelled line (a quiet day): laid out too
        laid = day_recap.layout(t)
        if len(laid) <= max_chars:
            return laid
    return t if len(t) <= max_chars else nightly_recap._one_bubble(t)


def _mark_followed_up(user_id: int, ids: list[int], text: str, now: datetime) -> None:
    """The follow-ups the recap asked about count as asked, as commitments.run_due counts its own."""
    if not ids:
        return
    from models import get_session, Commitment
    session = get_session()
    try:
        for r in session.query(Commitment).filter(Commitment.id.in_(ids), Commitment.status == "open").all():
            r.follow_ups = (r.follow_ups or 0) + 1
            r.last_follow_up_at = now
            r.attempts = 0
            r.next_check_at = None
            if r.who == "coach":
                r.status, r.closed_at, r.outcome = "done", now, f"followed up in the recap: {text[:180]}"
        session.commit()
    finally:
        session.close()
    logger.info("COACH_RECAP_FOLDED_FOLLOW_UPS user=%s ids=%s", user_id, ids)


def send(user_id: int, now: datetime) -> bool | None:
    """Tonight's recap from the coach. True: sent (with the card). False: the coach decided none tonight. None: no
    decision came back; the caller writes it the old way. Runs inside nightly_recap.send (sent_by the recap)."""
    import nightly_recap
    import stat_cards
    from models import get_session, User
    from sms import send_sms
    session = get_session()
    try:
        user = session.get(User, user_id)
        phone = user.phone
        first = not nightly_recap._prefs(user).get("nightly_recap_intro")
        log_before = nightly_recap._log(user)
    finally:
        session.close()
    try:
        import sms as _sms
        on_sms = _sms._resolve_channel(user_id) != "imessage"
    except Exception:  # noqa: BLE001 — unknown channel: hold to the tighter limit
        on_sms = True
    max_chars = nightly_recap.RECAP_MAX_CHARS_SMS if on_sms else nightly_recap.RECAP_MAX_CHARS
    try:
        d = decide(user_id, now, max_chars=max_chars, first=first)
    except Exception as e:  # noqa: BLE001
        logger.warning("COACH_RECAP_FAILED user=%s err=%s", user_id, e)
        d = None
    if d is None:
        return None
    if "none" in d:
        logger.info("COACH_RECAP_NONE user=%s reason=%r", user_id, d["none"][:200])
        # Counted as tonight's: the sweep does not ask again in ten minutes. The fade reads this log only for
        # recaps that went (an evening with none is not an unanswered recap), so it is kept apart.
        nightly_recap._set_pref(user_id, nightly_recap_declined=now.replace(microsecond=0).isoformat())
        return False
    line = _shape(d["send"], max_chars)
    try:
        import second_look                     # read once more against what the coach knows, as a check-in is
        line = second_look.check(user_id, line, "nightly recap") or line
    except Exception as e:  # noqa: BLE001 — the recap goes as written
        logger.warning("COACH_RECAP_SECOND_LOOK_FAILED user=%s err=%s", user_id, e)
    if first:
        line = f"{line}\n\n{nightly_recap.FIRST_NOTE}"
    sid = send_sms(phone, line, user_id=user_id, message_type=nightly_recap.MESSAGE_TYPE)
    log = [at.isoformat() for at in log_before][-7:] + [now.replace(microsecond=0).isoformat()]
    nightly_recap._set_pref(user_id, nightly_recap_log=log, **({"nightly_recap_intro": True} if first else {}))
    if sid:
        _mark_followed_up(user_id, d["followed_up"], line, now)
    try:
        stat_cards.send_stat_card(user_id, "progress", now_utc=now.replace(tzinfo=timezone.utc))
    except Exception as e:  # noqa: BLE001 — the text went; a refused card is logged, not retried tonight
        logger.warning("COACH_RECAP_CARD_FAILED user=%s err=%s", user_id, e)
    logger.info("COACH_RECAP_SENT user=%s first=%s folded=%s followed_up=%s", user_id, first, d["folded"], d["followed_up"])
    return True


def declined_tonight(user, d0: datetime) -> bool:
    """The coach decided on no recap for this evening (send returned False)."""
    import nightly_recap
    iso = nightly_recap._prefs(user).get("nightly_recap_declined")
    try:
        return bool(iso) and datetime.fromisoformat(iso) >= d0
    except Exception:  # noqa: BLE001
        return False


# ── the follow-up waits for it ─────────────────────────────────────────────────

def hold_for_recap(session, user, now: datetime) -> datetime | None:
    """When a "how did it go" about their own plans, due now, should wait for tonight's recap: the time to try it
    again, or None. Only while the recap would go within FOLD_MINUTES (in their window now, or its start is that
    close) and has not gone; once the window has passed it is never held, so nothing waits past one evening."""
    import nightly_recap
    if not (on(user) and nightly_recap.enabled()):
        return None
    sweep = timedelta(minutes=int(getattr(config, "NIGHTLY_RECAP_SWEEP_MINUTES", 10)))
    for step in range(0, FOLD_MINUTES + 1, 5):
        at = now + timedelta(minutes=step)
        if not nightly_recap.in_window(user, at):
            continue
        ok, why = nightly_recap.due(session, user, at)
        if not ok:
            return None
        return (at if step else now) + sweep
    return None


# ── what the coach is told on every turn ───────────────────────────────────────

def context_line(user) -> str | None:
    """The automatic recap, as it is for this person, so the coach promises only what will happen."""
    import goals
    import nightly_recap
    if not (on(user) and nightly_recap.enabled()) or goals.get(user) is None or nightly_recap.is_off(user):
        return None
    return ("## THE NIGHTLY RECAP\n"
            "Most evenings, in the two hours before they usually sleep, Cued texts them a recap of their day, with a "
            "card of their week right after it. You write it, with everything you know about them, so what they ask "
            "you to put in it or leave out of it, you can do: carbs and fat, more or fewer numbers, no food. It goes "
            "only on a day something happened (a meal, a session, a text from them), not on a day you already gave "
            "them a recap (recap_day), not once they have turned it off ('stop the recaps'), and it thins out when "
            "several go unanswered.")
