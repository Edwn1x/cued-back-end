"""A listed set of people get their replies and check-in decisions from an OpenAI model (OPENAI_USER_IDS).

Why. Founder, 2026-12-24: "for now were gonna swtich my account to the equivilent openAI models. i have the api key
with 1000 dollars in credits on it and i want to use it instead of using my own money", then "were gonna go with
sol" and "build it and turn it on for my number". His own number was $49 of that week's $210.

What this is. Everything the coach sends a model is built in Claude's request format (about 30 call sites). This
file is the translation for the two that are most of a person's spend and all of what they read as "the coach":
the reply loop (agent_loop.run_agent_loop) and the check-in decision (heartbeat.decide). `create(**kwargs)` takes
the request exactly as those two build it, sends it to OpenAI's Responses API, and hands back an answer shaped
like Claude's (`content` blocks, `stop_reason`, `usage`), so the loops read it without knowing which model wrote
it. Everything else about a listed person (memory, summaries, the second look, reminders) still runs on Claude.

Nobody who is not listed is touched: their requests never reach this file.

How the request maps (checked live on gpt-6.2-sol, 2026-12-24):
    system blocks            developer messages at the start of `input`. NOT top-level `instructions`: OpenAI bills
                             those in full on every request and reads them after the conversation.
    cache_control on a       an explicit cache breakpoint on the last stored block (12 hours where ours says one
    system block             hour). OpenAI's automatic caching stores the standing part and the person's page as
                             one piece, so a page that changes every turn would re-store all of it every turn.
    the turn's own           a breakpoint on the last thing in `input` (their text, or the last tool result), and
    cache_control            again wherever an earlier call of the turn ended: OpenAI reads a stored copy only at
                             a breakpoint the request itself carries, so the earlier ends have to stay marked
    tools                    function tools, each marked `strict: false` (unmarked, OpenAI makes every field of a
                             tool required and the model fills them all in); web_search becomes OpenAI's own
                             search tool, max_uses its max_tool_calls
    tool_use / tool_result   function_call / function_call_output
    effort                   reasoning.effort
    a photo                  an input_image part
    thinking                 nothing to send: the model reasons on its own, as far as `effort` says

What comes back. Every output item becomes a block, and each block keeps the item it came from (`raw`). The loops
append the assistant's `content` to the conversation as they always have; on the next call those items go back to
OpenAI exactly as received, in order. That includes its reasoning items: without them the model loses its thread
between a tool call and the reply. One thing is put into the form the rest of the code was written for: the
marks OpenAI writes into a sentence for each searched source come out of the text (`_without_citations`), and so
does the model's own raw mark when the API left one in (`_without_raw_marks`).

If OpenAI cannot answer (a refused key, the credits gone, an outage after retries), the caller falls back to
Claude for the rest of that turn (`fallback`, `as_claude`), and a refused key or spent credits are not tried again
for COOL_OFF_S. A reply is never lost to this.
"""
from __future__ import annotations

import json
import logging
import re
import time
from types import SimpleNamespace

import config

logger = logging.getLogger(__name__)

URL = "https://api.openai.com/v1/responses"
LONG, SHORT = "12h", "30m"          # how long a stored piece is kept: the standing instructions, the turn so far
COOL_OFF_S = 300                    # after a refused key or spent credits, how long before OpenAI is tried again
_RETRY_CODES = {"rate_limit_exceeded", "slow_down", "server_is_overloaded"}
_NO_RETRY_CODES = {"credit_balance_exhausted", "insufficient_quota", "organization_spend_limit_exceeded",
                   "project_spend_limit_exceeded", "api_key_spend_limit_exceeded", "organization_usage_limit_exceeded"}
_cool_until = 0.0
_client = None


class BridgeError(Exception):
    """OpenAI did not answer. `status_code` as the loops read it on any model error; `code` is OpenAI's own."""

    def __init__(self, status_code, code, message):
        # OpenAI repeats part of a refused key in its message; none of it belongs in a log.
        super().__init__(re.sub(r"sk-[\w*-]+", "sk-…", f"{status_code} {code or ''}: {message}")[:400])
        self.status_code, self.code = status_code, code


