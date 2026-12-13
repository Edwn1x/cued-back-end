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
