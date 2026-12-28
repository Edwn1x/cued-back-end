"""Who answers a live run, and what the run spent.

Founder, 2026-12-28: "can we switch all testing over to the openAI credits so that my claude credits only get used
for the actual users". So a live run (pytest --run-tier2, scripts/release_check.py, scripts/meal_truth.py) is answered
by OpenAI, through openai_bridge as the founder's own number is, and paid from the credits key. Claude answers a live
run only when it is asked for by name:

    CUED_LIVE_PROVIDER=claude python -m pytest tests/tier2/test_x.py --run-tier2

which is for a question about a Claude model itself, since everyone but the listed numbers is answered by Claude.

What OpenAI answers is what the bridge translates: the coach's replies and its check-in decisions. Memory, summaries,
lessons and a test's own grader are still Claude calls inside an OpenAI-answered run, because nothing in production
puts them on OpenAI either. `Spend` counts both, so the end of every live run says who answered how many calls, what
each side cost, and which turns OpenAI handed to Claude.

Standard library only at import: tests/conftest.py loads this before config.py may be imported.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEY_FILE = "~/.cache/cued/.openai_key"       # beside .anthropic_key; mode 600, never in the repo
EFFORT = "medium"                           # production's reply effort (a Railway variable), and the founder's number's
RETRIES = "12"                              # the key allows about 17 coach calls a minute: wait, do not hand over to Claude


def name(env=None) -> str:
    """"openai" unless CUED_LIVE_PROVIDER names Claude."""
    said = ((os.environ if env is None else env).get("CUED_LIVE_PROVIDER") or "").strip().lower()
    return "claude" if said in ("claude", "anthropic") else "openai"


def _dotenv(root: Path) -> dict:
    try:
        from dotenv import dotenv_values
        return dict(dotenv_values(root / ".env")) if (root / ".env").exists() else {}
    except Exception:  # noqa: BLE001 — an unreadable .env is config.py's to report
        return {}


def openai_key(env=None, root: Path = ROOT) -> str | None:
    """The credits key: the environment, then the workspace's .env, then the file every workspace on this machine shares."""
    env = os.environ if env is None else env
    found = (env.get("OPENAI_API_KEY") or "").strip() or (_dotenv(root).get("OPENAI_API_KEY") or "").strip()
    if not found:
        path = Path(env.get("CUED_OPENAI_KEY_FILE") or KEY_FILE).expanduser()
        if path.exists():
            found = path.read_text().strip()
    return found or None


def prepare(env, root: Path = ROOT) -> str | None:
    """Set `env` up for a live run and say who answers it in CUED_LIVE_PROVIDER. Returns what is missing, in words, or None."""
    who = name(env)
    env["CUED_LIVE_PROVIDER"] = who
    if who == "claude":
        return None
    key = openai_key(env, root)
    if not key:
        return ("Live runs are answered by OpenAI and paid from the credits key, and there is no OpenAI key here: "
                f"put OPENAI_API_KEY in .env or the key in {KEY_FILE}. To run on Claude on purpose (a question about a "
                "Claude model), say CUED_LIVE_PROVIDER=claude.")
    env["OPENAI_API_KEY"] = key
    on_file = _dotenv(root)
    for var, value in (("AGENT_LOOP_EFFORT", EFFORT), ("OPENAI_MAX_RETRIES", RETRIES)):
        if not env.get(var) and not on_file.get(var):
            env[var] = value
    return None


def _seconds(text) -> float | None:
    """OpenAI's "22.526s", "1m2.5s", "350ms" as seconds."""
    import re
    m = re.fullmatch(r"(?:(\d+)h)?(?:(\d+)m(?!s))?(?:([\d.]+)s)?(?:([\d.]+)ms)?", str(text or "").strip())
    if not m or not any(m.groups()):
        return None
    h, mins, sec, ms = m.groups()
    return int(h or 0) * 3600 + int(mins or 0) * 60 + float(sec or 0) + float(ms or 0) / 1000


def patient_wait(headers, attempt: int, jitter=None) -> float:
    """How long a live run waits before asking OpenAI again. The bridge waits at most five seconds, right for a
    person waiting on a reply. A test can wait, and has to: the key's allowance is per minute and shared with every
    other chat's run and the founder's number, and a refused request can count against it too (OpenAI's rate-limit
    guide: "Each unsuccessful request can count toward your per-minute limit"), so asking again every few seconds
    can keep the allowance spent. First default-OpenAI run, 2026-12-28, with other chats on the key: 224 refusals
    in 29 tests and 4 turns handed to Claude. So: as long as OpenAI says, never less than a doubling pause, a little
    apart from the other chats, and at most a minute."""
    import random
    said = None
    try:
        if headers.get("retry-after-ms"):
            said = float(headers["retry-after-ms"]) / 1000
        elif headers.get("retry-after"):
            said = float(headers["retry-after"])
    except (TypeError, ValueError):
        said = None
    if said is None:
        said = _seconds(headers.get("x-ratelimit-reset-tokens"))
    pause = min(30.0, 2.0 * (2 ** attempt))
    return min(60.0, max(said or 0.0, pause) + (random.uniform(0, 3) if jitter is None else jitter))


