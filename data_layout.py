"""
A text that reports data is laid out; a text that talks is not.

Founder, 2026-12-09, on the recap demos: "the wall of text might be too much ngl. we can better format the text
and stuff to make it much more structured", then "add more spaces ... more bold", then "add more bullet points".
The recap got labelled lines (day_recap.layout). On 2026-12-10: "keep in mind this should also be the default
formatting for log texts and stuff like that."

The same night a meal log went out as: "I logged the steak bowl and the yogurt: 1170 cal, 83g protein for the
day. The steak is 620 cal and 62g protein, worked out from the 0.65 lb on the package. The yogurt is 130 cal and
12g from its label. The sides are my guesses: about 1 cup rice, 1 oz feta, 1/2 cup mango pico, 3 tbsp guac salsa
and 1 tbsp chimichurri." Every number is right and none of them can be found at a glance.

Division of labour:
  - the coach decides WHEN a text is data and writes it as labelled lines (`label: item · item`), choosing its own
    labels. PROMPT_BLOCK says how and when; there is no list of labels in code.
  - code only renders: each label in bold capitals on its own line, each item a bullet under it, a blank line
    between groups. A reply without labelled lines is returned untouched.

A labelled line is recognised by its shape, which a sentence in the coach's standard voice never has: it starts
at the beginning of a line with one to three LOWERCASE words and a colon. A sentence starts with a capital; a time
("12:30pm: lecture") starts with a digit; a link has "//" after its colon. One labelled line with one item is not a
layout either (it is a sentence with a colon in it), so it is left alone.

DATA_TEXT_LAYOUT_ENABLED off = no prompt block, and only a recap_day reply is laid out, as before.
"""
from __future__ import annotations

import logging
import re

import config

logger = logging.getLogger("cued.data_layout")

LABEL_RE = re.compile(r"^(?P<label>[a-z][a-z']*(?: [a-z][a-z']*){0,2})\s*:\s*(?P<items>(?!//)\S.*)$")
_NOT_LABELS = frozenset({"http", "https", "ps", "eg", "ie", "re", "note", "btw", "also yes", "ok", "lol"})
ITEM_SEP_RE = re.compile(r"\s+·\s+")

PROMPT_BLOCK = (
    "## LAYING OUT A TEXT THAT REPORTS DATA (for these texts this replaces 'no headers, no bold, no bullet symbols')\n"
    "Some of what you send is read; some is scanned. When the text is data they will scan (what you just logged "
    "with its numbers, a correction with the new total, what is left for the day, the day's or the week's schedule, "
    "reminders you set or moved, a plan with several parts), write it as labelled lines and code lays it out: each "
    "label in bold capitals on its own line, each item a bullet under it.\n"
    "  logged: steak 0.65 lb, 620 cal, 62g protein · yogurt, 130 cal, 12g protein\n"
    "  my guesses: 1 cup rice · 1 oz feta · 1/2 cup mango pico · 3 tbsp guac salsa\n"
    "  today: 1,170 cal · 83g protein\n"
    "  Anything off?\n"
    "How: a label is one to three lowercase words you choose for what the group is (logged, fixed, my guesses, "
    "today, left today, set, moved, on today, this week), then a colon. Items are separated by ' · ', a few words "
    "each, and they keep the specific numbers and the brand or amount you used. Under the labelled lines, at most "
    "ONE plain sentence: the question, or the one thing worth knowing. Nothing before the first label. It is one "
    "text: never put '---' between labelled lines. Write the lines in exactly this form and let code draw them: no "
    "capital headings, no dashes or bullets, no asterisks from you.\n"
    "When not to: talking. Advice, a reaction, encouragement, a question, an explanation, an answer that is one "
    "fact all stay plain sentences. One item with its total is a sentence too (\"I logged the shake: 160 cal and 30g "
    "protein. You're at 1,330 cal and 113g.\"), not a layout. Lay a text out when there are two or more items, or "
    "an item plus your guesses, or several numbers they would otherwise have to dig out of a paragraph. If you "
    "also have something to say (the food is light on protein, tomorrow's plan), say it as the one sentence under "
    "the lines or in a second text after '---', in plain words."
)


