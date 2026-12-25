"""One tool list for everyone; what differs for a person is said after the stored part (SHARED_TOOL_LIST_ENABLED).

Why. The tool list is the first thing in a request, so it is the front of the stored copy of the coach's standing
instructions (the tools, then the voice, then the routing rules: about 78k tokens on a reply, 41k on a check-in).
The list was built per person and per moment: on iMessage or not, at Berkeley or not, in setup or done, a card
step still to send, a first-conversation turn, a search or a poll still allowed on this check-in. Every different
list is its own stored copy, written at twice the input price (about 65 cents for a reply's) and kept warm on its
own. In the week to 2026-12-24 a reply went out with 15 different lists and a check-in with 5; the standing
instructions were stored 98 times, and that was a quarter of the model bill ($52 of $210).

What this does. Every reply is sent the same list, and every check-in the same list: the one the common case gets
(agent_loop.reply_tools(None), heartbeat.checkin_tools(None)). Where this person's own list differs, one message
right after their text says so in the API's own blocks ("mid-conversation tool changes", Anthropic beta
`inline-tools-2026-09-15`, a `role: "system"` message inside `messages`):

    on the shared list, not theirs          tool_removal, by name
    theirs, not on the shared list          tool_addition carrying the definition
    theirs, in a different form             tool_addition carrying theirs: it replaces the shared one from there on
                                            (web search without the Berkeley location, for someone who is elsewhere)

Someone whose list IS the shared list (iMessage, Berkeley, setup done: about half of last week's replies) is sent
exactly the request they were sent before: no message, no beta header.

A person's own list is still built by the code that always built it, and it is still the only list of what the
coach may call for them. A call to a tool that was withdrawn for them is answered NOT_OFFERED and never runs.

Checked live on claude-opus-5-5, 2026-12-24 (about 20 cents, synthetic text): a request with each kind of block
read the copy stored by a request without any; the model listed and called exactly the tools left after the
blocks; the search tool swapped by value still searched; the turn's own 5-minute breakpoint stored the message
and the next call of the loop read it back. Two things it showed that shaped this file: the Berkeley location IS
part of what is stored (so the swap, not a second list), and a swapped search tool is read again in full, about
1,050 tokens a turn for someone not at Berkeley. Past roughly a thousand such turns a week a second shared list
for them would be cheaper than the swap.

If the API ever refuses the message (a 400), the request goes once more as it was before this file, with their
own list and no message, and the shared list stays off until the process restarts: a saving must never cost
someone their reply.
"""
from __future__ import annotations

import logging

import config

logger = logging.getLogger(__name__)

BETA = "inline-tools-2026-09-15"
# What the coach reads if it calls a tool that was withdrawn for this person. The tool does not run.
NOT_OFFERED = "error: that tool is not available in this thread"

_refused = False            # set once the API has refused a request carrying the message; off until restart


def enabled() -> bool:
    return bool(getattr(config, "SHARED_TOOL_LIST_ENABLED", False)) and not _refused


def _name(tool) -> str | None:
    return tool.get("name") if isinstance(tool, dict) else None


def names(tools) -> list[str]:
    return [n for n in (_name(t) for t in tools or []) if n]


def blocks(shared: list, own: list) -> list[dict]:
    """The blocks that turn the shared list into this person's: removals in the shared list's order, then
    additions (and replacements) in their own list's order. [] when the two are the same."""
    theirs = {_name(t): t for t in own or []}
    everyones = {_name(t): t for t in shared or []}
    out = [{"type": "tool_removal", "tool": {"type": "tool_reference", "name": n}}
           for n in everyones if n not in theirs]
    out += [{"type": "tool_addition", "tool": {"type": "tool_definition", "definition": t}}
            for n, t in theirs.items() if everyones.get(n) != t]
    return out