# ── who ──────────────────────────────────────────────────────────────────────────────────────────────────────

def configured() -> bool:
    return bool(getattr(config, "OPENAI_API_KEY", None))


def model() -> str:
    return getattr(config, "OPENAI_REPLY_MODEL", "gpt-6.2-sol")


def listed(user_id) -> bool:
    """On the list, whether or not a key is set (the admin console says which)."""
    return isinstance(user_id, int) and user_id in (getattr(config, "OPENAI_USER_IDS", None) or ())


def on_for(user_id) -> bool:
    """This person's replies and check-ins go to OpenAI right now."""
    return listed(user_id) and configured() and time.monotonic() >= _cool_until


def status(user_id) -> str | None:
    """For the admin console. None: not listed. "on": OpenAI answers. "no_key": listed, but this server has no
    OpenAI key, so Claude answers. "cooling": OpenAI refused a moment ago, so Claude answers for a few minutes."""
    if not listed(user_id):
        return None
    if not configured():
        return "no_key"
    return "on" if time.monotonic() >= _cool_until else "cooling"


def answers(user_id) -> dict:
    """Who writes this person's replies and check-ins, in words for the admin console."""
    from cost_tracking import _model_key, model_label
    claude = model_label(_model_key(config.AGENT_LOOP_MODEL))
    ours = model_label(_model_key(model()))
    state = status(user_id)
    rest = "Memory, summaries, reminders and the rest are Claude's."
    if state == "on":
        return {"state": state, "badge": f"Replies: {ours}", "tone": "accent",
                "line": f"Replies and check-in decisions are written by {ours} (OpenAI, paid from credits). {rest} "
                        "If OpenAI cannot answer, Claude does."}
    if state == "no_key":
        return {"state": state, "badge": f"Listed for {ours}, no key", "tone": "yellow",
                "line": f"Listed for {ours}, but this server has no OpenAI key, so {claude} is answering."}
    if state == "cooling":
        return {"state": state, "badge": f"{ours} paused, Claude answering", "tone": "yellow",
                "line": f"Listed for {ours}. OpenAI refused a call a moment ago (its key or its credits), so {claude} "
                        "is answering for a few minutes."}
    return {"state": None, "badge": "", "tone": "", "line": f"Replies and check-in decisions are written by {claude}, like everyone's."}


def fallback(user_id, site: str, err) -> None:
    """Called by the loop when it answers a listed person with Claude instead. A refused key or spent credits
    will not fix themselves in a minute: stop trying for COOL_OFF_S so each turn does not wait on a failure."""
    global _cool_until
    status, code = getattr(err, "status_code", None), getattr(err, "code", None)
    if status in (401, 403) or code in _NO_RETRY_CODES:
        _cool_until = time.monotonic() + COOL_OFF_S
    logger.warning("OPENAI_FALLBACK user=%s site=%s status=%s code=%s err=%s — answered by Claude",
                   user_id, site, status, code, str(err)[:300])


# ── the request ──────────────────────────────────────────────────────────────────────────────────────────────

def _breakpoint(ttl: str) -> dict:
    return {"mode": "explicit", "ttl": ttl}


def _get(block, key, default=None):
    return block.get(key, default) if isinstance(block, dict) else getattr(block, key, default)


def _image_part(block) -> dict | None:
    src = _get(block, "source") or {}
    kind = _get(src, "type")
    if kind == "base64" and _get(src, "data"):
        return {"type": "input_image", "image_url": f"data:{_get(src, 'media_type') or 'image/jpeg'};base64,{_get(src, 'data')}"}
    if kind == "url" and _get(src, "url"):
        return {"type": "input_image", "image_url": _get(src, "url")}
    return None


def _part(block) -> dict | None:
    """One thing the model is shown, in OpenAI's form: words, a picture, or a PDF."""
    kind = _get(block, "type")
    if kind == "text":
        return {"type": "input_text", "text": _get(block, "text")} if _get(block, "text") else None
    if kind == "image":
        return _image_part(block)
    if kind == "document":
        src = _get(block, "source") or {}
        if _get(src, "type") == "base64" and _get(src, "data"):
            media = _get(src, "media_type") or "application/pdf"
            return {"type": "input_file", "filename": "page.pdf", "file_data": f"data:{media};base64,{_get(src, 'data')}"}
    return None


