"""
The share card, sent: when it goes, the lineup of every style and the pick, their own picture, and the coach's tool
(SHARE_CARD_ENABLED). The picture itself is workouts/share_card.py.

Founder 2026-12-27: "make some sort of card for workouts that can be shared/posted on IG stories when workouts are
completed", and on how they choose a look: send "a rendition of all 5 different formats as images that they can then
just download straight from imessage". It has to cost the person nothing and it must not bury the thread, so:

  after a finished session   after_session(), called once the summary and the coach's note have gone. Their first
                             finished session with this on gets the lineup: every style (share_card.STYLES) as
                             one stack of pictures, and one line. After that a session with a PR gets one card, in
                             the style they picked
                             (share_card.default_style until they have). Any other session gets nothing, and there
                             is never more than one of these a day.
  the pick                   a heart (or a thumbs-up) on one of the pictures makes it their style: tapbacks.record
                             keeps the tapback on the row, and the row's marker says which style it was.
  when they ask              send_share_card, the coach's tool: a card, every style again, the next style, a style
                             they name, and the card over a picture they sent on that turn. Whether a picture is a
                             mirror pic or a meal is the coach's call: it is the one looking at it.

iMessage only. One card is its own picture bubble (sms._send_imessage_attachment). Several at once, every
style or the ones their picture goes on, go as ONE message (sms._send_imessage_attachments), which iMessage shows as
a stack to swipe through with one button to save them all (founder, 2026-12-27: "all the images together as one
image carousel"). Either way every picture has its own Message row whose body is a marker, "[share card: sticker]",
under its own id, so the coach's view of the thread shows a card went out and a heart on one picture has a row to
land on. SMS gets nothing for now.

Their picture is used for the card it was sent for and nothing else: the bytes stay on the turn (agent_tools'
turn state, gone when the turn ends) and are never written anywhere.

What is kept, on users.share_card:
    {"style": "sticker",                     the one they picked
     "recent": ["giraffe", "car"],           the comparisons on their last five cards, so the next one differs
     "last": {"session_id": 9, "key": "car"} which session the newest of those is for: the same session drawn
                                             again (another style) says the same thing
     "lineup_at": iso,                       when the lineup of every style went
     "unasked_on": "2026-12-27"}             their local day of the last card nobody asked for
"""
from __future__ import annotations

import base64
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

import trial
from workouts import share_card

logger = logging.getLogger("cued.share_card")

SWITCH = "SHARE_CARD_ENABLED"
MESSAGE_TYPE = "share_card"
MARKER_PREFIX = "[share card: "
_MARKER_RE = re.compile(r"^\[share card: (?P<style>[a-z]+)")

ONE_LINE = "Made you one for your story."
LINEUP_LINE = "Made these for your story. Heart the one you like and I'll send that style from now on."
SWAP_LINE = "Send me a mirror pic or a pump pic and I'll put it on that instead."

RECENT_KEEP = 5                                  # comparisons remembered, so the same one is not said twice running
LIKES = ("❤", "👍", "‼", "love", "like", "emphasize")   # a tapback that means "this one" (compared without U+FE0F)
SHOW = ("one", "all", "next", "none")
# The day in words, where "<key> day" would read wrong.
_ONE_OF = {"legs": "leg", "arms": "arm", "glutes": "glute", "shoulders": "shoulder"}


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def on(user) -> bool:
    """On for everyone, or this person is on the trial list. Takes a user or an id."""
    return trial.on(SWITCH, user)


# ── what the card is told about the session ───────────────────────────────────────────────────────────────────────

def day_words(template_key: str | None) -> str:
    """The day as the card says it: "push day", "leg day", "full body day", "chest + biceps", "workout"."""
    from workouts.templates import day_label
    label = (day_label(template_key) or "workout").strip().lower()
    if label == "workout" or "+" in label or "day" in label.split():
        return label
    return f"{_ONE_OF.get(label, label)} day"


def session_words(s: dict) -> str:
    """What the card calls the session: the title the coach gave it ("hangboard"), else its day in words."""
    from workouts.templates import title_of
    named = title_of(s)
    return named.lower() if named else day_words(s.get("template_key"))


