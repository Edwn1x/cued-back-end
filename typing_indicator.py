"""
iMessage typing indicator ("Cued is typing…").

The Spectrum cloud provider exposes startTyping/stopTyping on the DM; the sidecar
wraps it as POST /typing {phone, state}. Flask fires "start" the moment an
iMessage inbound is buffered — right after "Read", since a reply is now coming
(founder 2026-09-22) — re-asserts it when generation begins (a long buffer can
outlive the client's indicator), and fires "stop" on any path where no iMessage
reply will follow (exception, SMS failover). The bubble also clears itself when
the reply lands (/send stops it too).

Everything here is fire-and-forget and best-effort: a typing signal must never
delay, block, or fail a reply. Twilio has no equivalent, so SMS users get nothing.
"""

from __future__ import annotations

import logging
import threading
import time

import requests

import config

logger = logging.getLogger("cued.typing")

TIMEOUT_S = 2.0  # the old wait; config.TYPING_SIGNAL_TIMEOUT_S is what is used now (see config)

# user_id -> {"token", "timer", "until"} while the dots are being kept up for a reply in progress.
_keep: dict = {}
_keep_lock = threading.Lock()


def _phone_and_channel(user_id: int):
    from models import get_session, User
    from sms import _resolve_channel
    session = get_session()
    try:
        row = session.query(User.phone).filter(User.id == user_id).first()
    finally:
        session.close()
    if not row:
        return None, "sms"
    return row[0], _resolve_channel(user_id)


def _post(phone: str, state: str, user_id: int) -> bool:
    """One typing request to the sidecar, tried again once when it really failed (an exception, a
    timeout, a 5xx). `ms` in the log line is how long the answer took: the time-to-dots evidence."""
    timeout = float(getattr(config, "TYPING_SIGNAL_TIMEOUT_S", TIMEOUT_S))
    tries = 1 + max(0, int(getattr(config, "TYPING_SIGNAL_RETRIES", 0)))
    err = None
    for attempt in range(1, tries + 1):
        t0 = time.monotonic()
        try:
            resp = requests.post(
                config.SIDECAR_URL.rstrip("/") + "/typing",
                json={"phone": phone, "state": state},
                headers={"X-Internal-Secret": config.INTERNAL_SHARED_SECRET},
                timeout=timeout,
            )
            ms = round((time.monotonic() - t0) * 1000)
            if resp.status_code < 300:
                logger.info("TYPING_SIGNAL user=%s state=%s ok=True ms=%d try=%d", user_id, state, ms, attempt)
                return True
            err = f"status {resp.status_code}"
            if resp.status_code < 500:
                break                                   # a 4xx will not get better on a second try
        except Exception as e:  # noqa: BLE001 — never let a typing signal surface
            ms = round((time.monotonic() - t0) * 1000)
            err = e
        logger.info("TYPING_SIGNAL user=%s state=%s ok=False ms=%d try=%d err=%s", user_id, state, ms, attempt, err)
    return False


def signal_typing(user_id: int, state: str = "start", *, wait: bool = False) -> bool:
    """Show ("start") or clear ("stop") the typing bubble for `user_id` if — and only
    if — the flag is on, a sidecar is configured, and the user's resolved channel is
    iMessage right now (same router the send uses, so a tripped breaker = no bubble).
    Returns True if a signal was dispatched. Runs in a daemon thread unless `wait`."""
    if state not in ("start", "stop"):
        return False
    if not config.TYPING_INDICATOR_ENABLED or not config.SIDECAR_URL or not user_id:
        return False

    # The phone + channel lookup is two DB round trips (~0.5s with the DB a region away,
    # measured 2026-11-20). It runs INSIDE the thread so the reply path never waits on it.
    def _work() -> bool:
        try:
            phone, channel = _phone_and_channel(user_id)
        except Exception as e:  # noqa: BLE001
            logger.info("TYPING_SIGNAL user=%s state=%s skipped err=%s", user_id, state, e)
            return False
        if not phone or channel != "imessage":
            return False
        return _post(phone, state, user_id)

    if wait:
        return _work()
    result: dict = {}
    threading.Thread(target=lambda: result.__setitem__("ok", _work()), daemon=True).start()
    # A real thread hasn't answered yet → "dispatched". Under the tests' synchronous
    # shim the work already ran, so the honest verdict (no bubble for SMS) comes back.
    return result.get("ok", True)


def typing_start(user_id: int) -> bool:
    return signal_typing(user_id, "start")


def typing_stop(user_id: int) -> bool:
    typing_release(user_id)
    return signal_typing(user_id, "stop")


def _keeping_possible() -> bool:
    return bool(config.TYPING_INDICATOR_ENABLED and config.SIDECAR_URL
                and float(getattr(config, "TYPING_REASSERT_S", 0)) > 0)


def _rearm(user_id: int, token) -> None:
    """The keep-alive's tick: dots again, then the next tick, for as long as this keep is the live one."""
    with _keep_lock:
        st = _keep.get(user_id)
        if st is None or st["token"] is not token:
            return
        if time.monotonic() > st["until"]:
            _keep.pop(user_id, None)
            return
    signal_typing(user_id, "start")
    with _keep_lock:
        st = _keep.get(user_id)
        if st is None or st["token"] is not token:
            return
        timer = threading.Timer(float(config.TYPING_REASSERT_S), _rearm, args=[user_id, token])
        timer.daemon = True
        st["timer"] = timer
        timer.start()


def typing_keep(user_id: int) -> bool:
    """Dots now, and kept up until typing_release: re-asserted every TYPING_REASSERT_S while the reply
    is being written (iMessage takes them down by itself after a while, and at once when a tapback
    lands). The caller releases right before it sends; typing_stop releases too."""
    out = typing_start(user_id)
    if not user_id or not _keeping_possible():
        return out
    token = object()
    with _keep_lock:
        old = _keep.pop(user_id, None)
        if old and old.get("timer") is not None:
            old["timer"].cancel()
        timer = threading.Timer(float(config.TYPING_REASSERT_S), _rearm, args=[user_id, token])
        timer.daemon = True
        _keep[user_id] = {"token": token, "timer": timer,
                          "until": time.monotonic() + float(getattr(config, "TYPING_KEEP_MAX_S", 120))}
        timer.start()
    return out


def typing_release(user_id: int) -> None:
    """Stop re-asserting (the reply is about to be sent, or nothing is coming). The dots themselves
    are cleared by the message landing, or by typing_stop."""
    with _keep_lock:
        st = _keep.pop(user_id, None)
    if st and st.get("timer") is not None:
        st["timer"].cancel()


def typing_again_if_kept(user_id: int) -> bool:
    """Right after something of ours landed mid-reply (a tapback): iMessage has just taken the dots
    down, and the reply is still being written. Only when a keep is live for this person."""
    with _keep_lock:
        live = user_id in _keep
    return typing_start(user_id) if live else False