def _tool_output(content):
    """A tool result: a string for almost every tool; parts when the tool hands back something to look at
    (fetch_page on a picture or a PDF)."""
    if isinstance(content, str):
        return content
    parts = [p for p in (_part(b) for b in content or []) if p]
    if all(p["type"] == "input_text" for p in parts):
        return "\n".join(p["text"] for p in parts)
    return parts


def _system_items(system) -> list[dict]:
    """The standing instructions as one developer message with a breakpoint at its end, then whatever follows
    them (this person's page) as another."""
    if not system:
        return []
    blocks = [{"type": "text", "text": system}] if isinstance(system, str) else list(system)
    blocks = [b for b in blocks if _get(b, "text")]
    stored = [i for i, b in enumerate(blocks) if _get(b, "cache_control")]
    cut = stored[-1] + 1 if stored else 0
    items = []
    if cut:
        parts = [{"type": "input_text", "text": _get(b, "text")} for b in blocks[:cut]]
        hour = any((_get(blocks[i], "cache_control") or {}).get("ttl") == "1h" for i in stored)
        parts[-1]["prompt_cache_breakpoint"] = _breakpoint(LONG if hour else SHORT)
        items.append({"role": "developer", "content": parts})
    if blocks[cut:]:
        items.append({"role": "developer", "content": [{"type": "input_text", "text": _get(b, "text")} for b in blocks[cut:]]})
    return items


def _assistant_items(content, seen: set) -> list[dict]:
    if isinstance(content, str):
        return [{"role": "assistant", "content": [{"type": "output_text", "text": content}]}] if content else []
    out = []
    for b in content or []:
        if _ours(b):                             # ours: the item goes back exactly as OpenAI sent it, once
            raw = b.raw                          # (None on the second text part of one message: already sent)
            if raw is not None and id(raw) not in seen:
                seen.add(id(raw))
                out.append(raw)
            continue
        kind = _get(b, "type")                   # not ours (a replayed or hand-built turn): the plain equivalent
        if kind == "text" and _get(b, "text"):
            out.append({"role": "assistant", "content": [{"type": "output_text", "text": _get(b, "text")}]})
        elif kind == "tool_use":
            out.append({"type": "function_call", "call_id": _get(b, "id"), "name": _get(b, "name"),
                        "arguments": json.dumps(_get(b, "input") or {}, default=str)})
    return out


def _user_items(content) -> list[dict]:
    if isinstance(content, str):
        return [{"role": "user", "content": [{"type": "input_text", "text": content}]}] if content else []
    results, parts = [], []
    for b in content or []:
        if _get(b, "type") == "tool_result":
            results.append({"type": "function_call_output", "call_id": _get(b, "tool_use_id"),
                            "output": _tool_output(_get(b, "content"))})
        else:
            part = _part(b)
            if part:
                parts.append(part)
    # Tool results answer the calls just before them, so they go first; anything said beside them follows.
    return results + ([{"role": "user", "content": parts}] if parts else [])


def _tools(tools) -> tuple[list[dict], int | None]:
    out, max_searches = [], None
    for t in tools or []:
        name, kind = _get(t, "name"), str(_get(t, "type") or "")
        if name == "web_search" or kind.startswith("web_search"):
            tool = {"type": "web_search"}
            filters = {k: list(_get(t, k))[:100] for k in ("allowed_domains", "blocked_domains") if _get(t, k)}
            if filters:
                tool["filters"] = filters
            where = _get(t, "user_location") or {}
            if where:
                tool["user_location"] = {"type": "approximate",
                                         **{k: where[k] for k in ("city", "region", "country", "timezone") if where.get(k)}}
            out.append(tool)
            max_searches = _get(t, "max_uses") or max_searches
        elif name and _get(t, "input_schema") is not None:
            # strict False, said out loud. Left unsaid, the Responses API makes every field of a tool required, and
            # the model then writes all of them, empty or false where it has nothing to say. Live, 2026-12-24:
            # log_meal arrived with "items": [] on every meal (read as an empty plate and refused, so each meal
            # took a second call), a climber was saved as experienced=false, and a field already on file was
            # rewritten when he only said where he climbs. Marked, 183 live tool calls carried no empty field.
            out.append({"type": "function", "name": name, "description": _get(t, "description") or "",
                        "parameters": _get(t, "input_schema"), "strict": False})
        else:
            logger.warning("OPENAI_TOOL_SKIPPED name=%s type=%s — no equivalent", name, kind)
    return out, max_searches