def marker(style: str, *, theirs: bool = False, clear: bool = False) -> str:
    """The body of a card's Message row: what the coach reads in the thread, and what a tapback is read back from."""
    more = ", clear background" if clear else (", on their picture" if theirs else "")
    return f"{MARKER_PREFIX}{style}{more}]"


def style_of(body: str | None) -> str | None:
    """The style a row's marker names, or None when the row is not a share card."""
    m = _MARKER_RE.match((body or "").strip())
    return m.group("style") if m and m.group("style") in share_card.STYLES else None


@dataclass
class _Job:
    """One finished session, ready to be drawn for one person."""
    user_id: int
    phone: str
    session_id: int
    s: dict                                      # workouts.summary.summarize()
    about: dict                                  # what share_card.fields() takes: label, when, avoid, session_no, week
    state: dict                                  # users.share_card as it was read
    today: str                                   # their local date
    key: str | None = None                       # the comparison this session's cards carry
    headline: dict = field(default_factory=dict)


def _week(user, session) -> tuple[int, int] | None:
    """(sessions done, sessions planned) for their week, or None when no number was planned."""
    try:
        import week_progress
        p = week_progress.progress(user, session)["sessions"]
        done, planned = int(p.get("done") or 0), int(p.get("target") or 0)
        return (done, planned) if planned > 0 else None
    except Exception as e:  # noqa: BLE001 - the pass's stub then shows the day and the sets
        logger.info("SHARE_CARD_WEEK_UNKNOWN user=%s err=%s", getattr(user, "id", None), e.__class__.__name__)
        return None


def _load(*, session_id: int | None = None, user_id: int | None = None, now: datetime | None = None) -> _Job | None:
    """The session to draw: `session_id`, or this person's latest finished one. None when there is nothing to draw
    or nobody to send it to."""
    from models import get_session, User, WorkoutSession
    from timefmt import to_local
    from workouts.summary import summarize
    session = get_session()
    try:
        if session_id is not None:
            ws = session.get(WorkoutSession, session_id)
        else:
            ws = (session.query(WorkoutSession)
                  .filter(WorkoutSession.user_id == user_id, WorkoutSession.status == "done")
                  .order_by(WorkoutSession.finished_at.desc().nullslast(), WorkoutSession.id.desc()).first())
        if ws is None or ws.status != "done":
            return None
        user = session.get(User, ws.user_id)
        if user is None or not user.phone or getattr(user, "archived_at", None):
            return None
        from workouts import units
        s = summarize(session, ws, unit=units.of(user))     # the story card reads the unit their card does
        if not s.get("sets_done"):
            return None
        state = dict(user.share_card) if isinstance(user.share_card, dict) else {}
        recent = [k for k in (state.get("recent") or []) if isinstance(k, str)]
        last = state.get("last") if isinstance(state.get("last"), dict) else {}
        if last.get("session_id") == ws.id and last.get("key") in recent:
            recent.remove(last["key"])           # this session's own line is not one to avoid: say it again
        n_done = (session.query(WorkoutSession.id)
                  .filter(WorkoutSession.user_id == user.id, WorkoutSession.status == "done").count())
        when = ws.finished_at or ws.date
        about = {"label": session_words(s),
                 "when": to_local(when, user).strftime("%a · %b %-d").lower() if when else "",
                 "avoid": tuple(recent), "session_no": n_done or None, "week": _week(user, session)}
        job = _Job(user_id=user.id, phone=user.phone, session_id=ws.id, s=s, about=about, state=state,
                   today=to_local(now or _utcnow(), user).date().isoformat())
    finally:
        session.close()
    f = share_card.fields(job.s, **job.about)
    job.key, job.headline = f["comparison_key"], f["headline"]
    return job


def _owner(session_id: int) -> int | None:
    """Whose session this is."""
    from models import get_session, WorkoutSession
    session = get_session()
    try:
        row = session.query(WorkoutSession.user_id).filter(WorkoutSession.id == session_id).first()
        return row[0] if row else None
    finally:
        session.close()


def _update(user_id: int, change) -> dict:
    """Read users.share_card under a row lock, let `change(state)` edit it, write it back. Returns what was written.
    Nothing else happens inside the lock."""
    from sqlalchemy.orm.attributes import flag_modified
    from models import get_session, User
    session = get_session()
    try:
        user = session.query(User).filter(User.id == user_id).with_for_update().first()
        if user is None:
            return {}
        state = dict(user.share_card) if isinstance(user.share_card, dict) else {}
        change(state)
        user.share_card = state
        flag_modified(user, "share_card")
        session.commit()
        return state
    finally:
        session.close()


