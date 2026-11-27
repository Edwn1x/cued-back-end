"""One optional model call shape for the offline passes (commitment detection, synthesis).

Used only when ANTHROPIC_API_KEY (or another SDK credential) is present; every caller
has a rule-based fallback. This module talks to the Anthropic API and nothing else:
it cannot text a user.
"""

from __future__ import annotations

import json
import os
import re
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


def json_call(system: str, user: str, schema: dict, *, client=None, effort: str = "medium") -> dict | None:
    """One request that must return JSON matching `schema`. Returns None on a refusal,
    a truncated reply or an API error, so the caller falls back to its rule path."""
    import anthropic

    client = client or (anthropic.Anthropic(api_key=_key()) if _key() else anthropic.Anthropic())
    try:
        resp = client.beta.messages.create(
            model=MODEL,
            max_tokens=16000,
            betas=[FALLBACK_BETA],
            fallbacks="default",          # a safety decline re-runs on the fallback model
            system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        )
    except anthropic.RateLimitError as e:
        print(f"model pass skipped (rate limited): {e}")
        return None
    except anthropic.APIStatusError as e:
        print(f"model pass skipped (API error {e.status_code}): {e.message}")
        return None
    except anthropic.APIConnectionError as e:
        print(f"model pass skipped (network): {e}")
        return None
    if resp.stop_reason in ("refusal", "max_tokens"):
        print(f"model pass skipped (stop_reason={resp.stop_reason})")
        return None
    text = next((b.text for b in resp.content if b.type == "text"), None)
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None