def _the_models(item: dict) -> bool:
    """An item the model wrote (its reasoning, a tool call, a search, its text), not one we sent."""
    return not (item.get("type") == "function_call_output" or item.get("role") in ("user", "developer"))


def _marked(item: dict) -> dict:
    """The item with a 30-minute breakpoint on its last part: where a call of this turn ends. Only what the
    person said or a tool handed back is marked; anything else is returned as it is."""
    if item.get("type") == "function_call_output":
        out = item.get("output")
        parts = [{"type": "input_text", "text": out or " "}] if isinstance(out, str) else list(out or [])
        if parts:
            parts[-1] = {**parts[-1], "prompt_cache_breakpoint": _breakpoint(SHORT)}
            return {**item, "output": parts}
    elif item.get("role") == "user" and item.get("content"):
        parts = list(item["content"])
        parts[-1] = {**parts[-1], "prompt_cache_breakpoint": _breakpoint(SHORT)}
        return {**item, "content": parts}
    return item


def request_body(kwargs: dict) -> dict:
    """The Responses API request for one call the reply loop or the check-in built for Claude. Pure."""
    items = _system_items(kwargs.get("system"))
    seen: set = set()
    for m in kwargs.get("messages") or []:
        role, content = m.get("role"), m.get("content")
        if role == "assistant":
            items += _assistant_items(content, seen)
        elif role == "user":
            items += _user_items(content)
        elif role == "system":                   # an operator note mid-conversation; tool-change blocks have no text
            text = "\n\n".join(str(_get(b, "text")) for b in (content if isinstance(content, list) else [])
                               if _get(b, "type") == "text" and _get(b, "text")) if not isinstance(content, str) else content
            if text:
                items.append({"role": "developer", "content": [{"type": "input_text", "text": text}]})
    if kwargs.get("cache_control"):
        # The turn's own breakpoints. OpenAI reads a stored copy only where THIS request carries a breakpoint, so
        # the end of every earlier call of the turn is marked again beside the new end; marked there, the call
        # before this one is read and only what came after it is stored. Marked at the new end alone (live,
        # 2026-12-25, the founder's first texts on Sol): every call of a turn stored his page and the turn so far
        # again, about 12,000 tokens at the storing price, and read none of what the call before had stored.
        for at, item in enumerate(items):
            if at + 1 == len(items) or _the_models(items[at + 1]):
                items[at] = _marked(item)
    tools, max_searches = _tools(kwargs.get("tools"))
    body = {"model": model(), "store": False, "input": items,
            "prompt_cache_options": {"mode": "explicit", "ttl": SHORT}}
    if kwargs.get("max_tokens"):
        body["max_output_tokens"] = int(kwargs["max_tokens"])
    effort = (kwargs.get("output_config") or {}).get("effort")
    if effort:
        body["reasoning"] = {"effort": effort}
    if tools:
        body["tools"] = tools
    if max_searches:
        body["max_tool_calls"] = int(max_searches)
    return body


# ── the answer ───────────────────────────────────────────────────────────────────────────────────────────────

def _block(kind: str, raw=None, **more):
    return SimpleNamespace(type=kind, raw=raw, provider="openai", **more)


def _ours(block) -> bool:
    return getattr(block, "provider", None) == "openai"


def _without_citations(text: str, notes) -> str:
    """OpenAI writes a searched source into the sentence, as "([site](address))", and says where each one sits
    (`url_citation`, start and end). Claude keeps sources beside the text, and the coach texts what the text says,
    so the marks come out here. An address the model typed itself because the person asked for it is not a mark
    and stays."""
    spans = sorted(((n.get("start_index"), n.get("end_index")) for n in notes or [] if n.get("type") == "url_citation"),
                   key=lambda se: se[0] if isinstance(se[0], int) else -1, reverse=True)
    for start, end in spans:
        if not (isinstance(start, int) and isinstance(end, int) and 0 <= start < end <= len(text)):
            continue
        left, right = text[:start].rstrip(" \t"), text[end:].lstrip(" \t")
        joined = not left or not right or left[-1] == "\n" or right[0] in "\n.,;:!?)"
        text = left + ("" if joined else " ") + right
    return _without_raw_marks(text)


