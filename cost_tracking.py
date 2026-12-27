"""
Per-call Anthropic cost telemetry. One row in token_usage per messages.create()
call. Persisted because Railway logs are ephemeral and can't be aggregated
historically — the Finances dashboard needs a durable source.

Design contracts:
  - record_usage() is best-effort. It MUST NEVER raise into the response
    path. A telemetry failure cannot break a user's coaching reply.
  - cost_usd is computed at insert time and stored. Raw token buckets are
    also stored so we can recompute, but historical totals stay correct
    even if MODEL_PRICING changes later.
  - Inline call by default. If post-deploy latency metrics show this in the
    response path, move the call into a daemon thread — the API is the same.

See plans/cued-memory-architecture-joyful-ullman.md — Phase C1.5.
"""
import logging

import config

logger = logging.getLogger(__name__)


def _model_key(model_str: str) -> str | None:
    """Map Anthropic model id strings -> the keys in config.MODEL_PRICING.
    Returns None for unknown models (caller treats as a no-op). "opus55" is its own
    key (cheaper input/output and a 0.05× cache-read rate); every other Opus id
    stays "opus" so historical rows keep their as-charged cost. "sonnet55" (Sonnet 5.6
    and 5.5) is Sonnet 5's price with the same 0.05× cache-read rate."""
    if not model_str:
        return None
    s = model_str.lower()
    if s.startswith("gpt-") and s.endswith("-sol"):
        return "sol"                               # OpenAI, for the people listed in OPENAI_USER_IDS (openai_bridge.py)
    if "opus-5-5" in s:
        return "opus55"
    if "opus" in s:
        return "opus"
    if "sonnet-5-5" in s or "sonnet-5-6" in s:
        return "sonnet55"
    if "sonnet" in s:
        return "sonnet"
    if "haiku-5-5" in s:
        return "haiku55"
    if "haiku" in s:
        return "haiku"
    return None


def model_label(key) -> str:
    """How the admin console names a token_usage model key ("opus55" is "Claude Opus 5.5")."""
    return (getattr(config, "MODEL_LABELS", {}).get(key) or (key or "?", ""))[0]


def provider(key) -> str:
    """The company a token_usage model key is billed by."""
    return (getattr(config, "MODEL_LABELS", {}).get(key) or ("", "Anthropic"))[1]


def compute_cost(model_key: str, usage) -> float:
    """
    Compute USD cost for one Anthropic messages.create response.usage.

    Formula (matches Anthropic SDK semantics — the three input buckets are
    mutually exclusive: input_tokens is fresh uncached input):
      cost = ( input_tokens                * in_rate
             + 5-min cache writes          * in_rate * 1.25
             + 1-hour cache writes         * in_rate * 2.0
             + cache_read_input_tokens     * in_rate * 0.10
             + output_tokens               * out_rate ) / 1_000_000

    Uses getattr defaults so older SDK responses missing the cache fields
    just contribute 0 (correct — caching wasn't on).
    """
    p = config.MODEL_PRICING[model_key]
    inp = getattr(usage, "input_tokens", 0) or 0
    cc = getattr(usage, "cache_creation_input_tokens", 0) or 0
    cr = getattr(usage, "cache_read_input_tokens", 0) or 0
    out = getattr(usage, "output_tokens", 0) or 0
    # 1-hour-TTL writes bill at 2× (5-minute at 1.25×). The SDK breaks the write total
    # down in usage.cache_creation.{ephemeral_1h,ephemeral_5m}_input_tokens; older
    # responses have no breakdown → everything is a 5-minute write, as before.
    cc1h = 0
    breakdown = getattr(usage, "cache_creation", None)
    if breakdown is not None:
        cc1h = min(cc, getattr(breakdown, "ephemeral_1h_input_tokens", 0) or 0)
    cc5m = cc - cc1h
    return (
        inp * p["input"]
        + cc5m * p["input"] * p.get("cache_write", config.CACHE_WRITE_MULTIPLIER)
        + cc1h * p["input"] * p.get("cache_write_long", config.CACHE_WRITE_MULTIPLIER_1H)
        + cr * p["input"] * p.get("cache_read", config.CACHE_READ_MULTIPLIER)
        + out * p["output"]
    ) / 1_000_000


