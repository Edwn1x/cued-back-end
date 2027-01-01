"""
Message Buffer — Cued
======================
Batches incoming messages per user with a delay before processing.
This lets users send multiple texts as one thought, and makes the
coach feel human instead of instant.
"""

import threading
import random
import logging
import time
from datetime import datetime, timezone

import config

logger = logging.getLogger("cued.buffer")

# In-memory buffer: phone_number -> {"messages": [...], "timer": Timer, "user_id": int, "token": object, "band": (lo, hi)}
_buffers = {}
_lock = threading.Lock()

# phone -> monotonic timestamp of the last flush, so a message arriving right
# after a flush (the timer-vs-append race) can be spotted and logged.
_last_flush = {}

# Clock for the band arithmetic (tests swap it for a controllable one).
_monotonic = time.monotonic

# phones whose flush is parked waiting for the in-flight turn to finish. While a phone is
# here its buffer is still OPEN: a text landing now appends and restarts the timer, and the
# parked flush steps aside when it wakes (token mismatch) — one turn, one reply.
_waiting_on_prior: set = set()

# phone -> threading.Event that is SET while a flushed turn is still being processed
# (the model call, the send). A text that lands in that window is a CONTINUATION of
# the thought the coach is already answering (founder, live 2026-10-05: "Lwk a combo
# of both" / "I'm either walking somewhere or in my room", 2 texts → 2 replies asking
# the same thing). Its turn is marked continuation=True and its flush waits for the
# in-flight turn to finish so history is in order when the model sees it.
_in_flight: dict = {}

# phone -> Turn for the flushed turn being processed. Parallel to _in_flight (whose value is
# the same turn's `done` event, which older callers and tests read as a bare Event).
_turns: dict = {}


class Turn:
    """A flushed turn while it is being answered.

    No-wait replies (config.NO_WAIT_REPLY_ENABLED, turn_gate.py): a `speculative` turn starts
    its model call right away but has not ACTED yet — no tool has run, nothing was sent. Until
    it commits, a newer text supersedes it: buffer_message folds this turn's texts into the
    new buffer and the turn stops at its gate (commit() returns False). Once committed it is
    an ordinary in-flight turn and a newer text is a continuation. A turn that is not
    speculative is committed from the start."""

    def __init__(self, messages: list, *, first_arrived: float, last_arrived: float,
                 speculative: bool = False, continuation: bool = False):
        self.messages = messages
        self.first_arrived = first_arrived
        self.last_arrived = last_arrived
        self.speculative = bool(speculative)
        self.continuation = bool(continuation)
        self.done = threading.Event()
        self.committed = not self.speculative
        self.superseded = False      # a newer text folded this turn's texts into its buffer
        self.aborted = False         # the turn stopped at its gate; nothing was acted on
        self._newer = threading.Event()

    def gate(self, floor_s: float = 0.0):
        """The commit gate handed to the coach loop: asking it is commit(floor_s). Its `.newer` is set the moment a
        newer text supersedes this turn, so the loop can stop waiting on its first model call (turn_gate.call_watching)
        instead of finding out only when the call is back."""
        def ask() -> bool:
            return self.commit(floor_s)
        ask.newer = self._newer
        return ask

    def commit(self, floor_s: float = 0.0) -> bool:
        """The turn is about to act. True = go ahead (and from now on a newer text is a
        continuation). False = a newer text arrived first: stop, the buffer re-runs the
        turn with it. `floor_s` holds the answer until that long after the newest text,
        waking early if one more arrives."""
        if self.committed:
            return True
        remaining = float(floor_s or 0.0) - (_monotonic() - self.last_arrived)
        if remaining > 0 and not self.superseded:
            self._newer.wait(remaining)
        with _lock:
            if self.superseded:
                self.aborted = True
                return False
            self.committed = True
            return True


# Delay range in seconds (randomized to feel human)
MIN_DELAY = 90
MAX_DELAY = 150


