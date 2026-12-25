"""
A text that reports data is laid out; a text that talks is not. One rule, one renderer, every path.

Founder, 2026-12-09, on the recap demos: "the wall of text might be too much ngl. we can better format the text
and stuff to make it much more structured", then "add more spaces ... more bold", then "add more bullet points".
On 2026-12-10: "keep in mind this should also be the default formatting for log texts and stuff like that."

The first version (2026-12-10 morning) taught the reply loop and rendered there. By that evening it had needed a
patch for setup ("one paragraph" outranked it) and another for one more way the model drew a list ("I logged:"
over dashes). Founder, that night: "the solution that you proposed is going back towards the 'fix one specific
thing now because it showed up as an issue' and moving away from the 'make a adaptable and flexible solution in
general'". So this is the general shape:

  ONE RULE      rule() is part of the voice prompt itself (agent_loop._voice_prompt), the prefix every path that
                writes a text already reads: replies, setup, check-ins, follow-ups, reminders, recaps. No path
                states its own layout rule; a path may still limit how much is SAID.
  ONE RENDERER  layout() runs at the one door every outbound text takes (sms.send_sms), so a text is drawn the
                same whoever wrote it.
  STRUCTURE     the renderer recognises a list with a heading over it, however it was written, plus the compact
                `label: item · item` line. It does not know any label and does not enumerate forms:
                  - list items are lines that start with a list marker (- * •)
                  - a heading is a SHORT line directly above list items (plain, in capitals, in **asterisks**,
                    ending in a colon, "I logged:" ...). A sentence above a list is a sentence, not a heading.
                  - a compact line is `label: a · b · c` with a short label and items that are phrases, not
                    sentences. A list whose items are all compact lines is drawn as those groups (one level). A lone `label: one thing` belongs to a layout only beside others, and only when
                    the label is written in lowercase (the convention the rule teaches; a sentence starts with
                    a capital).
                Anything else is returned exactly as written.

Rendered the same everywhere: each heading in bold capitals on its own line, each item a bullet under it, a
blank line between groups, plain sentences set apart.

DATA_TEXT_LAYOUT_ENABLED off = no rule in the prompt and nothing rendered at the door.
"""
from __future__ import annotations

import logging
import re

import config

logger = logging.getLogger("cued.data_layout")

ITEM_SEP_RE = re.compile(r"\s+·\s+")
BULLET_RE = re.compile(r"^\s*[-*•]\s+(?P<item>\S.*)$")
INLINE_RE = re.compile(r"^(?P<label>[A-Za-z][A-Za-z']*(?: [A-Za-z][A-Za-z']*){0,2})\s*:\s*(?P<items>(?!//)\S.*)$")
_SENTENCE_INSIDE_RE = re.compile(r"[.?!]\s+[A-Za-z]")
_MARKUP_RE = re.compile(r"^[\s*_#>]+|[\s*_]+$")
_NOT_LABELS = frozenset({"http", "https", "ps", "eg", "ie", "re", "ok", "lol", "btw", "note"})
HEADING_MAX_WORDS, HEADING_MAX_CHARS = 4, 32
OLD_RULE = ("- No markdown, no headers, no bold, no bullet symbols. Numbers for exercise lists,\n"
            "  dashes for sub-items. Line breaks for scannability in longer messages.")
NEW_RULE = ("- What you SAY is plain sentences: no markdown, no headers, no bold, no bullet symbols in talk. A text\n"
            "  that reports data is laid out instead (LAYING OUT A TEXT THAT REPORTS DATA, at the end of this guide).\n"
            "  Numbers for exercise lists.")