def set_style(user_id: int, style: str) -> bool:
    """Their style from now on."""
    if style not in share_card.STYLES:
        return False
    _update(user_id, lambda st: st.__setitem__("style", style))
    logger.info("SHARE_CARD_STYLE_PICKED user=%s style=%s", user_id, style)
    return True


def start_over(user_id: int) -> None:
    """Forget the style they picked and that the lineup went: every style goes again after their next finished
    workout, as it did after their first. They asked for that one, so today's unasked card does not stand in its
    way."""
    def change(st: dict) -> None:
        st.pop("style", None)
        st.pop("lineup_at", None)
        st.pop("unasked_on", None)
    _update(user_id, change)
    logger.info("SHARE_CARD_START_OVER user=%s", user_id)


def _note_sent(job: _Job, *, lineup: bool = False) -> None:
    """After cards for `job` went: remember its comparison (once per session), and that the lineup has been seen."""
    def change(st: dict) -> None:
        last = st.get("last") if isinstance(st.get("last"), dict) else {}
        if last.get("session_id") != job.session_id:
            recent = [k for k in (st.get("recent") or []) if isinstance(k, str)]
            if job.key:
                recent.append(job.key)
            st["recent"] = recent[-RECENT_KEEP:]
            st["last"] = {"session_id": job.session_id, "key": job.key}
        if lineup:
            st["lineup_at"] = _utcnow().replace(microsecond=0).isoformat()
    _update(job.user_id, change)


# ── sending ───────────────────────────────────────────────────────────────────────────────────────────────────────

def _cannot_send(user_id: int) -> str | None:
    """Why a picture cannot go to them right now, in a word, or None."""
    import sms
    from optout import is_opted_out
    if sms._resolve_channel(user_id) != "imessage":
        return "sms"
    if sms.outage_active():
        return "outage"
    if is_opted_out(user_id):
        return "opted_out"
    return None


def _file_name(style: str, mime: str) -> str:
    return f"cued-{style}.{'jpg' if mime == 'image/jpeg' else 'png'}"


def _send_together(job: _Job, drawn: list) -> list[str] | None:
    """Several cards as ONE message, which iMessage shows as one stack to swipe through, with one button to save
    them all (founder, 2026-12-27, on five separate pictures: "can it not send all the images together as one image
    carousel"). Each picture still has its own row under its own id, so a heart on one picture of the stack is
    still a pick. Returns the styles that went, or None when the message was refused outright: the caller then
    sends them one by one."""
    import sms
    from outbound_images import _ambiguous_dispatch
    files = [(data, _file_name(style, mime), mime) for style, data, mime, _theirs, _cleared in drawn]
    try:
        _parent, ids = sms._send_imessage_attachments(job.phone, files)
    except Exception as e:  # noqa: BLE001
        if not _ambiguous_dispatch(e):
            logger.warning("SHARE_CARD_TOGETHER_FAILED user=%s session=%s pictures=%s err=%s", job.user_id,
                           job.session_id, len(files), e)
            return None
        ids = [None] * len(drawn)                # Photon's "dispatch may have completed": it usually landed
    for (style, _data, _mime, theirs, cleared), pid in zip(drawn, ids):
        sms._log_message(job.user_id, marker(style, theirs=theirs, clear=cleared), MESSAGE_TYPE, channel="imessage",
                         provider_sid=pid, delivery_status="sent")
    logger.info("SHARE_CARD_SENT_TOGETHER user=%s session=%s styles=%s bytes=%s ids=%s", job.user_id, job.session_id,
                ",".join(d[0] for d in drawn), sum(len(d[1]) for d in drawn), sum(1 for i in ids if i))
    return [d[0] for d in drawn]