def enabled() -> bool:
    return bool(getattr(config, "DATA_TEXT_LAYOUT_ENABLED", False))


def prompt_block() -> str | None:
    return PROMPT_BLOCK if enabled() else None


def _label(line: str):
    m = LABEL_RE.match(line.strip()) if line else None
    if not m or m.group("label") in _NOT_LABELS:
        return None
    return m


HEADING_RE = re.compile(r"^[*_#\s]*(?P<h>[A-Z][A-Z0-9 ,'&/-]{1,30}?)\s*:?[*_\s]*$")
BULLET_RE = re.compile(r"^\s*[-*•]\s+(?P<item>\S.*)$")


LEAD_IN_RE = re.compile(r"^(?:(?:I|I've|i|i've)\s+)?(?P<h>[A-Za-z][A-Za-z' ]{2,24}?)\s*:\s*$")


def _lead_in(lines: list[str], i: int) -> str | None:
    """A short lead-in the coach wrote over its own dashes ('I logged:' then '- Grüns, 1 pack: 35 cal'), live
    2026-12-10 (user 108). Rendered as the heading it stands for (LOGGED) so the list does not go out half-drawn.
    Only when it is a few words ending in a colon with at least two dash items right under it."""
    m = LEAD_IN_RE.match(lines[i].strip())
    if not m or len(m.group("h").split()) > 3:
        return None
    under = []
    for l in lines[i + 1:]:
        if not l.strip():
            break
        if not BULLET_RE.match(l):
            break
        under.append(l)
    return m.group("h").strip() if len(under) >= 2 else None


def _heading(lines: list[str], i: int) -> str | None:
    """A heading the coach drew itself: a short line in capitals with a bullet right under it. Live 2026-12-10 the
    model wrote the layout out by hand about one time in three ('LOGGED' then '- 3 scrambled eggs ...', or
    '**SET, SATURDAY**'); it is rendered the same as the labelled form instead of going out half-drawn."""
    m = HEADING_RE.match(lines[i])
    if not m or sum(c.isalpha() for c in m.group("h")) < 2:
        return None
    nxt = next((l for l in lines[i + 1:] if l.strip()), "")
    return m.group("h").strip() if BULLET_RE.match(nxt) else None


def is_data_text(text: str) -> bool:
    """Labelled lines the coach meant as a layout: two or more of them, or one that carries several items; or a
    layout it drew by hand (a capitals heading over bullets)."""
    lines = (text or "").split("\n")
    hits = [m for m in (_label(l) for l in lines) if m]
    if len(hits) >= 2 or any(ITEM_SEP_RE.search(m.group("items")) for m in hits):
        return True
    return any(_heading(lines, i) or _lead_in(lines, i) for i in range(len(lines)))


def _lay_out_one(text: str) -> str:
    from workouts.summary_card import bold
    if not is_data_text(text):
        return text
    lines = text.split("\n")
    out, in_section = [], False
    for i, line in enumerate(lines):
        m = _label(line)
        head = None if m else (_heading(lines, i) or _lead_in(lines, i))
        bullet = BULLET_RE.match(line) if in_section else None
        if m or head:
            if out and out[-1].strip():
                out.append("")
            out.append(bold((m.group("label") if m else head).upper()))
            if m:
                out.extend(f"• {x.strip()}" for x in ITEM_SEP_RE.split(m.group("items").strip()) if x.strip())
            in_section = True
        elif bullet:
            out.append(f"• {bullet.group('item').strip()}")
        elif not line.strip():
            if out and out[-1].strip():
                out.append("")
            in_section = False
        else:
            if in_section and out and out[-1].strip():
                out.append("")                     # the plain sentence under the lines stands apart
            out.append(line)
            in_section = False
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def layout(text: str) -> str:
    """Each text of the reply (split on '---') laid out on its own. A reply with no labelled lines comes back
    exactly as it went in."""
    if not text or ":" not in text:
        return text
    parts = re.split(r"(\n?\s*---\s*\n?)", text)
    laid = [p if i % 2 else _lay_out_one(p.strip("\n")) for i, p in enumerate(parts)]
    out = "".join(laid)
    return out if any(a != b.strip("\n") for a, b in zip(laid[::2], parts[::2])) else text