def _caller() -> str:
    """The file that made a Claude call: the app module (memory.py), or the test itself when it is the test's own
    grader. A wrapper a test puts around the client is passed over."""
    mine, tests, first_test = Path(__file__).name, str(ROOT / "tests"), None
    frame = sys._getframe(2)
    for _ in range(12):
        if frame is None:
            break
        path = frame.f_code.co_filename
        if path.startswith(str(ROOT)) and "site-packages" not in path and Path(path).name not in (mine, "conftest.py"):
            if not path.startswith(tests):
                return Path(path).name
            first_test = first_test or f"{Path(path).name} (the test's own call)"
        frame = frame.f_back
    return first_test or "?"


class Spend:
    """What one live run called, by who was paid."""

    def __init__(self):
        self.openai = {"calls": 0, "usd": 0.0}
        self.claude = {"calls": 0, "usd": 0.0, "by": {}}       # by: "memory.py claude-sonnet-5" → calls
        self.handed = []                                       # turns OpenAI could not answer, so Claude did
        self.stop = None                                       # set when OpenAI refuses the key itself: why the run ends

    def openai_call(self, data) -> None:
        self.openai["calls"] += 1
        try:
            import cost_tracking
            import openai_bridge
            if isinstance(data, dict) and data.get("usage"):
                self.openai["usd"] += cost_tracking.compute_cost("sol", openai_bridge.reply_from(data).usage)
        except Exception:  # noqa: BLE001 — counting never costs the run
            pass

    def claude_call(self, model, resp, by: str) -> None:
        self.claude["calls"] += 1
        label = f"{by} {model or '?'}"
        self.claude["by"][label] = self.claude["by"].get(label, 0) + 1
        try:
            import cost_tracking
            key, usage = cost_tracking._model_key(str(model or "")), getattr(resp, "usage", None)
            if key and usage is not None:
                self.claude["usd"] += cost_tracking.compute_cost(key, usage)
        except Exception:  # noqa: BLE001
            pass

    def hand_over(self, test: str, site: str, status, code, *, real_key: bool) -> None:
        self.handed.append({"test": test, "site": site, "status": status, "code": code})
        if real_key and (status in (401, 403) or code in ("credit_balance_exhausted", "insufficient_quota")):
            self.stop = (f"OpenAI refused the credits key ({status} {code or ''}). The rest of this run would be answered "
                         "and paid for by Claude, so it stops here. Check the key and the credits left, or run on Claude "
                         "on purpose with CUED_LIVE_PROVIDER=claude.")

    def any(self) -> bool:
        return bool(self.openai["calls"] or self.claude["calls"])

    def as_dict(self) -> dict:
        return {"openai": dict(self.openai), "claude": {**self.claude, "by": dict(self.claude["by"])}, "handed": list(self.handed)}

    def add(self, other: dict) -> None:
        """Fold in what another pytest run wrote (scripts/release_check.py runs several)."""
        self.openai["calls"] += other.get("openai", {}).get("calls", 0)
        self.openai["usd"] += other.get("openai", {}).get("usd", 0.0)
        theirs = other.get("claude", {})
        self.claude["calls"] += theirs.get("calls", 0)
        self.claude["usd"] += theirs.get("usd", 0.0)
        for label, n in (theirs.get("by") or {}).items():
            self.claude["by"][label] = self.claude["by"].get(label, 0) + n
        self.handed += other.get("handed") or []

    def lines(self, who: str) -> list[str]:
        out = ["who answered this live run, at list prices from each call's own token counts:"]
        if who == "openai" or self.openai["calls"]:
            out.append(f"  OpenAI (the credits key)   {self.openai['calls']:>4} calls   ${self.openai['usd']:.2f}")
        out.append(f"  Claude                     {self.claude['calls']:>4} calls   ${self.claude['usd']:.2f}"
                   + ("   (asked for by CUED_LIVE_PROVIDER=claude)" if who == "claude" else ""))
        for label, n in sorted(self.claude["by"].items(), key=lambda kv: -kv[1])[:8]:
            out.append(f"      {n:>4}  {label}")
        if self.handed:
            out.append(f"  {len(self.handed)} turn(s) OpenAI could not answer were written by Claude:")
            for h in self.handed[:10]:
                out.append(f"      {h['test']}  ({h['site']}: {h['status']} {h['code'] or ''})")
        return out


def read_spend(path) -> list[dict]:
    try:
        return [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]
    except (OSError, ValueError):
        return []
