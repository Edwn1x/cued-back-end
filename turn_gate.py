"""
The point of no return in a reply turn (no-wait replies, founder 2026-12-12).

With NO_WAIT_REPLY_ENABLED the model starts the moment a text arrives instead of after a
10–15s wait. What used to be the wait is now this gate: the turn builds its context and
makes its first model call, and only THEN asks whether it may act. If another text landed
in the meantime the turn is thrown away (TurnSuperseded) and re-run with both texts; if
not, it is committed and from there it behaves exactly as before — tools run, the reply is
sent, and a later text is a continuation.

Two things live here, both scoped to the thread running the turn:

  * begin(gate) … end(): the scope of one gated turn. pass_() asks the gate once. Before
    it, nothing the user could see or that is written to their data may happen; after it,
    the call is a no-op. Any code about to write on the turn's thread may call pass_() —
    the coach loop does after its first model call, the tool dispatcher does before any
    tool, the receipt reader does before it stocks a pantry.
  * defer(fn): a "shown once" mark made while building context (a form-demo clip, the
    goal invite). On a turn that can still be thrown away it waits for the gate; on any
    other caller (heartbeat, tasks, a turn with the switch off) it runs immediately.
"""
from __future__ import annotations

import logging
import threading

logger = logging.getLogger("cued.turn_gate")


class TurnSuperseded(Exception):
    """A newer text arrived before this turn acted. Nothing was written or sent; the
    buffer re-runs the turn with every text."""


_local = threading.local()


def begin(gate=None) -> None:
    """This thread is running a turn that may still be thrown away. `gate()` → True to act,
    False when a newer text arrived first; None passes unconditionally."""
    _local.deferred = []
    _local.gate = gate


def end() -> None:
    """The turn is over (returned or raised): anything still deferred is dropped."""
    _local.deferred = None
    _local.gate = None


def is_open() -> bool:
    return getattr(_local, "deferred", None) is not None


def defer(fn) -> None:
    """Run `fn` now, unless this thread's turn has not passed its gate yet — then at the gate."""
    pending = getattr(_local, "deferred", None)
    if pending is None:
        _run(fn)
    else:
        pending.append(fn)


def newer_event():
    """The event a newer text sets on this thread's turn while it can still be thrown away (message_buffer.Turn.gate);
    None once it has passed its gate, outside a gated turn, or for a gate without one."""
    if getattr(_local, "deferred", None) is None:
        return None
    return getattr(getattr(_local, "gate", None), "newer", None)


def call_watching(call, *, on_abandoned=None, poll_s: float = 0.05, user=None):
    """Run `call` (the turn's first model call) and return what it returns.

    Founder's thread, 2026-12-22: "just hit 225 on bench for the first time", then "!!" a second later. The turn for
    the first text was already in its model call; the "!!" made it one to throw away, but the restart with both texts
    could only start once that call was back and the turn reached its gate: 15 of the reply's 35 seconds. In the two
    weeks to then, 57 of 69 replies to two or more texts waited more than 3 seconds this way.

    So while this thread's turn can still be thrown away, the call runs on its own thread and the turn watches for a
    newer text. When one arrives, the gate is asked at once: it says no (TurnSuperseded, and the turn is marked
    stopped, so the restart starts now), and the call finishes by itself, its result handed to `on_abandoned` (the
    cost) and dropped. Nothing was written or sent: that is what the gate guarantees, wherever it is asked. If the
    gate says yes after all (a merge undone), the turn keeps waiting for its call as before.

    SUPERSEDE_STOPS_FIRST_CALL_ENABLED off and `user` not on the trial list (trial.py), or no newer-text signal: the
    call is made here, as before."""
    import trial
    newer = newer_event() if trial.on("SUPERSEDE_STOPS_FIRST_CALL_ENABLED", user) else None
    if newer is None:
        return call()
    box: dict = {}
    done = threading.Event()

    def run():
        try:
            box["resp"] = call()
        except BaseException as e:  # noqa: BLE001 — handed back to the turn's thread below
            box["err"] = e
        finally:
            done.set()
            if box.get("abandoned") and "resp" in box and on_abandoned is not None:
                try:
                    on_abandoned(box["resp"])
                except Exception as e:  # noqa: BLE001
                    logger.warning("TURN_ABANDONED_CALL_COST_FAILED err=%s", e)

    threading.Thread(target=run, daemon=True, name="turn-first-call").start()
    watching = True
    while not done.wait(poll_s):
        if watching and newer.is_set():
            watching = False
            box["abandoned"] = True
            pass_()                       # superseded: raises TurnSuperseded and the turn stops now
            box["abandoned"] = False      # the gate said go: keep the call
    if "err" in box:
        raise box["err"]
    return box["resp"]


def pass_() -> None:
    """The first call on a gated turn asks its gate; False raises TurnSuperseded and drops
    what was deferred, True runs it. Every later call (and any call on an ungated turn) is
    a no-op."""
    pending = getattr(_local, "deferred", None)
    if pending is None:
        return
    gate = getattr(_local, "gate", None)
    ok = True if gate is None else bool(gate())
    _local.deferred = None
    _local.gate = None
    if not ok:
        raise TurnSuperseded()
    for fn in pending:
        _run(fn)


def _run(fn) -> None:
    try:
        fn()
    except Exception as e:  # noqa: BLE001 — a bookkeeping mark never costs a turn
        logger.warning("TURN_GATE_DEFERRED_FAILED err=%s", e)
