"""
Inbound buffer band by text shape (founder 2026-11-20: "takes forever to reply… but we
don't want to miss texts either").

The buffer exists to catch a double-text. 45 days of prod iMessage turns (2026-11-20):

    first text shape          turns   got a follow-up   p50 gap
    ends in ?                    65         22%           8.8s
    ends in . or !               15         13%          25.4s
    ≤2 words, no punctuation    332         26%           6.6s
    3–6 words, no punctuation   264         34%           6.6s
    7+ words, no punctuation    259         28%          10.2s

A text that reads COMPLETE — a question, a direct ask, terminal punctuation — is the one
least likely to be the first half of a thought, so it waits the shorter
REPLY_BUFFER_COMPLETE_S. Everything else (fragments, bare acks, trailing conjunctions,
an ellipsis) keeps REPLY_BUFFER_S. A follow-up that lands after the short band flushes
is NOT lost: it becomes a continuation turn (message_buffer), the model sees the reply
that already went out, and answers only what's new (or 👍s if it was covered).

Photos and onboarding are decided in app.py and never come through here.
"""
from __future__ import annotations

import re

import config

# A direct ask / imperative that is a whole request on its own.
_DIRECT_ASK = re.compile(
    r"^(?:(?:hey|yo|ok|okay|also|and|so|wait|quick q|question)[,!.\s]+)?"
    r"(?:what|whats|what's|what’s|how|when|where|which|why|who|can|could|would|will|"
    r"do|does|did|is|are|am|should|wyd|wya|send|show|gimme|give me|get me|text me|"
    r"pull up|log|add|move|cancel|delete|remind|set|make|build|change|swap|"
    r"tell me|lmk|let me know)\b",
    re.IGNORECASE,
)
# Trailing words that say "more is coming".
_DANGLING = re.compile(
    r"\b(?:and|but|or|so|then|because|cuz|cause|since|also|plus|like|with|for|to|the|a|an|my|"
    r"i|im|i'm|it|its|it's|that|this|when|if|at|in|on|of)$",
    re.IGNORECASE,
)
# Closing acks / one-word reactions: ambiguous on their own ("yeah" → "I did legs").
_BARE = re.compile(r"^(?:ok|okay|k|kk|ya|yea|yeah|yep|yup|nah|no|nope|sure|bet|lol|lmao|haha|ha|"
                   r"wait|hmm|hm|oh|ohh|true|fr|facts|word|ight|aight|alr|cool|nice|same|"
                   r"yes|y|n|ty|thx|thanks|np|wow|damn|ugh|idk|mb|rip)[.!]*$", re.IGNORECASE)


def looks_complete(text: str) -> bool:
    """True when the text reads as a whole thought: a question, a direct ask, or a
    sentence with terminal punctuation. False for fragments, trailing conjunctions,
    an ellipsis, bare acks, and anything empty."""
    t = (text or "").strip()
    if not t:
        return False
    if t.endswith("...") or t.endswith("…"):
        return False
    if _BARE.match(t):
        return False
    if t.endswith("?"):
        return True
    words = t.split()
    if _DANGLING.search(t):
        return False
    if t[-1] in ".!" and not t.endswith(".."):
        return True
    if len(words) <= 1:
        return False
    if _DIRECT_ASK.match(t):
        return True
    return False


def pick_reply_band(text: str) -> tuple:
    """The post-onboarding text band: REPLY_BUFFER_COMPLETE_S for a complete-looking text
    when ADAPTIVE_REPLY_BAND_ENABLED, else REPLY_BUFFER_S."""
    if getattr(config, "ADAPTIVE_REPLY_BAND_ENABLED", True) and looks_complete(text):
        return config.REPLY_BUFFER_COMPLETE_S
    return config.REPLY_BUFFER_S


# ── No-wait replies (config.NO_WAIT_REPLY_ENABLED, turn_gate.py) ──────────────────────────
# With the wait gone, the only texts still held back are the ones that plainly are not
# finished. Deliberately narrower than _DANGLING: "log it", "i did that", "count me in" end
# in words _DANGLING lists and are whole thoughts. These endings cannot close a sentence.
_UNFINISHED_TAIL = re.compile(r"(?:\b(?:and|but|or|because|cuz|bc|plus|with|the|a|an|my|if)|,)$", re.IGNORECASE)
# A text that is nothing but a lead-in: the point is in the next one.
_LEAD_IN_ONLY = re.compile(
    r"^(?:wait|also|oh|ok so|okay so|so|and|one more thing|another thing|quick question|quick q|question|"
    r"wait one more thing|oh and|oh wait|actually|hold on|hold up)[\s,.!:]*$", re.IGNORECASE)


def looks_unfinished(text: str) -> bool:
    """True when the newest line of the text says more is coming: a trailing conjunction or
    article, a comma, an ellipsis, or a bare lead-in ("wait", "one more thing")."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return False
    t = lines[-1]
    if t.endswith("...") or t.endswith("…"):
        return True
    if _LEAD_IN_ONLY.match(t):
        return True
    return bool(_UNFINISHED_TAIL.search(t))


def no_wait_for(user_id) -> bool:
    """No-wait replies apply to this person: the switch is on and, when a trial list is set,
    they are on it."""
    if not getattr(config, "NO_WAIT_REPLY_ENABLED", False):
        return False
    ids = getattr(config, "NO_WAIT_USER_IDS", None)
    return (not ids) or (user_id in ids)


def is_bare_media(message: dict | None) -> bool:
    """A buffered message (message_buffer's dict) that is a photo or a file with no words: the
    caption or the ask usually follows it. A PDF's body carries its "[file attached: …]" marker;
    the words are what is left once that is taken out."""
    m = message or {}
    if not (m.get("images") or m.get("image_url") or m.get("documents")):
        return False
    words = (m.get("body") or "").strip()
    if m.get("documents") and words:
        from inbound_files import split_file_markers
        words = split_file_markers(words)[0].strip()
    return not words


def start_delay(newest: dict | None) -> float:
    """Seconds after a no-wait text is buffered before its turn starts. A photo with no words waits
    NO_WAIT_PHOTO_START_DELAY_S so a caption sent just behind it joins before the first model call,
    instead of throwing that call away (it cannot act before NO_WAIT_PHOTO_FLOOR_S anyway); every
    other text waits NO_WAIT_START_DELAY_S."""
    base = float(getattr(config, "NO_WAIT_START_DELAY_S", 0.5))
    if is_bare_media(newest):
        return max(base, float(getattr(config, "NO_WAIT_PHOTO_START_DELAY_S", base)))
    return base


def act_floor(text: str, *, bare_photo_last: bool = False) -> float:
    """Seconds after the newest text before a no-wait turn may act. A poll vote (polls.py:
    '[picked "…" on the poll "…"]') or a tapback is a tap, a whole answer by construction: no floor.
    bare_photo_last — the newest message is a photo with no words: its caption usually
    follows, so the turn holds at least NO_WAIT_PHOTO_FLOOR_S (the model reads the photo
    meanwhile)."""
    if bare_photo_last:
        return max(float(getattr(config, "NO_WAIT_ACT_FLOOR_S", 0.0)),
                   float(getattr(config, "NO_WAIT_PHOTO_FLOOR_S", 0.0)))
    t = (text or "").strip()
    if t.startswith(('[picked "', "[reacted ")) and t.endswith("]") and "\n" not in t:
        return 0.0
    floor = float(getattr(config, "NO_WAIT_ACT_FLOOR_S", 0.0))
    if looks_unfinished(text):
        floor = max(floor, float(getattr(config, "NO_WAIT_UNFINISHED_FLOOR_S", floor)))
    return floor