# A source mark as the model itself writes it, before the API turns it into "([site](address))": it opens with
# U+E200 and closes with U+E201, its parts ("cite", "turn0search1") split by U+E202. The API leaves it in the text,
# with no `url_citation` to say where it sits, when the search it points at ran in an earlier call of the same turn
# (2026-12-26: "...so his birthday timing works. <mark>" went to a person as "citeturn615224search1turn615224search3").
# These are private-use characters: nothing a person should read has them, so the mark comes out wherever it is.
_RAW_MARK = re.compile("[ \t]*\ue200[^\ue200\ue201\n]{0,400}\ue201")                 # whole
_RAW_MARK_CUT = re.compile("[ \t]*\ue200[A-Za-z_]*(?:\ue202[A-Za-z0-9_]+)*")           # cut off before its close
_PRIVATE_USE = re.compile("[\ue200-\ue2ff]")


def _without_raw_marks(value):
    """Text, or what a tool call was given (strings at any depth), without OpenAI's own source marks."""
    if isinstance(value, dict):
        return {k: _without_raw_marks(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_without_raw_marks(v) for v in value]
    if not isinstance(value, str) or not _PRIVATE_USE.search(value):
        return value
    cleaned = _PRIVATE_USE.sub("", _RAW_MARK_CUT.sub("", _RAW_MARK.sub("", value)))
    logger.info("OPENAI_RAW_SOURCE_MARK removed chars=%d", len(value) - len(cleaned))
    return cleaned


def reply_from(data: dict):
    """OpenAI's response as the loops read Claude's: `content` blocks, `stop_reason`, `usage`. Pure."""
    blocks, searches, refused = [], 0, False
    for item in data.get("output") or []:
        kind = item.get("type")
        if kind == "message":
            first = True
            for part in item.get("content") or []:
                text = part.get("text") if part.get("type") == "output_text" else part.get("refusal") if part.get("type") == "refusal" else None
                refused = refused or part.get("type") == "refusal"
                if text is None:
                    continue
                notes = part.get("annotations") or None
                blocks.append(_block("text", raw=item if first else None, text=_without_citations(text, notes),
                                     citations=notes))
                first = False
            if first:                            # a message with nothing readable still goes back in its place
                blocks.append(_block("message", raw=item))
        elif kind == "function_call":
            try:
                args = json.loads(item.get("arguments") or "{}")
            except (TypeError, ValueError):
                args = {}
            blocks.append(_block("tool_use", raw=item, id=item.get("call_id"), name=item.get("name"),
                                 input=_without_raw_marks(args) if isinstance(args, dict) else {}))
        elif kind == "web_search_call":
            action = item.get("action") or {}
            if action.get("type") in (None, "search"):
                searches += 1
            query = action.get("query") or next(iter(action.get("queries") or []), None)
            blocks.append(_block("server_tool_use", raw=item, id=item.get("id"), name="web_search",
                                 input={"query": query} if query else {}))
        elif kind == "reasoning":
            blocks.append(_block("thinking", raw=item, thinking=""))
        else:
            blocks.append(_block(str(kind or "unknown"), raw=item))
    why = (data.get("incomplete_details") or {}).get("reason")
    if any(b.type == "tool_use" for b in blocks):
        stop = "tool_use"
    elif data.get("status") == "incomplete" and why == "max_output_tokens":
        stop = "max_tokens"
    elif refused or why == "content_filter":
        stop = "refusal"
    else:
        stop = "end_turn"
    u = data.get("usage") or {}
    d = u.get("input_tokens_details") or {}
    read, wrote = int(d.get("cached_tokens") or 0), int(d.get("cache_write_tokens") or 0)
    long_ = min(wrote, int((d.get("cache_write_tokens_details") or {}).get("ttl_12h_tokens") or 0))
    usage = SimpleNamespace(
        # OpenAI's input_tokens is everything sent; ours is the part neither read from a stored copy nor stored.
        input_tokens=max(0, int(u.get("input_tokens") or 0) - read - wrote),
        cache_read_input_tokens=read, cache_creation_input_tokens=wrote,
        cache_creation=SimpleNamespace(ephemeral_1h_input_tokens=long_, ephemeral_5m_input_tokens=wrote - long_),
        output_tokens=int(u.get("output_tokens") or 0),
        server_tool_use=SimpleNamespace(web_search_requests=searches))
    return SimpleNamespace(id=data.get("id"), model=data.get("model") or model(), content=blocks, stop_reason=stop,
                           usage=usage, provider="openai")


def model_of(resp, default: str) -> str:
    """The model that wrote this answer, for the cost row and the saved turn."""
    return (getattr(resp, "model", None) or model()) if getattr(resp, "provider", None) == "openai" else default


def as_claude(messages: list) -> list:
    """The conversation so far in Claude's own form, for a turn OpenAI began and Claude has to finish: what the
    model said and the tools it called stay, its private reasoning and its own searches go (Claude cannot read
    them). Messages that are not ours pass through untouched."""
    out = []
    for m in messages:
        content = m.get("content")
        if m.get("role") != "assistant" or not isinstance(content, list) or not any(_ours(b) for b in content):
            out.append(m)
            continue
        kept = []
        for b in content:
            if _get(b, "type") == "text" and _get(b, "text"):
                kept.append({"type": "text", "text": _get(b, "text")})
            elif _get(b, "type") == "tool_use":
                kept.append({"type": "tool_use", "id": _get(b, "id"), "name": _get(b, "name"), "input": _get(b, "input") or {}})
        if kept:
            out.append({"role": "assistant", "content": kept})
    return out


# ── the call ─────────────────────────────────────────────────────────────────────────────────────────────────

def _http():
    global _client
    if _client is None:
        import httpx
        _client = httpx.Client(timeout=float(getattr(config, "OPENAI_TIMEOUT_S", 120)))
    return _client


def _post(body: dict):
    """One HTTP request. Returns (status, json or None, headers). Apart from tests, the only thing that talks to OpenAI."""
    r = _http().post(URL, json=body, headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}",
                                               "Content-Type": "application/json"})
    try:
        data = r.json()
    except ValueError:
        data = None
    return r.status_code, data, r.headers


