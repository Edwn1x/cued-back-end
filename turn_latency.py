"""Keep each turn's reply time (founder 2026-12-13: "response time?" on the admin console).

app._log_turn_latency already measures every answered turn — wait for the buffer, the code
paths before the model, the model loop, the send — and logs one TURN_LATENCY line. Logs
rotate away on every deploy, so the console could never say how fast we reply to one person
or whether last week was slower. This writes the same numbers to `turn_latencies`.

Runs after the reply has left, in its own short session; never raises and never touches the
turn. TURN_LATENCY_RECORD_ENABLED=false stops the writes (the log line stays).
"""
from __future__ import annotations

import logging

import config

logger = logging.getLogger("cued.turn_latency")


def _secs(ms) -> float | None:
    try:
        return round(float(ms) / 1000.0, 2)
    except (TypeError, ValueError):
        return None


def record(user_id: int, *, path: str, messages, wait_s: float, prelude_s: float, loop_s: float,
           send_s: float, total_s: float, loop_timing: dict | None = None) -> None:
    if not getattr(config, "TURN_LATENCY_RECORD_ENABLED", True):
        return
    try:
        from models import TurnLatency, get_session
        lt = loop_timing or {}
        model_ms = lt.get("model_ms") or []
        try:
            n_msgs = int(messages)
        except (TypeError, ValueError):
            n_msgs = None
        s = get_session()
        try:
            s.add(TurnLatency(
                user_id=user_id, path=(path or "model")[:20], messages=n_msgs,
                wait_s=round(wait_s, 2), prelude_s=round(prelude_s, 2), loop_s=round(loop_s, 2),
                send_s=round(send_s, 2), total_s=round(total_s, 2),
                model_calls=len(model_ms) if lt else None,
                model_s=_secs(sum(model_ms)) if model_ms else None,
                tool_s=_secs(lt.get("tool_ms")) if lt.get("tool_ms") is not None else None,
            ))
            s.commit()
        finally:
            s.close()
    except Exception as e:  # noqa: BLE001 — telemetry never touches the turn
        logger.warning("TURN_LATENCY_RECORD_FAILED user=%s err=%s", user_id, e)