def _get_delay():
    """Random delay between 90-150 seconds."""
    return random.randint(MIN_DELAY, MAX_DELAY)


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _mark_pending(phone: str, user_id: int, has_image: bool, *, first: bool) -> None:
    """Persist 'a turn is pending for this phone' (inbound_recovery reads it after a deploy).
    `first` = the buffer was just created: the latest inbound row is the turn's first.
    Fail-open — the buffer never depends on this write."""
    if not config.INBOUND_RECOVERY_ENABLED:
        return
    try:
        from models import get_session, InboundPending, Message
        s = get_session()
        try:
            row = s.get(InboundPending, phone)
            if row is None:
                row = InboundPending(phone=phone, user_id=user_id, has_image=False, created_at=_utcnow())
                s.add(row)
            if first or row.first_message_id is None:
                latest = (s.query(Message.id).filter(Message.user_id == user_id, Message.direction == "in")
                          .order_by(Message.id.desc()).first())
                row.first_message_id = latest[0] if latest else None
            row.user_id = user_id
            row.has_image = bool(row.has_image) or bool(has_image)
            row.updated_at = _utcnow()
            s.commit()
        finally:
            s.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("INBOUND_PENDING_MARK_FAILED phone=%s err=%s", phone, e)


def _clear_pending(phone: str) -> None:
    if not config.INBOUND_RECOVERY_ENABLED:
        return
    try:
        from models import get_session, InboundPending
        s = get_session()
        try:
            row = s.get(InboundPending, phone)
            if row is not None:
                s.delete(row)
                s.commit()
        finally:
            s.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("INBOUND_PENDING_CLEAR_FAILED phone=%s err=%s", phone, e)