def _wait(headers, attempt: int) -> float:
    try:
        if headers.get("retry-after-ms"):
            return min(5.0, float(headers["retry-after-ms"]) / 1000)
        if headers.get("retry-after"):
            return min(5.0, float(headers["retry-after"]))
    except (TypeError, ValueError):
        pass
    return min(5.0, 0.5 * (2 ** attempt))


def create(**kwargs):
    """messages.create, answered by OpenAI. Raises BridgeError when it cannot (the caller falls back to Claude)."""
    if not configured():
        raise BridgeError(None, "no_key", "OPENAI_API_KEY is not set")
    body = request_body(kwargs)
    tries = 1 + max(0, int(getattr(config, "OPENAI_MAX_RETRIES", 2)))
    last = None
    for attempt in range(tries):
        try:
            status, data, headers = _post(body)
        except Exception as e:  # noqa: BLE001 — a timeout or a dropped connection: asking again is safe
            last = BridgeError(None, "connection", f"{type(e).__name__}: {e}")
            if attempt + 1 < tries:
                time.sleep(_wait({}, attempt))
            continue
        if status == 200 and isinstance(data, dict) and data.get("status") != "failed" and not data.get("error"):
            return reply_from(data)
        err = (data or {}).get("error") or {}
        code = err.get("code") or err.get("type")
        last = BridgeError(status, code, err.get("message") or f"HTTP {status}")
        again = (status in (500, 502, 503, 504) or (status == 429 and code not in _NO_RETRY_CODES)
                 or code in _RETRY_CODES) and str(headers.get("x-should-retry", "")).lower() != "false"
        if not again or attempt + 1 >= tries:
            break
        time.sleep(_wait(headers, attempt))
    raise last
