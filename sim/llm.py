"""One optional model call shape for the offline passes (commitment detection, synthesis).

Used only when ANTHROPIC_API_KEY (or another SDK credential) is present; every caller
has a rule-based fallback. This module talks to the Anthropic API and nothing else:
it cannot text a user.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

MODEL = os.environ.get("SIM_MODEL", "claude-opus-5-5")
FALLBACK_BETA = "server-side-fallback-2026-07-01"

_PHONE = re.compile(r"\+?\d[\d\-\s().]{8,}\d")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


KEY_FILE = Path("~/.cache/cued/.anthropic_key").expanduser()   # beside the database url, outside the repo


def _key() -> str | None:
    """The environment first, then the local key file. Never logged."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key and KEY_FILE.exists():
        key = "".join(KEY_FILE.read_text().split())
    return key or None


def available() -> bool:
    return bool(_key() or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def redact(text: str, name: str | None = None) -> str:
    """Strip direct identifiers before thread text leaves this machine."""
    text = _EMAIL.sub("[email]", _PHONE.sub("[phone]", text or ""))
    if name and len(name) >= 3:
        text = re.sub(rf"\b{re.escape(name)}\b", "USER", text, flags=re.IGNORECASE)
    return text


# Token counts for everything this process has asked for, so a long run can report its cost.
USAGE = {"calls": 0, "input": 0, "cache_write": 0, "cache_read": 0, "output": 0}
_USAGE_LOCK = threading.Lock()
# $ per million tokens for claude-opus-5-5 (cache write 1.25x input, cache read $0.20).
_PRICE = {"input": 4.0, "cache_write": 5.0, "cache_read": 0.20, "output": 20.0}


def cost_usd() -> float:
    return sum(USAGE[k] * _PRICE[k] for k in _PRICE) / 1_000_000


_LAST = threading.local()


def last_call_cost() -> float | None:
    """Dollars for this thread's most recent call, or None if it had no usage on it."""
    return getattr(_LAST, "cost", None)


def _count(resp) -> None:
    u = getattr(resp, "usage", None)
    _LAST.cost = None
    if u is None:
        return
    one = {"input": getattr(u, "input_tokens", 0) or 0, "cache_write": getattr(u, "cache_creation_input_tokens", 0) or 0,
           "cache_read": getattr(u, "cache_read_input_tokens", 0) or 0, "output": getattr(u, "output_tokens", 0) or 0}
    _LAST.cost = sum(one[k] * _PRICE[k] for k in _PRICE) / 1_000_000
    with _USAGE_LOCK:
        USAGE["calls"] += 1
        USAGE["input"] += getattr(u, "input_tokens", 0) or 0
        USAGE["cache_write"] += getattr(u, "cache_creation_input_tokens", 0) or 0
        USAGE["cache_read"] += getattr(u, "cache_read_input_tokens", 0) or 0
        USAGE["output"] += getattr(u, "output_tokens", 0) or 0


def new_client():
    import anthropic
    return anthropic.Anthropic(api_key=_key()) if _key() else anthropic.Anthropic()


def json_call(system, user, schema: dict, *, client=None, effort: str = "medium", stream: bool = False) -> dict | None:
    """One request that must return JSON matching `schema`. Returns None on a refusal,
    a truncated reply or an API error, so the caller falls back to its rule path.

    `system` and `user` are a string, or a list of content blocks when the caller wants
    cache breakpoints (a stable prefix first, the part that changes last)."""
    import anthropic

    client = client or new_client()
    kwargs = dict(
        model=MODEL,
        max_tokens=32000 if stream else 16000,
        betas=[FALLBACK_BETA],
        fallbacks="default",              # a safety decline re-runs on the fallback model
        system=system,
        messages=[{"role": "user", "content": user}],
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
    )
    try:
        if stream:                        # a long reply: stream it so the request cannot time out
            with client.beta.messages.stream(**kwargs) as s:
                resp = s.get_final_message()
        else:
            resp = client.beta.messages.create(**kwargs)
        _count(resp)
    except anthropic.RateLimitError as e:
        print(f"model pass skipped (rate limited): {e}", flush=True)
        return None
    except anthropic.APIStatusError as e:
        print(f"model pass skipped (API error {e.status_code}): {e.message}", flush=True)
        return None
    except anthropic.APIConnectionError as e:
        print(f"model pass skipped (network): {e}", flush=True)
        return None
    if resp.stop_reason in ("refusal", "max_tokens"):
        print(f"model pass skipped (stop_reason={resp.stop_reason})", flush=True)
        return None
    text = next((b.text for b in resp.content if b.type == "text"), None)
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None