def buffer_message(phone: str, body: str, user_id: int, message_type: str,
                   image_url: str = None, process_callback=None, delay_override: tuple = None,
                   images: list = None, arrived_at: float = None, speculative: bool = False,
                   documents: list = None, row_id: int = None):
    """
    Add a message to the buffer for this phone number.
    If a timer is already running, cancel it and restart.
    When the timer expires, all buffered messages are combined
    and sent to process_callback.

    delay_override: optional (min, max) tuple in seconds to override the default 90-150s delay.
    arrived_at: _monotonic() stamp from the webhook's FIRST line. The band counts from
        there, not from here — the inbound pre-pass (safety regex, classify, state writes)
        is ~3s with the DB a region away (measured 2026-11-20) and used to ADD to the wait.
        The timer is the band minus what's already elapsed, floored at
        config.BUFFER_MIN_REMAINING_S.
    speculative: no-wait replies apply to this person (config.NO_WAIT_REPLY_ENABLED). The turn
        this text opens may be thrown away and re-run if another text lands before it acts,
        and a text landing on such a turn that has not acted yet JOINS it (see Turn).
    documents: PDF blocks that came with this message (inbound_files.py). For folding and
        continuation a file behaves like a photo: the words usually follow it.
    row_id: the id of the stored message (sms.log_incoming). The turn hands its texts' ids to the reply loop, which
        leaves them out of the cached context block (they are in the message it answers).
    """
    has_image = bool(images or image_url or documents)
    now = _monotonic()
    new_message = {
        "body": body,
        "message_type": message_type,
        "image_url": image_url,
        "images": images if images else ([image_url] if image_url else []),
        "documents": list(documents or []),
        "received_at": datetime.now(timezone.utc).isoformat(),
        "row_id": row_id,
    }
    with _lock:
        # A text landing on a turn that started early and has not acted yet: that turn is
        # thrown away and its texts open this buffer, so the append path below makes ONE
        # turn of all of them. The flush waits for the old turn to stop (see _flush_buffer).
        prior_turn = _turns.get(phone)
        if (phone not in _buffers and prior_turn is not None and prior_turn.speculative
                and not prior_turn.committed and not prior_turn.done.is_set()):
            prior_turn.superseded = True
            prior_turn._newer.set()
            carried = [dict(m) for m in prior_turn.messages]
            _buffers[phone] = {
                "messages": carried,
                "user_id": user_id,
                "continuation": prior_turn.continuation,
                "first_arrived": prior_turn.first_arrived,
                "merge_of": prior_turn,
                "merged_n": len(carried),
                "merged_at": arrived_at if arrived_at is not None else now,
            }
            logger.info("BUFFER_MERGE phone=%s carried=%d after=%.1fs — the turn had not acted yet; "
                        "one turn for all of it", phone, len(carried), now - prior_turn.first_arrived)
        if phone in _buffers:
            # Cancel existing timer (a buffer just opened from a superseded turn has none yet)
            if _buffers[phone].get("timer") is not None:
                _buffers[phone]["timer"].cancel()
            pending = _buffers[phone]["messages"]
            pending_has_image = any(_has_media(m) for m in pending)
            # FOLD (live 2026-10-02 13:16 ×3/24h): a photo landing while a text turn is
            # still pending joins THAT turn and extends it to the photo band — the
            # caption, or a trailing "also log this", usually follows the pic — so one
            # model call sees the texts and the image and there is ONE reply, instead
            # of the text turn flushing on its short band and the photo restating the
            # outcome as a second turn. A text joining a pending photo already folds
            # (the caption arrived; its own band applies). The per-timer token below
            # is untouched: a flush that has already started keeps its turn.
            fold = None
            if has_image and not pending_has_image and config.INBOUND_FOLD_PHOTO_INTO_PENDING_TEXT:
                if not speculative:
                    # No-wait replies have no photo band: the turn starts now and the hold
                    # for a bare photo is at its gate (config.NO_WAIT_PHOTO_FLOOR_S).
                    base = delay_override or (MIN_DELAY, MAX_DELAY)
                    delay_override = (max(base[0], config.PHOTO_BUFFER_S[0]),
                                      max(base[1], config.PHOTO_BUFFER_S[1]))
                fold = "photo_into_text"
            elif not has_image and pending_has_image:
                fold = "text_into_photo"
            # Append new message
            pending.append(new_message)
            if fold:
                logger.info("BUFFER_FOLD phone=%s kind=%s messages=%d band=%s",
                            phone, fold, len(pending), delay_override)
            logger.info(f"Appended to buffer for {phone} ({len(pending)} messages)")
            _mark_pending(phone, user_id, has_image, first=False)
        else:
            # Create new buffer entry. If this phone was flushed a heartbeat ago,
            # this message raced the timer that just fired — the previous turn is
            # already committed, so it can't join that flush. Log it; the outbound
            # dedup layer (sms._is_duplicate_send) is what stops the user from
            # seeing two near-identical replies for the split thought.
            last = _last_flush.get(phone)
            late = last is not None and (time.monotonic() - last) < config.BUFFER_JOIN_WINDOW_S
            busy = _in_flight.get(phone)
            in_flight = bool(busy is not None and not busy.is_set())
            if late:
                logger.warning(
                    "BUFFER_LATE_APPEND phone=%s within=%.2fs of last flush — new turn; "
                    "outbound dedup guards the reply", phone, time.monotonic() - last)
            continuation = bool(getattr(config, "ONBOARDING_CONTINUATION_FOLD_ENABLED", True)
                                and not has_image and (late or in_flight))
            _buffers[phone] = {
                "messages": [new_message],
                "user_id": user_id,
                "continuation": continuation,
                # TURN_LATENCY: when the turn's first text reached the webhook.
                "first_arrived": arrived_at if arrived_at is not None else now,
            }
            if continuation:
                logger.info("BUFFER_CONTINUATION phone=%s in_flight=%s late=%s", phone, in_flight, late)
            logger.info(f"New buffer created for {phone}")
            _mark_pending(phone, user_id, has_image, first=True)

        # A continuation already waits for the in-flight reply (see _flush_buffer); it no
        # longer pays the full band on top of that wait (founder 2026-11-20: "especially
        # when you are having an active convo… it always takes forever"). A photo keeps
        # its hold — the caption is still on its way.
        if (_buffers[phone].get("continuation") and not has_image
                and getattr(config, "CONTINUATION_SHORT_BAND_ENABLED", True)):
            delay_override = config.CONTINUATION_BUFFER_S

        # Start a new timer, tagged with a unique token. The token is how a flush
        # tells "I am the current timer" from "I was superseded by a later append
        # but fired anyway because cancel() lost the race" — see _flush_buffer.
        token = object()
        _buffers[phone]["token"] = token
        _buffers[phone]["callback"] = process_callback      # drain_all needs it without the timer
        _buffers[phone]["speculative"] = bool(speculative)
        _buffers[phone]["last_arrived"] = arrived_at if arrived_at is not None else now
        drawn = random.randint(delay_override[0], delay_override[1]) if delay_override else _get_delay()
        _buffers[phone]["band"] = delay_override or (MIN_DELAY, MAX_DELAY)
        # The band counts from the moment THIS text reached the webhook.
        elapsed = max(0.0, now - arrived_at) if arrived_at is not None else 0.0
        min_remaining = float(getattr(config, "BUFFER_MIN_REMAINING_S", 1.0))
        if speculative and delay_override and delay_override[1] <= 0:
            # No band at all: the turn starts as soon as the parts of this message are in. When the
            # newest is a photo with no words it waits a little longer (NO_WAIT_PHOTO_START_DELAY_S):
            # its caption usually follows within seconds, and a caption landing after the model has
            # started throws that call away. A caption arriving now restarts this timer on its own delay.
            from inbound_band import start_delay
            min_remaining = start_delay(new_message)
        delay = max(min_remaining, drawn - elapsed)
        timer = threading.Timer(delay, _flush_buffer, args=[phone, process_callback, token])
        timer.daemon = True
        _buffers[phone]["timer"] = timer
        timer.start()
        logger.info("Timer set for %s: %.1fs (band %s drew %ds, %.1fs already elapsed since arrival)",
                    phone, delay, _buffers[phone]["band"], drawn, elapsed)


