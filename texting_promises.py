"""
Does the coach's own reply promise to text less?

Two things act on that promise: the back-off backstop (agent_loop) puts something behind it in code, and
the check-in's guardrail (heartbeat) waits for the person afterwards. Both must read the same sentences
the same way, and neither may fire on ordinary coaching talk. An independent review on 2026-12-05 found
the first versions matching "I'll ease up on leg volume this week", "I'll dial it down to 2,100 calories",
"I'm backing off the squat weight", "Tell me if it's too much and I'll back off" and "I will not stop
texting you about protein". So:

  - a CLEAR promise names texting itself: "I'll leave you alone", "I'll text you a lot less", "I'll stop
    texting", "I'll stay quiet", "I'll back off on the texts"
  - an AMBIGUOUS one ("I'll back off.", "I'm backing off.", "cutting it way down") counts only when it
    ends its clause AND the reply names texting somewhere ("too many texts", "check-ins", "pings")
  - never inside a conditional ("if it's too much … I'll back off") or a negation ("I will not stop")

promise(text) -> None | "open" | "scoped"   ("scoped": tonight / today / for now)
"""
from __future__ import annotations

import re

_I_WILL = r"(?:i'?ll|i will|i'?m going to|i'?m gonna|ima|imma)"
_ADVERB = r"(?:\s+(?:just|really|definitely|totally|actually|only))?"
_CLEAR_RE = re.compile(
    rf"\b{_I_WILL}{_ADVERB}\s+(?:leave (?:you|u) alone|text (?:you|u) (?:a lot |way |much )?less|stop texting"
    rf"|stay quiet|go quiet|back off (?:on |with )?(?:the |my )?(?:texts?|texting|check-?ins?|pings?|messages?))\b", re.I)
_AMBIGUOUS_RE = re.compile(
    rf"\b{_I_WILL}{_ADVERB}\s+back off\s*(?:[.!,;]|$)"
    rf"|\b(?:i'?m|im) backing off\s*(?:[.!,;]|$)"
    rf"|\bcutting (?:it|them|the texts) (?:way )?down\b(?!\s+to\b)", re.I | re.M)
_ABOUT_TEXTS_RE = re.compile(r"\b(?:texts|texting|messages|check-?ins?|pings?)\b", re.I)
_SCOPED_RE = re.compile(r"\b(?:tonight|today|for now|for the night|rest of the (?:day|night)|this evening)\b", re.I)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+|\s*---\s*")


def promise(text: str | None) -> str | None:
    t = (text or "").replace("’", "'")
    if not t.strip():
        return None
    about_texts = bool(_ABOUT_TEXTS_RE.search(t))
    for sentence in _SENTENCE_SPLIT_RE.split(t):
        m = _CLEAR_RE.search(sentence)
        if m is None and about_texts:
            m = _AMBIGUOUS_RE.search(sentence)
        if m is None:
            continue
        if re.search(r"\bif\b", sentence[:m.start()], re.I):
            continue                                   # "tell me if it's too much and I'll back off"
        return "scoped" if _SCOPED_RE.search(sentence[m.start():]) else "open"
    return None