RULE = (
    "## LAYING OUT A TEXT THAT REPORTS DATA\n"
    "This holds for everything you write, on every path: a reply, a setup turn, a check-in, a follow-up, a "
    "reminder, a recap. Some of what you send is read; some is scanned. When the text is data they will scan (what "
    "you just logged with its numbers, a correction with the new total, what is left for the day, a day's or a "
    "week's schedule, reminders you set or moved, a recap, a plan with several parts), write it as a list with a "
    "heading and code draws it the same way everywhere: the heading in bold capitals on its own line, each item a "
    "bullet under it, space between groups.\n"
    "Write it compactly, one line per group, `label: item · item · item`:\n"
    "  logged: steak 0.65 lb, 620 cal, 62g protein · yogurt, 130 cal, 12g protein\n"
    "  my guesses: 1 cup rice · 1 oz feta · 1/2 cup mango pico\n"
    "  today: 1,170 cal · 83g protein\n"
    "  Anything off?\n"
    "A label is one to three lowercase words you choose for what the group is (logged, fixed, my guesses, today, "
    "left today, set, moved, on today, this week), then a colon. Items are a few words each, separated by ' · ', and "
    "keep the specific numbers and the brand or amount you used. A short heading line with its items under it, one "
    "per line starting with '- ', is read the same way. Do not draw it yourself beyond that: no capitals, no "
    "asterisks, no bullet symbols.\n"
    "Under the groups, at most ONE plain sentence: the question, or the one thing worth knowing. Nothing before "
    "the first group. It is one text: never put '---' between groups. A limit on how much you say (\"1-3 short "
    "sentences\", \"one line\") is about that sentence, not about the groups.\n"
    "When not to: talking. Advice, a reaction, encouragement, a question, an explanation, an answer that is one "
    "fact all stay plain sentences. One item with its total is a sentence too (\"I logged the shake: 160 cal and "
    "30g protein. You're at 1,330 cal and 113g.\"). Lay a text out when there are two or more items, or an item "
    "plus your guesses, or several numbers they would otherwise have to dig out of a paragraph. If you also have "
    "something to say, say it as the one sentence under the groups or in a second text after '---', in plain words."
)


def enabled() -> bool:
    return bool(getattr(config, "DATA_TEXT_LAYOUT_ENABLED", False))


def rule() -> str | None:
    return RULE if enabled() else None


CLOSING = (
    "## THE SHAPE OF WHAT YOU SEND (the last check before you write, whatever path this is)\n"
    "Does this text report data: two or more things logged, an item plus your guesses, a correction with the new "
    "total, a schedule, reminders set? Then write that part as groups, `label: item · item`, one line each, exactly "
    "as LAYING OUT A TEXT THAT REPORTS DATA says, and put your sentence or question on a plain line under them. Any "
    "limit above on sentences, lines or paragraphs is about what you SAY, not about the groups. If it is talk, it is "
    "plain sentences.")

# The day's totals against their targets are a picture the coach can send (the macros stat card). With the layout
# rule the last thing the coach reads, it wrote them as a `today` group every time and the card stopped going
# out: 3 macros cards in the ten days before 2026-12-11, none after. Live 2026-12-12 (user 132): "What did I eat
# today" got three text sections. Founder: "a stat card followed by the text would have been great".
CLOSING_DAY_CARD = (
    "One thing above is a picture, not a group: today's totals against their targets. When they ask about their "
    "day (what they ate, how it is going, what is left), send the macros card with first=true (send_stat_card) "
    "and write under it only what the card does not show, the list of what they ate and your one sentence, with "
    "no `today` group. After an ordinary log or a correction the `today` line stays in your text.")


def day_card_line() -> str | None:
    """Added under the pointer on the path that has send_stat_card (a reply turn: agent_loop.run_agent_loop).
    Not on check-ins, follow-ups or tasks: they have no card to send."""
    if enabled() and getattr(config, "STAT_CARD_TOOL_ENABLED", False) and getattr(config, "DAY_CARD_FIRST_ENABLED", False):
        return CLOSING_DAY_CARD
    return None