def take_late_texts(turn) -> list:
    """Plain texts that arrived while `turn` was being answered, AFTER it acted, and are waiting for it
    to finish (a continuation buffer). They are handed to the turn and removed from the buffer, so they
    do not also get a turn of their own: the flush waiting behind this turn finds nothing and stops.

    [] when there is nothing to take, when `turn` is not the one being answered for its phone, or when
    what arrived is more than words (a photo, a poll tap): that keeps its own turn, as before."""
    with _lock:
        phone = next((p for p, t in _turns.items() if t is turn), None)
        if phone is None or turn.done.is_set():
            return []
        buf = _buffers.get(phone)
        if not buf or not buf.get("continuation") or buf.get("merge_of") is not None:
            return []
        msgs = buf.get("messages") or []
        if not msgs or any(_has_media(m) or (m.get("message_type") or "freeform") != "freeform"
                           or not (m.get("body") or "").strip() for m in msgs):
            return []
        timer = buf.get("timer")
        if timer is not None:
            timer.cancel()
        _buffers.pop(phone)
        turn.messages.extend(msgs)
        turn.last_arrived = buf.get("last_arrived", turn.last_arrived)
        logger.info("BUFFER_LATE_FOLD phone=%s texts=%d — folded into the turn being answered", phone, len(msgs))
        return [dict(m) for m in msgs]


def _has_media(m: dict) -> bool:
    """A buffered message that carries a picture or a file (a PDF), not only words."""
    return bool(m.get("images") or m.get("image_url") or m.get("documents"))