def _send_cards(job: _Job, styles, *, photo: bytes | None = None, clear: bool = False) -> list[str]:
    """Draw every style first, then send: several as one message (a stack to swipe through), one as its own bubble.
    Every picture gets its own row. If the one message is refused they go one after another, stopping at the first
    that does not go. Returns the styles that went."""
    import sms
    from outbound_images import _ambiguous_dispatch
    drawn = []
    for style in styles:
        on_photo = style in share_card.ON_A_PHOTO
        cleared = clear and style in share_card.CLEAR
        data, mime = share_card.render(style, job.s, photo=photo if on_photo else None, transparent=cleared,
                                       **job.about)
        drawn.append((style, data, mime, bool(photo) and on_photo and not cleared, cleared))
    if len(drawn) > 1:
        together = _send_together(job, drawn)
        if together is not None:
            return together
    sent = []
    for style, data, mime, theirs, cleared in drawn:
        name = _file_name(style, mime)
        try:
            pid = sms._send_imessage_attachment(job.phone, data, name, mime)
        except Exception as e:  # noqa: BLE001 - a card that does not go is never worth more than a log line
            if not _ambiguous_dispatch(e):
                logger.warning("SHARE_CARD_SEND_FAILED user=%s session=%s style=%s err=%s", job.user_id,
                               job.session_id, style, e)
                break
            pid = None                           # Photon's "dispatch may have completed": it usually landed
        sms._log_message(job.user_id, marker(style, theirs=theirs, clear=cleared), MESSAGE_TYPE, channel="imessage",
                         provider_sid=pid, delivery_status="sent")
        sent.append(style)
        logger.info("SHARE_CARD_SENT user=%s session=%s style=%s bytes=%s theirs=%s clear=%s", job.user_id,
                    job.session_id, style, len(data), theirs, cleared)
    return sent


def _claim_today(job: _Job) -> bool:
    """One card a day that nobody asked for: take today's, or learn it is taken."""
    took = []

    def change(st: dict) -> None:
        if st.get("unasked_on") != job.today:
            st["unasked_on"] = job.today
            took.append(True)
    _update(job.user_id, change)
    return bool(took)


def _release_today(job: _Job) -> None:
    def change(st: dict) -> None:
        if st.get("unasked_on") == job.today:
            st.pop("unasked_on", None)
    _update(job.user_id, change)


def after_session(session_id: int, *, now: datetime | None = None) -> str | None:
    """Called once a finished session's summary has gone (workouts.session_ops.close_session). Sends what the rules
    at the top of this file say and returns it: "lineup", a style, or None. Never raises."""
    try:
        owner = _owner(session_id)
        if owner is None or not on(owner):
            return None                          # one small read and nothing more, for everyone it is off for
        job = _load(session_id=session_id, now=now)
        if job is None:
            return None
        import config
        if job.user_id in (getattr(config, "REPLY_HOLD_USER_IDS", None) or ()):
            return None                          # the founder is answering this person by hand
        lineup = not job.state.get("lineup_at")
        if not lineup and not job.s.get("pr_count"):
            return None
        why = _cannot_send(job.user_id)
        if why:
            logger.info("SHARE_CARD_SKIPPED user=%s session=%s reason=%s", job.user_id, session_id, why)
            return None
        if not _claim_today(job):
            logger.info("SHARE_CARD_SKIPPED user=%s session=%s reason=one_a_day", job.user_id, session_id)
            return None
        import sms
        if lineup:
            sent = _send_cards(job, share_card.STYLES)
            if not sent:
                _release_today(job)
                return None
            sms.send_sms(job.phone, f"{LINEUP_LINE}\n---\n{SWAP_LINE}", user_id=job.user_id, message_type=MESSAGE_TYPE)
            _note_sent(job, lineup=True)
            logger.info("SHARE_CARD_LINEUP user=%s session=%s sent=%s", job.user_id, session_id, len(sent))
            return "lineup"
        style = job.state.get("style")
        if style not in share_card.STYLES:
            style = share_card.default_style(has_photo=False, has_pr=True)
        if not _send_cards(job, [style]):
            _release_today(job)
            return None
        sms.send_sms(job.phone, ONE_LINE, user_id=job.user_id, message_type=MESSAGE_TYPE)
        _note_sent(job)
        return style
    except Exception as e:  # noqa: BLE001 - the summary already went; the card is extra
        logger.warning("SHARE_CARD_AFTER_SESSION_FAILED session=%s err=%s", session_id, e, exc_info=True)
        return None