COST_ROW_LOCK_TIMEOUT = "2s"


def record_usage(user_id, site: str, model_str: str, usage) -> None:
    """
    Persist one Anthropic call to token_usage. Best-effort: any exception
    is swallowed and logged so a telemetry failure can't break the user's
    coaching response.

    Args:
      user_id: int or None (None for system calls with no user in scope).
      site: stable string identifying the call site (e.g.
            "coach.get_coach_response"). Becomes the per-site breakdown key
            in the Finances dashboard, so use a consistent vocabulary.
      model_str: the model id passed to messages.create (e.g.
                 "claude-opus-4-8"). We classify into "opus"/"sonnet"/"haiku".
      usage: response.usage from the SDK. None-safe.
    """
    try:
        mk = _model_key(model_str)
        if mk is None or usage is None:
            return
        from models import get_session, TokenUsage
        session = get_session()
        try:
            row = TokenUsage(
                user_id=user_id,
                site=site,
                model=mk,
                input_tokens=getattr(usage, "input_tokens", 0) or 0,
                cache_creation_input_tokens=getattr(usage, "cache_creation_input_tokens", 0) or 0,
                cache_read_input_tokens=getattr(usage, "cache_read_input_tokens", 0) or 0,
                output_tokens=getattr(usage, "output_tokens", 0) or 0,
                cost_usd=compute_cost(mk, usage),
            )
            # A cost row never holds a turn. The row points at the person (a foreign key), so writing it waits on
            # anyone holding that person's row locked; when the holder is this same thread on its other connection,
            # that wait never ends and Postgres cannot see it. Production 2026-12-17 (user 110): remember locked her
            # row, the memory step under it called the model, and this insert waited on that lock for nine minutes
            # until it was cancelled by hand. Past COST_ROW_LOCK_TIMEOUT the row is given up and the turn goes on.
            from sqlalchemy import text as _sql
            session.execute(_sql(f"SET LOCAL lock_timeout = '{COST_ROW_LOCK_TIMEOUT}'"))
            session.add(row)
            session.commit()
        finally:
            session.close()
    except Exception as e:
        # Never raise into the response path.
        logger.error("record_usage failed (site=%s): %s", site, e)


def _usage_and_stop(usage_or_response):
    """Accept either a Message response (has .usage) or a bare usage object.
    Call sites pass the full response so stop_reason rides along; the bare-usage
    form stays accepted for back-compat (older call shapes, test fixtures)."""
    if hasattr(usage_or_response, "usage"):
        return usage_or_response.usage, getattr(usage_or_response, "stop_reason", None)
    return usage_or_response, None


def log_tokens(user_id, site: str, model_str: str, usage, *, stop=None) -> None:
    """
    Live-tail log line for tracking cache hits AND response-shape health in real
    time. Pair with record_usage() (which is the durable record) at every call
    site. Cheap structured log — grep prod logs for `TOKENS site=X cache_read=N`
    to see caching working, or `TOKENS .* stop=max_tokens` to catch truncation
    on ANY surface (the recurring output-shape-vs-ceiling class: a call whose
    logging doesn't capture stop_reason can truncate invisibly).
    """
    if usage is None:
        return
    try:
        logger.info(
            "TOKENS user=%s site=%s model=%s input=%d output=%d cache_create=%d cache_read=%d stop=%s",
            user_id, site, model_str,
            getattr(usage, "input_tokens", 0) or 0,
            getattr(usage, "output_tokens", 0) or 0,
            getattr(usage, "cache_creation_input_tokens", 0) or 0,
            getattr(usage, "cache_read_input_tokens", 0) or 0,
            stop,
        )
    except Exception:
        pass


def track(user_id, site: str, model_str: str, usage_or_response) -> None:
    """
    Convenience: emit the TOKENS log AND persist the row in one call.
    Use this at every messages.create() site — one line of instrumentation
    instead of two. Both halves are best-effort.

    Pass the full RESPONSE (not response.usage) so the TOKENS line carries
    stop_reason — the universal truncation/refusal observability. A bare usage
    object still works (stop logs as None).
    """
    usage, stop = _usage_and_stop(usage_or_response)
    log_tokens(user_id, site, model_str, usage, stop=stop)
    record_usage(user_id, site, model_str, usage)