class Wire:
    """How one turn's tools go out. `tools` is what the request carries; `message` follows the person's text when
    their own list differs from it (None when it does not, or when the shared list is off)."""

    def __init__(self, shared_list, own: list, *, site: str = "", user_id=None):
        self.own = own or []
        self.tools = self.own
        self.message = None
        self.withdrawn: frozenset = frozenset()
        self.site, self.user_id = site, user_id
        if not enabled():
            return
        try:
            shared = shared_list() if callable(shared_list) else shared_list
            if not shared or any(_name(t) is None for t in [*shared, *self.own]):
                return                                   # nothing to share, or a tool the blocks cannot name
            diff = blocks(shared, self.own)
            self.tools = shared
            self.withdrawn = frozenset(names(shared)) - frozenset(names(self.own))
            if diff:
                self.message = {"role": "system", "content": diff}
        except Exception as e:  # noqa: BLE001 — their own list, as before
            logger.warning("SHARED_TOOLS_FAILED site=%s user=%s err=%s", site, user_id, e)
            self.tools, self.message, self.withdrawn = self.own, None, frozenset()

    def after_their_text(self) -> list[dict]:
        """The message to place right after the turn's first user message, as a list to add to `messages`."""
        return [self.message] if self.message is not None else []

    def put(self, kwargs: dict) -> dict:
        """Set the request's tools, and the beta header while the message is part of the request."""
        if self.tools:
            kwargs["tools"] = self.tools
        else:
            kwargs.pop("tools", None)
        if self.message is not None:
            kwargs["extra_headers"] = {**(kwargs.get("extra_headers") or {}), "anthropic-beta": BETA}
        return kwargs

    def fall_back(self, kwargs: dict) -> None:
        """In place: the request as it was before the shared list (their own tools, no message). The rest of the
        turn stays that way."""
        msg = self.message
        self.tools, self.message, self.withdrawn = self.own, None, frozenset()
        if isinstance(kwargs.get("messages"), list):
            kwargs["messages"][:] = [m for m in kwargs["messages"] if m is not msg]
        headers = {k: v for k, v in (kwargs.get("extra_headers") or {}).items() if k != "anthropic-beta"}
        if headers:
            kwargs["extra_headers"] = headers
        else:
            kwargs.pop("extra_headers", None)
        self.put(kwargs)

    def create(self, client, kwargs: dict):
        """messages.create. A 400 on a request that carried the message is tried once more as it was before; if
        that goes through, the shared list is off for the rest of this process. Anything else is raised."""
        try:
            return client.messages.create(**kwargs)
        except Exception as e:  # noqa: BLE001
            if self.message is None or getattr(e, "status_code", None) != 400:
                raise
            first = e
        self.fall_back(kwargs)
        resp = client.messages.create(**kwargs)
        refused(first, site=self.site, user_id=self.user_id)
        return resp


def refused(err, *, site: str = "", user_id=None) -> None:
    global _refused
    _refused = True
    logger.warning("SHARED_TOOLS_REFUSED site=%s user=%s err=%s — sent as before; off until restart", site, user_id, err)


def offered(kwargs: dict) -> list[str]:
    """The tool names a request leaves the model with: its tools, less the removals in its messages, plus the
    additions. For tests and replays, which used to read `tools` alone."""
    have = names(kwargs.get("tools"))
    for m in kwargs.get("messages") or []:
        if not (isinstance(m, dict) and m.get("role") == "system" and isinstance(m.get("content"), list)):
            continue
        for b in m["content"]:
            if not isinstance(b, dict):
                continue
            tool = b.get("tool") or {}
            if b.get("type") == "tool_removal" and tool.get("name") in have:
                have.remove(tool["name"])
            elif b.get("type") == "tool_addition":
                n = _name(tool.get("definition")) if tool.get("type") == "tool_definition" else tool.get("name")
                if n and n not in have:
                    have.append(n)
    return have


def definitions(kwargs: dict) -> list[dict]:
    """The same as `offered`, as the definitions in force (a replaced tool gives its replacement)."""
    have = {_name(t): t for t in kwargs.get("tools") or [] if _name(t)}
    for m in kwargs.get("messages") or []:
        if not (isinstance(m, dict) and m.get("role") == "system" and isinstance(m.get("content"), list)):
            continue
        for b in m["content"]:
            tool = (b.get("tool") or {}) if isinstance(b, dict) else {}
            if b.get("type") == "tool_removal":
                have.pop(tool.get("name"), None)
            elif b.get("type") == "tool_addition" and tool.get("type") == "tool_definition" and _name(tool.get("definition")):
                have[_name(tool["definition"])] = tool["definition"]
    return list(have.values())