def pick_from_tapback(user_id: int, body: str | None, message_type: str | None, emoji: str | None) -> str | None:
    """A heart or a thumbs-up on one of the card pictures is their pick. Returns the style it set, else None.
    Called by tapbacks.record with the row the tapback is on. Never raises."""
    try:
        if message_type != MESSAGE_TYPE or (emoji or "").replace("\ufe0f", "") not in LIKES:
            return None
        style = style_of(body)
        if style is None or not on(user_id):
            return None
        return style if set_style(user_id, style) else None
    except Exception as e:  # noqa: BLE001 - a tapback never breaks the webhook
        logger.warning("SHARE_CARD_PICK_FAILED user=%s err=%s", user_id, e)
        return None


# ── the coach's tool ──────────────────────────────────────────────────────────────────────────────────────────────

SEND_SHARE_CARD_TOOL = {
    "name": "send_share_card",
    "description": (
        "Their last finished workout as a picture made for an Instagram story: one big number (a new PR, else the "
        "total weight moved), on most styles a line like \"that's about three giraffes.\", and the name cued. It "
        "goes out as its own picture bubble ABOVE your reply, and they save it straight from the thread. Seven "
        "styles: receipt (cream, every lift with its sets), number (blue, the number and three facts), photo (over "
        "a picture, three facts), pass (a ticket, the week on its stub), sticker (over a picture, one cue ball per "
        "set, the PR set in gold), album (their picture framed as an album cover, zoomed out, on a blurred copy of "
        "itself, the lifts as its track list and three facts under them, without the giraffes line), recap (black, "
        "the lifts ranked by their best set and three facts, in the look of a year-end wrapped card).\n"
        "Call it when they ask for one in any words (a card, a story, something to post), when they want to see "
        "every style or a different one, when they tell you which one they like, and when they send a picture to "
        "put it on.\n"
        "  show: \"one\" sends one card: in `style` when you give it, else the style they picked, else a default. "
        "\"all\" sends every style as one stack of pictures they swipe through, so they can pick. \"next\" sends "
        "the style after the last card they were sent, same "
        "workout, and makes it theirs. \"none\" sends nothing: give it with `style` when all they did was say which "
        "one they like, or with `start_over`.\n"
        "  style: give it only when they name or point at one. A reply on one of the card pictures points at it: "
        "the text they replied to says which, \"[share card: sticker]\". It is saved as their style and later cards "
        "come in it. A heart on a picture already does this without you.\n"
        "  on_their_picture: true when this turn's picture is theirs to post: a mirror pic, a pump pic, them at the "
        "gym, sent after a workout or with words like \"put my stats on this\". The photo, sticker and album styles "
        "come back on it: photo and sticker fill the card with it (cropped tall and darkened toward the bottom so "
        "the type reads), album shows it smaller, zoomed out, as a square cover with the lifts under it instead of "
        "over it (a tall picture loses some of its top and bottom to the square), which is the one to send when "
        "they want their picture zoomed out or framed. Nothing about them is retouched. "
        "A picture of food is still a meal to log. When you can't tell which it is, ask one question and send "
        "nothing yet. Their picture is used for this card only and is not kept, so a picture from an earlier text "
        "is gone: to put another card on it, ask them to send it again.\n"
        "  start_over: true, with show \"none\", when they want their picked style forgotten or want every style "
        "sent again after their next finished workout. It clears the pick, and the whole stack goes by itself after "
        "the next workout they finish, as it did after their first.\n"
        "  clear_background: true only when they ask for one with no background, to place on their own photo or "
        "video inside Instagram. Only the sticker and photo styles have one; it comes as the sticker unless photo "
        "is the one they picked or you name.\n"
        "A picture of them is not a question about how they look: say nothing about their body, their physique or "
        "how it has changed unless they ask you. Your reply is one short line (\"Made you one for your story.\"), "
        "never the card's numbers again and no question after it. iMessage only. An error means nothing went out: "
        "say so plainly, and never say a card was sent."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "show": {"type": "string", "enum": list(SHOW),
                     "description": "one: one card. all: every style. next: the next style. none: save `style`, send nothing."},
            "style": {"type": "string", "enum": list(share_card.STYLES),
                      "description": "Only when they named or pointed at a style. Saved as theirs."},
            "on_their_picture": {"type": "boolean",
                                 "description": "true: over the picture they sent on this turn (them or the gym, not food)."},
            "clear_background": {"type": "boolean",
                                 "description": "true: no background, for placing inside Instagram. Only when asked."},
            "start_over": {"type": "boolean",
                           "description": "true with show none: forget their pick; every style goes after their next finished workout."},
        },
        "required": ["show"],
    },
}