# Something they will copy or tap goes alone. On a phone a press on a bubble copies the whole bubble, so a code or an
# address inside a sentence has to be picked out by hand, and a link at the end of a sentence loses its preview. Some
# paths already did this because a tool sends the link (the invite, the gym line, a study room); a path that writes
# the link itself did not: on 2026-12-14 the computer's first live result put the booking link at the end of a
# sentence. Founder, 2026-12-24, on making it one rule for every path: "yeah do this also".
COPYABLE_HEAD = "## THE SHAPE OF WHAT YOU SEND (the last check before you write, whatever path this is)"
COPYABLE = (
    "One more check, on every path. Is there something in this text they will copy or tap: a link, a code, a "
    "street address, an email, a phone number, an order or confirmation number? It goes alone in its own text, "
    "after `---`, with nothing else in that text, and the text before it says what it is. Inside a sentence they "
    "have to pick it out by hand; alone, one press copies exactly it and a link shows as a card. This is about "
    "where such a thing goes when you are already sending it, never a reason to send one, and that text does not "
    "count against how many texts you send. When a tool texts the link itself (an invite, their profile, a booking "
    "or connect link), that is already its own text: do not paste it as well. Several links they asked for go "
    "together in one text, each on its own line under its label.")


def copyable_on(user=None) -> bool:
    """On for everyone, or for this person (the trial list, trial.py)."""
    import trial
    return trial.on("COPYABLE_OWN_TEXT_ENABLED", user)


def closing_line(user=None) -> str | None:
    """The pointer every loop-based context ends on (agent_loop.build_loop_context). The rule is long and sits in
    the cached voice prefix, far from the turn. Live 2026-12-11: with the rule only there, a path block that comes
    after it (setup: "the way a friend asks", one question) won, and three of nine mid-setup logs were laid out.

    `user`: whose context it is. The copyable check is a second paragraph under the same heading for the people it
    is on for; with the data layout off it stands under the heading alone."""
    parts = [CLOSING] if enabled() else []
    if copyable_on(user):
        parts.append(COPYABLE if parts else f"{COPYABLE_HEAD}\n{COPYABLE}")
    return "\n".join(parts) or None


def in_voice(voice: str) -> str:
    """The voice prompt with the rule in it (and the old 'no headers, no bullets' line narrowed to talk)."""
    if not enabled():
        return voice
    return voice.replace(OLD_RULE, NEW_RULE) + "\n\n" + RULE


# ── recognising structure ────────────────────────────────────────────────────

def _heading_text(line: str) -> str | None:
    """`line` as a heading, when it is short enough to be one: markup, a trailing colon and a leading 'I' dropped."""
    h = _MARKUP_RE.sub("", line or "").strip()
    if h.endswith(":"):
        h = h[:-1].rstrip()
    h = re.sub(r"^(?:I|I've|I have)\s+", "", h)
    if not h or len(h) > HEADING_MAX_CHARS or len(h.split()) > HEADING_MAX_WORDS:
        return None
    if re.search(r"[.?!;]", h) or sum(c.isalpha() for c in h) < 2 or BULLET_RE.match(line) or h[0].isdigit():
        return None
    return h


def _inline(line: str):
    """(label, [items]) for a compact `label: a · b` line; None when it is not one (a sentence with a colon, a
    time, a link, or a 'list' whose items are sentences)."""
    m = INLINE_RE.match((line or "").strip())
    if not m or m.group("label").lower() in _NOT_LABELS:
        return None
    items = [x.strip() for x in ITEM_SEP_RE.split(m.group("items").strip()) if x.strip()]
    if any(_SENTENCE_INSIDE_RE.search(x) for x in items):
        return None
    return m.group("label"), items