def _takes_kwarg(fn, name: str) -> bool:
    try:
        import inspect
        params = inspect.signature(fn).parameters
        return name in params or any(p.kind == p.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        return False


def _takes_continuation(fn) -> bool:
    return _takes_kwarg(fn, "continuation")


def _flush_buffer(phone: str, process_callback, token=None):
    """
    Timer expired — combine all buffered messages and process them.

    `token` guards the timer-vs-append race: a late append cancels this timer and
    starts a new one, but threading.Timer.cancel() is a no-op once the timer has
    already begun firing. Without the guard that stale timer would pop and process
    the buffer, and the new timer (or a new turn) would then double-reply. So a
    flush only proceeds when its token still matches the buffer's current token;
    a superseded timer returns quietly and lets the current timer flush both
    messages as one turn.
    """
    with _lock:
        if phone not in _buffers:
            return

        if token is not None and _buffers[phone].get("token") is not token:
            logger.info("Flush skipped for %s — superseded by a later append (race guard)", phone)
            return

        prior = _in_flight.get(phone)
        continuation = bool(_buffers[phone].get("continuation"))
        merge_of = _buffers[phone].get("merge_of")
        if merge_of is not None and not merge_of.done.is_set():
            prior = merge_of.done            # the turn these texts were folded out of must stop first
            must_wait = True
        else:
            must_wait = continuation and prior is not None and not prior.is_set()
        if must_wait:
            _waiting_on_prior.add(phone)

    # A continuation waits for the turn it continues (bounded): the model must see the
    # reply that already went, in order, or it answers the same thing again. The buffer
    # is NOT popped yet — a text landing during this wait appends to it and restarts the
    # timer, and this flush then steps aside (token mismatch below). Before 2026-11-20 the
    # pop came first, so that text opened a SECOND turn behind this one.
    if must_wait:
        try:
            waited = prior.wait(getattr(config, "BUFFER_INFLIGHT_WAIT_S", 90))
        finally:
            with _lock:
                _waiting_on_prior.discard(phone)
        logger.info("BUFFER_CONTINUATION_WAITED phone=%s finished=%s", phone, waited)

    with _lock:
        if phone not in _buffers:
            return
        if token is not None and _buffers[phone].get("token") is not token:
            logger.info("Flush skipped for %s — a text joined while waiting on the in-flight turn", phone)
            return
        buffer_data = _buffers.pop(phone)
        merge_of = buffer_data.get("merge_of")
        if merge_of is not None and not merge_of.aborted:
            # The turn these texts were folded out of acted after all (a reply answered in
            # code, a path with no gate, or it was already past its gate): its texts are
            # answered. Only what arrived since is this turn, and it is a continuation.
            n = int(buffer_data.get("merged_n") or 0)
            buffer_data["messages"] = buffer_data["messages"][n:]
            # Still running (the wait above gave up on a slow call): it keeps its texts and
            # may act on them — it is no longer superseded, or they would be answered by nobody.
            merge_of.superseded = False
            buffer_data["first_arrived"] = buffer_data.get("merged_at", buffer_data.get("first_arrived"))
            rest_has_image = any(_has_media(m) for m in buffer_data["messages"])
            buffer_data["continuation"] = bool(getattr(config, "ONBOARDING_CONTINUATION_FOLD_ENABLED", True)
                                               and not rest_has_image)
            logger.info("BUFFER_MERGE_UNDONE phone=%s kept=%d — the earlier turn had already acted",
                        phone, len(buffer_data["messages"]))
        continuation = bool(buffer_data.get("continuation"))
        flushed_at = _monotonic()
        _last_flush[phone] = time.monotonic()
        turn = Turn(buffer_data["messages"],
                    first_arrived=buffer_data.get("first_arrived", flushed_at),
                    last_arrived=buffer_data.get("last_arrived", flushed_at),
                    speculative=bool(buffer_data.get("speculative")),
                    continuation=continuation)
        done = turn.done
        _in_flight[phone] = done
        _turns[phone] = turn

    messages = buffer_data["messages"]
    user_id = buffer_data["user_id"]
    timing = {"wait_s": round(max(0.0, flushed_at - buffer_data.get("first_arrived", flushed_at)), 2),
              "flushed_at": flushed_at, "messages": len(messages)}

    # Combine all message bodies into one input
    combined_body = "\n".join(m["body"] for m in messages if m["body"])

    # Use the most specific message_type (prefer non-freeform)
    message_type = "freeform"
    for m in messages:
        if m["message_type"] != "freeform":
            message_type = m["message_type"]
            break

    # Combine images across every buffered message (someone firing off several photos
    # in a row → one turn that sees them all), capped. image_url stays the FIRST for
    # the single-image callback arg; images carries the whole set.
    images = []
    for m in messages:
        for img in (m.get("images") or ([m["image_url"]] if m.get("image_url") else [])):
            if img is not None and img not in images:
                images.append(img)
    if config.MULTI_IMAGE_ENABLED:
        images = images[:config.MAX_INBOUND_IMAGES]
    else:
        images = images[:1]
    image_url = images[0] if images else None

    # PDFs ride beside the images, never among them: every single-image path downstream
    # (receipt pre-classifier, meal estimation, the has-image signal) must only ever see
    # a picture. Deduped (a resend of the same file is one document) and capped.
    documents = []
    for m in messages:
        for doc in (m.get("documents") or []):
            if doc is not None and doc not in documents:
                documents.append(doc)
    documents = documents[:config.MAX_INBOUND_PDFS]

    logger.info(f"Flushing buffer for {phone}: {len(messages)} messages combined -> '{combined_body[:80]}...' images={len(images)}"
                + (f" documents={len(documents)}" if documents else ""))

    # Call the processing function. `continuation` is passed only when True and the
    # callback takes it (test callbacks and older signatures don't).
    if process_callback:
        try:
            extra = {"continuation": True} if (continuation and _takes_continuation(process_callback)) else {}
            if _takes_kwarg(process_callback, "timing"):
                extra["timing"] = timing
            if turn.speculative and _takes_kwarg(process_callback, "buffer_turn"):
                extra["buffer_turn"] = turn
            if documents and _takes_kwarg(process_callback, "documents"):
                extra["documents"] = documents
            if _takes_kwarg(process_callback, "row_ids"):
                extra["row_ids"] = [m.get("row_id") for m in messages]
            process_callback(user_id, combined_body, message_type, image_url, images=images, **extra)
            # The inbound_pending marker is cleared only once the turn COMPLETED. Live
            # 2026-10-09 20:30 PT: the SIGTERM drain flushed "What do you think", the marker
            # was cleared at pop, the process was killed mid-reply — and the next boot had
            # nothing to replay. A turn that dies in the callback stays marked for it.
            # A turn thrown away at its gate did not complete either: its texts are in the
            # buffer that superseded it, and the marker stays for that turn.
            with _lock:
                handed_on = turn.aborted and phone in _buffers
            if not handed_on:
                _clear_pending(phone)
        except Exception as e:
            logger.error(f"Error processing buffered messages for {phone}: {e}", exc_info=True)
        finally:
            done.set()
            with _lock:
                if _in_flight.get(phone) is done:
                    _in_flight.pop(phone, None)
                if _turns.get(phone) is turn:
                    _turns.pop(phone, None)
    else:
        _clear_pending(phone)        # nothing to run: the turn is consumed
        done.set()
        with _lock:
            if _in_flight.get(phone) is done:
                _in_flight.pop(phone, None)
            if _turns.get(phone) is turn:
                _turns.pop(phone, None)


def cancel_buffer(phone: str):
    """Cancel any pending buffer for a phone number (e.g., on STOP)."""
    with _lock:
        if phone in _buffers:
            _buffers[phone]["timer"].cancel()
            del _buffers[phone]
            logger.info(f"Buffer cancelled for {phone}")


def pending_phones() -> list[str]:
    with _lock:
        return list(_buffers.keys())


def drain_all(reason: str = "shutdown") -> int:
    """Flush every pending buffer NOW, synchronously, in this thread — the SIGTERM path.
    Each flush is the full turn (model call + send), so this is bounded only by the
    platform's grace period; whatever doesn't finish is still covered by the
    inbound_pending marker (inbound_recovery on the next boot). Returns turns flushed."""
    with _lock:
        phones = list(_buffers.keys())
        for ph in phones:
            try:
                _buffers[ph]["timer"].cancel()
            except Exception:  # noqa: BLE001
                pass
    if phones:
        logger.warning("BUFFER_DRAIN reason=%s pending=%d phones=%s", reason, len(phones), phones)
    n = 0
    for ph in phones:
        with _lock:
            entry = _buffers.get(ph)
        if not entry:
            continue
        try:
            _flush_buffer(ph, entry.get("callback"), entry.get("token"))
            n += 1
        except Exception as e:  # noqa: BLE001
            logger.error("BUFFER_DRAIN_FLUSH_FAILED phone=%s err=%s", ph, e, exc_info=True)
    return n