def tools(user=None) -> list[dict]:
    return [SEND_SHARE_CARD_TOOL] if on(user) else []


def _turn_photo(user_id: int) -> bytes | None:
    """The picture that came with this turn, if any (agent_loop keeps the first one on the turn's state)."""
    from agent_tools import get_turn_note
    block = get_turn_note(user_id, "share_photo")
    try:
        return base64.b64decode(block["source"]["data"]) if block else None
    except Exception:  # noqa: BLE001
        return None


def without_the_card_picture(user_id: int, images: list | None) -> list:
    """This turn's pictures, less the one a card was just put on. Their picture is used for the card and kept
    nowhere, so the build that keeps a texted photo for a few hours (photo_keep.py, there for meal corrections)
    is not handed it. Never raises; when it cannot tell, nothing is kept."""
    try:
        from agent_tools import get_turn_note
        if not images or not get_turn_note(user_id, "share_photo_used"):
            return list(images or [])
        used = ((get_turn_note(user_id, "share_photo") or {}).get("source") or {}).get("data")
        return [b for b in images if ((b or {}).get("source") or {}).get("data") != used]
    except Exception as e:  # noqa: BLE001
        logger.warning("SHARE_CARD_KEEP_CHECK_FAILED user=%s err=%s", user_id, e)
        return []


def _last_sent_style(user_id: int) -> str | None:
    from models import get_session, Message
    session = get_session()
    try:
        row = (session.query(Message.body)
               .filter(Message.user_id == user_id, Message.direction == "out", Message.message_type == MESSAGE_TYPE,
                       Message.body.like(f"{MARKER_PREFIX}%"))
               .order_by(Message.id.desc()).first())
    finally:
        session.close()
    return style_of(row[0]) if row else None


def _had_one_on_their_picture(user_id: int) -> bool:
    """Whether a card of theirs ever went out over a picture they sent (the row's marker says so)."""
    from models import get_session, Message
    session = get_session()
    try:
        return session.query(Message.id).filter(
            Message.user_id == user_id, Message.direction == "out", Message.message_type == MESSAGE_TYPE,
            Message.body.like(f"{MARKER_PREFIX}%, on their picture]")).first() is not None
    finally:
        session.close()


def _listed(words: list[str]) -> str:
    """"photo", "photo and sticker", "photo, sticker and album"."""
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} and {words[-1]}"


def _what_it_shows(job: _Job) -> str:
    h = job.headline
    lead = f"{h.get('value')} ({h.get('label', '').rstrip('.')})" if h.get("kind") == "pr" else str(h.get("value"))
    return f"their {job.about['label']}" + (f", {job.about['when']}" if job.about.get("when") else "") + f", leading with {lead}"