def _parse(text: str) -> list[tuple]:
    """The text as blocks: ('group', heading, [items]) | ('line', text) | ('blank',). Compact lines and
    heading-over-list blocks become groups; a lone lowercase `label: one thing` is a candidate group, decided by
    is_data_text; everything else is a line."""
    lines = (text or "").split("\n")
    out, i = [], 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            out.append(("blank",))
            i += 1
            continue
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if BULLET_RE.match(nxt) and not BULLET_RE.match(line):
            head = _heading_text(line)
            if head:
                items, j = [], i + 1
                while j < len(lines) and BULLET_RE.match(lines[j]):
                    items.append(BULLET_RE.match(lines[j]).group("item").strip())
                    j += 1
                # A list whose every item is itself a group ("- lunch: wings · rice", "- dinner: ...") is two levels
                # of data, and a text has one: each item becomes its own group and the heading over them, which
                # now holds nothing, is dropped. Live 2026-12-11 (user 103): two meals written under "Logged" went
                # out as three long bullets with the separators still in them.
                subs = [_inline(x) for x in items]
                if len(items) >= 2 and all(subs) and any(len(sub[1]) >= 2 for sub in subs):
                    out.extend(("group", sub[0], sub[1], "compact") for sub in subs)
                else:
                    out.append(("group", head, items, "list"))
                i = j
                continue
        inl = _inline(line)
        if inl and len(inl[1]) >= 2:
            out.append(("group", inl[0], inl[1], "compact"))
        elif inl and inl[0] == inl[0].lower():
            out.append(("group", inl[0], inl[1], "single"))
        elif BULLET_RE.match(line):
            out.append(("item", BULLET_RE.match(line).group("item").strip(), line))
        else:
            out.append(("line", line))
        i += 1
    return out


def _is_data(blocks: list[tuple]) -> bool:
    groups = [b for b in blocks if b[0] == "group"]
    strong = [b for b in groups if b[3] == "compact" or (b[3] == "list" and len(b[2]) >= 2)]
    return bool(strong) or len(groups) >= 2


def is_data_text(text: str) -> bool:
    """A list with a heading, written as data: at least one group with several items, or two groups."""
    return _is_data(_parse(text))


def is_laid_out(text: str) -> bool:
    """Already drawn (a bullet line is in it): code that reshapes a reply keeps its lines."""
    return "\n• " in f"\n{text or ''}"


def _lay_out_one(text: str) -> str:
    from workouts.summary_card import bold
    blocks = _parse(text)
    if not _is_data(blocks):
        return text
    out: list[str] = []

    def gap():
        if out and out[-1].strip():
            out.append("")

    prev = None
    for b in blocks:
        kind = b[0]
        if kind == "group":
            gap()
            out.append(bold(b[1].upper()))
            out.extend(f"• {x}" for x in b[2])
        elif kind == "item":                       # a list item with no heading over it, inside a data text
            if prev not in ("item", "group"):
                gap()
            out.append(f"• {b[1]}")
        elif kind == "blank":
            gap()
        else:
            if prev in ("group", "item"):
                gap()                              # the plain sentence under the groups stands apart
            out.append(b[1])
        prev = kind
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def layout(text: str) -> str:
    """Each text of the message (split on '---') drawn on its own. A message with no list-with-a-heading in it
    comes back exactly as it went in. Idempotent."""
    if not text or ("\n" not in text and " · " not in text):
        return text
    parts = re.split(r"(\n?\s*---\s*\n?)", text)
    laid = [p if i % 2 else _lay_out_one(p.strip("\n")) for i, p in enumerate(parts)]
    return "".join(laid) if any(a != b.strip("\n") for a, b in zip(laid[::2], parts[::2])) else text


_EMPHASIS_RE = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1")


def plain_emphasis(text: str) -> str:
    """Markdown emphasis never reaches a phone, where it shows as literal asterisks. Live 2026-12-12 (user 56):
    a drawn log went out with '• **Walk:** 10 min' and '**Today so far:** 1540 cal'. Paired ** or __ around text
    is removed and the text kept; a lone asterisk (5*3, a footnote star) is left alone."""
    return _EMPHASIS_RE.sub(lambda m: m.group(2), text or "")


def at_the_door(body: str, user_id=None, message_type: str = "") -> str:
    """Called by sms.send_sms for every outbound text."""
    if not enabled():
        return body
    try:
        laid = plain_emphasis(layout(body))
    except Exception as e:  # noqa: BLE001 — the text goes as written
        logger.warning("DATA_LAYOUT_FAILED user=%s type=%s err=%s", user_id, message_type, e)
        return body
    if laid != body:
        logger.info("DATA_TEXT_LAID_OUT user=%s type=%s chars=%d", user_id, message_type, len(laid))
    return laid