def handle_send_share_card(user_id: int, tool_input: dict, *, message_id=None) -> str:
    """send_share_card. The cards go out here, before the reply text, so the thread reads picture, then the line."""
    if not on(user_id):
        return "error: not available"
    from agent_tools import get_turn_note, set_turn_note
    ti = tool_input or {}
    show = str(ti.get("show") or "one").strip().lower()
    style = str(ti.get("style") or "").strip().lower() or None
    if show not in SHOW:
        return f"error: show must be one of {', '.join(SHOW)}; nothing sent"
    if style is not None and style not in share_card.STYLES:
        return f"error: style must be one of {', '.join(share_card.STYLES)}; nothing sent"
    theirs, clear = ti.get("on_their_picture") is True, ti.get("clear_background") is True
    if show == "none" and ti.get("start_over") is True:
        start_over(user_id)
        return ("ok: their picked style is cleared, and every style goes again as one stack after the next workout "
                "they finish (a workout card they complete; it sends by itself, once that day). Nothing was sent "
                "now. One short line saying that, no question.")
    if show == "none":
        if style is None:
            return ("error: nothing to do: show none takes the `style` they picked, or start_over; nothing sent or "
                    "saved")
        set_style(user_id, style)
        return (f"ok: {style} is their style from now on; cards after a PR come in it. Nothing was sent. One short "
                "line, no question.")
    if get_turn_note(user_id, "share_card_sent"):
        return "error: a card already went out on this turn; don't send another, point at that one"
    why = _cannot_send(user_id)
    if why == "sms":
        return ("error: story cards only go over iMessage and this thread is SMS, so nothing was sent. Say that in "
                "a line.")
    if why:
        return "error: pictures can't go out right now, so nothing was sent. Say so; they can ask again later."
    photo = None
    if theirs:
        photo = _turn_photo(user_id)
        if photo is None:
            return ("error: there is no picture on this turn to put it on (a card can only use a picture that "
                    "came with this text). Nothing was sent. Ask them to send it again, or send the card without it.")
    job = _load(user_id=user_id)
    if job is None:
        return ("error: no finished workout on file to make a card from, so nothing was sent. A card is made from "
                "a workout card they finished.")
    picked = job.state.get("style") if job.state.get("style") in share_card.STYLES else None
    lineup = show == "all"
    if lineup:
        styles = list(share_card.STYLES)
    elif show == "next":
        after = _last_sent_style(user_id) or picked
        order = share_card.STYLES
        style = order[(order.index(after) + 1) % len(order)] if after in order else order[0]
        styles = [style]
    elif clear:
        styles = [style if style in share_card.CLEAR else picked if picked in share_card.CLEAR else "sticker"]
    elif theirs:
        styles = ([style] if style in share_card.ON_A_PHOTO else [picked] if picked in share_card.ON_A_PHOTO
                  else list(share_card.ON_A_PHOTO))
    else:
        styles = [style or picked or share_card.default_style(has_photo=False, has_pr=bool(job.s.get("pr_count")))]
    sent = _send_cards(job, styles, photo=photo, clear=clear and not lineup)
    if not sent:
        return "error: the picture did not go through, so nothing was sent. Say so plainly; they can ask again."
    set_turn_note(user_id, "share_card_sent", True)
    if photo is not None:
        set_turn_note(user_id, "share_photo_used", True)     # so nothing else keeps it (without_the_card_picture)
    _note_sent(job, lineup=lineup and len(sent) == len(styles))
    if style is not None and style in sent:
        set_style(user_id, style)
    shows = _what_it_shows(job)
    body_rule = " Nothing about how they look." if theirs else ""
    if lineup:
        stand_in = ("" if photo else " The photo, sticker and album ones are on a stand-in picture: a mirror pic "
                                    "or a pump pic from them replaces it.")
        return (f"ok: sent {len(sent)} of the {len(styles)} styles ({', '.join(sent)}) as one stack of pictures to swipe "
                f"through, above your reply: {shows}. A heart on one, or telling you which, makes it their "
                f"style.{stand_in} One or two short lines saying that, none of the card's numbers.{body_rule}")
    kind = "with a clear background" if clear else ("over their picture" if theirs else "")
    saved = f" {style} is now their style." if style is not None and style in sent else ""
    # What the album did to their picture, so the line about it is true: the cover is a square.
    square = (" The album's cover is a square cut from the middle of their picture, shown smaller: a tall picture "
              "has lost some of its top and bottom." if theirs and "album" in sent else "")
    # A picture style that went with no picture of theirs: what is on it instead, and that theirs can be. Without
    # this the coach knows only that the card was sent. Given the fact alone it still said only "Sent the album
    # one." (gpt-6.2-sol, 2 of 2, 2026-12-28), so the line is asked for, once they need it: someone who has had a
    # card on their own picture knows already and is not told again.
    bare = "" if theirs or clear else next((s for s in sent if s in share_card.ON_A_PHOTO), "")
    no_picture, lines = "", "One short line from you"
    if bare:
        no_picture = (" No picture of theirs came with this text, so the album's cover is Cued's own (blue, with the "
                      "mark): a mirror pic or a pump pic from them becomes the cover." if bare == "album" else
                      f" No picture of theirs came with this text, so the {bare} card is on a stand-in picture: a "
                      "mirror pic or a pump pic from them replaces it.")
        if _had_one_on_their_picture(user_id):
            no_picture += " They have had a card on their own picture before, so they know."
        else:
            lines = "One or two short lines from you, one of them telling them that"
    return (f"ok: sent the {_listed(sent)} card{'s' if len(sent) > 1 else ''} {kind}".rstrip()
            + f", above your reply: {shows}.{saved}{square}{no_picture} {lines}, none of the card's numbers, no "
              f"question.{body_rule}")
