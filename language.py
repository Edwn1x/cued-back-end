"""language — the language a person asked to be texted in, and the texts the code writes, in it.

Before 2026-12-30 there was no setting. Asked to text in another language, the coach saved a memory note; asked to go
back, a second note, and both stayed, so every turn had to work out which one was current. The texts the coach wrote
followed the note. The texts the CODE writes (fixed poll options, setup and welcome texts, card link lines, fallbacks,
reminder fallbacks, the nightly recap's closing line) were always English.

What is here:
  • the setting: users.language, a language tag ('es', 'zh-Hans', 'pt-BR'). None = English. Set by the coach's
    set_language tool (SET_LANGUAGE_TOOL), which also retires the memory notes the coach names as the older word on it.
  • what the coach is told (context_block): one line near the top of its context when it is not English.
  • the door (code_text, poll_texts, card_layout): a text the code wrote goes out in their language, translated by a
    small model (config.LANGUAGE_TRANSLATE_MODEL), with links, numbers, `---` bubble breaks and placeholders checked
    to come back as they went in. Any failure (a timeout, a bad answer, a number that changed) sends the English.

Which texts are "written by code": everything that reaches sms.send_sms WITHOUT `as_written=True`. A send site passes
`as_written=True` when the words are not the code's: the coach model's own reply or check-in (written in their
language already, from the context line), or a person's hand (message_type 'admin', the founder's texts, which
stand as typed). Polls: the coach's and the check-in's (source 'coach' / 'heartbeat') are its own words; every other
source (reminder, setup, Sunday review, calendar ask) is the code's. A send site that is missed reaches the
translator with words already in their language, and the translator is told to leave those word for word (and for a
language in another script, a text already in it is never sent to the model at all).

Not here: pictures (stat card and plan card images, the share card) and web pages (the card page, the profile page)
stay English.

Nobody with no language set is touched: no model call and the same bytes on every path.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from collections import OrderedDict

import config

logger = logging.getLogger("cued.language")

SITE = "language.translate"

# Tag → the name the coach and the translator are told. A tag not here is still saved and used; it is shown as given.
NAMES = {
    "es": "Spanish", "es-MX": "Mexican Spanish", "es-ES": "Spanish (Spain)",
    "zh": "Chinese", "zh-Hans": "simplified Chinese", "zh-Hant": "traditional Chinese",
    "zh-CN": "simplified Chinese", "zh-TW": "traditional Chinese", "zh-HK": "traditional Chinese (Hong Kong)",
    "yue": "Cantonese", "fr": "French", "de": "German", "it": "Italian", "pt": "Portuguese",
    "pt-BR": "Brazilian Portuguese", "pt-PT": "European Portuguese", "ja": "Japanese", "ko": "Korean",
    "vi": "Vietnamese", "tl": "Tagalog", "fil": "Filipino", "hi": "Hindi", "pa": "Punjabi", "bn": "Bengali",
    "ur": "Urdu", "ta": "Tamil", "te": "Telugu", "gu": "Gujarati", "mr": "Marathi", "ar": "Arabic", "fa": "Persian",
    "he": "Hebrew", "tr": "Turkish", "ru": "Russian", "uk": "Ukrainian", "pl": "Polish", "nl": "Dutch",
    "sv": "Swedish", "no": "Norwegian", "da": "Danish", "fi": "Finnish", "el": "Greek", "th": "Thai",
    "id": "Indonesian", "ms": "Malay", "hy": "Armenian", "km": "Khmer", "am": "Amharic", "so": "Somali",
}
_ENGLISH = {"en", "english"}
_TAG_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,2}$")


# ─── the setting ─────────────────────────────────────────────────────────────

def enabled() -> bool:
    return bool(getattr(config, "LANGUAGE_SETTING_ENABLED", True))


def _canonical(tag: str) -> str:
    """'ZH-hans' → 'zh-Hans', 'pt-br' → 'pt-BR': language lower, a 4-letter script in title case, a region upper."""
    parts = tag.split("-")
    out = [parts[0].lower()]
    for p in parts[1:]:
        out.append(p.title() if len(p) == 4 and p.isalpha() else p.upper() if len(p) == 2 else p)
    return "-".join(out)


def normalize(raw) -> str | None | bool:
    """What the coach passed → a tag to save, None for English, or False when it is not a language tag or name."""
    s = " ".join(str(raw or "").split()).strip()
    if not s:
        return False
    low = s.lower()
    if low in _ENGLISH or low.startswith("en-") or low.startswith("english"):
        return None
    for tag, name in NAMES.items():
        if low == name.lower():
            return tag
    if _TAG_RE.match(s):
        return _canonical(s)
    return False


def name(tag: str | None) -> str:
    if not tag:
        return "English"
    return NAMES.get(tag) or NAMES.get(tag.split("-")[0]) or tag


def of(user) -> str | None:
    """Their language tag when it is set and not English, else None."""
    if not enabled():
        return None
    tag = getattr(user, "language", None)
    return tag or None


def for_user_id(user_id) -> str | None:
    """The same from the users row, read alone (the send door has only an id)."""
    if not user_id or not enabled():
        return None
    try:
        from models import get_session, User
        session = get_session()
        try:
            row = session.query(User.language).filter(User.id == user_id).first()
        finally:
            session.close()
    except Exception as e:  # noqa: BLE001 — a failed read sends the text as written
        logger.warning("LANGUAGE_READ_FAILED user=%s err=%s", user_id, e)
        return None
    return (row[0] or None) if row else None


def for_phone(phone) -> tuple[int | None, str | None]:
    """(user id, tag) for a phone number: the card door has only the number."""
    if not phone or not enabled():
        return None, None
    try:
        from models import get_session, User
        session = get_session()
        try:
            row = session.query(User.id, User.language).filter(User.phone == phone).first()
        finally:
            session.close()
    except Exception as e:  # noqa: BLE001
        logger.warning("LANGUAGE_READ_FAILED phone_last4=%s err=%s", str(phone)[-4:], e)
        return None, None
    return (row[0], row[1] or None) if row else (None, None)


# ─── what the coach is told ──────────────────────────────────────────────────

def context_block(user, *, tool: bool = True) -> str | None:
    """One block, near the top of the coach's context, when they asked for a language that is not English."""
    tag = of(user)
    if not tag:
        return None
    n = name(tag)
    lines = [
        f"## THEIR LANGUAGE: {n} ({tag}) — write every text in it",
        f"They asked to be texted in {n}. Write every text to them in {n}, whatever language the rules, examples and "
        f"notes in this prompt are in; how you talk holds the same way in {n}. The texts the system sends for you "
        "(polls it asks, setup texts, card links) go out in it too. This setting is the one fact about their "
        "language: a memory note that says otherwise is older.",
    ]
    if tool:
        lines.append("If they ask for another language, or for English again, call set_language.")
    return "\n".join(lines)


# ─── the coach's tool ────────────────────────────────────────────────────────

SET_LANGUAGE_TOOL = {
    "name": "set_language",
    "description": (
        "They asked you to text them in another language, or to go back to English. Set it here: from then on "
        "every text to them is in that language, including the ones the system writes for you (polls, setup texts, "
        "card links). This replaces any older note about which language they want: pass the ids of the memory "
        "notes that say which language to text them in as `replaces`, and they are retired so this setting is the "
        "one fact. Card pictures and web pages stay in English."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "language": {
                "type": "string",
                "description": "A language tag: 'es', 'zh-Hans', 'zh-Hant', 'pt-BR', 'fr', 'ko'… 'en' for English.",
            },
            "replaces": {
                "type": "array", "items": {"type": "string"},
                "description": "Ids of memory notes about which language to text them in (the [id:…] beside them).",
            },
        },
        "required": ["language"],
    },
}


def handle_set_language(user_id: int, tool_input: dict, *, message_id=None) -> str:
    """Save users.language and retire the notes the coach named. Returns 'ok: …' or 'error: …'."""
    if not enabled():
        return "error: the language setting is off"
    tag = normalize((tool_input or {}).get("language"))
    if tag is False:
        return "error: language must be a language tag like 'es', 'zh-Hans' or 'pt-BR' ('en' for English)"
    replaces = [str(x).strip() for x in ((tool_input or {}).get("replaces") or []) if str(x or "").strip()]
    from models import get_session, User
    from sqlalchemy.orm.attributes import flag_modified
    from memory import invalidate_entry, CATEGORIES
    session = get_session()
    retired, refused = [], []
    try:
        user = session.query(User).filter(User.id == user_id).with_for_update().first()
        if not user:
            return "error: user not found"
        before = user.language
        user.language = tag
        if replaces:
            profile = user.user_profile_memory if isinstance(user.user_profile_memory, dict) else {}
            safety_ids = {e.get("id") for cat in CATEGORIES for e in (profile.get(cat) or [])
                          if isinstance(e, dict) and e.get("safety")}
            for entry_id in replaces:
                if entry_id in safety_ids:                    # a safety fact is never what a language note is
                    refused.append(entry_id)
                    continue
                trigger = f"set_language:msg:{message_id}" if message_id else "set_language"
                (retired if invalidate_entry(profile, entry_id, by="set_language", trigger=trigger)
                 else refused).append(entry_id)
            if retired:
                user.user_profile_memory = profile
                flag_modified(user, "user_profile_memory")
        session.commit()
    finally:
        session.close()
    logger.info("SET_LANGUAGE user=%s from=%s to=%s retired=%s refused=%s", user_id, before, tag, retired, refused)
    out = (f"ok: set to {name(tag)}. Every text to them goes in {name(tag)} from now on, and what the system sends "
           "for you is translated" if tag else
           "ok: back to English. Every text to them goes in English from now on")
    if retired:
        out += f"; retired {len(retired)} older note{'s' if len(retired) != 1 else ''} about it"
    if refused:
        out += f"; NOT retired (not found, or not a note about language): {', '.join(refused)}"
    return out


# ─── the door: texts the code wrote ──────────────────────────────────────────

_URL_RE = re.compile(r"(?:https?://|www\.)\S+")
_DIGITS_RE = re.compile(r"\d+")
_BREAK_RE = re.compile(r"^\s*---\s*$", re.M)
_LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'’]*")
# Languages written in another script: a text already in it is never sent to the model.
_SCRIPTS = {
    "zh": r"[\u4e00-\u9fff\u3400-\u4dbf]", "yue": r"[\u4e00-\u9fff\u3400-\u4dbf]",
    "ja": r"[\u3040-\u30ff\u4e00-\u9fff]", "ko": r"[\uac00-\ud7af\u1100-\u11ff]",
    "ru": r"[\u0400-\u04ff]", "uk": r"[\u0400-\u04ff]", "bg": r"[\u0400-\u04ff]", "sr": r"[\u0400-\u04ff]",
    "ar": r"[\u0600-\u06ff]", "fa": r"[\u0600-\u06ff]", "ur": r"[\u0600-\u06ff]", "he": r"[\u0590-\u05ff]",
    "hi": r"[\u0900-\u097f]", "mr": r"[\u0900-\u097f]", "ne": r"[\u0900-\u097f]", "bn": r"[\u0980-\u09ff]",
    "pa": r"[\u0a00-\u0a7f]", "gu": r"[\u0a80-\u0aff]", "ta": r"[\u0b80-\u0bff]", "te": r"[\u0c00-\u0c7f]",
    "th": r"[\u0e00-\u0e7f]", "el": r"[\u0370-\u03ff]", "hy": r"[\u0530-\u058f]", "km": r"[\u1780-\u17ff]",
    "am": r"[\u1200-\u137f]",
}
_CACHE: "OrderedDict[tuple, tuple]" = OrderedDict()
_CACHE_MAX = 500
_CACHE_LOCK = threading.Lock()
_CARD_CACHE_LOCK = threading.Lock()


def _needs(text: str, tag: str) -> bool:
    """Worth sending to the translator: it has words, and it is not already in their script."""
    if not text or not any(ch.isalpha() for ch in _URL_RE.sub("", text)):
        return False                                     # emoji, numbers, a bare link
    script = _SCRIPTS.get(tag.split("-")[0].lower())
    if script:
        bare = _URL_RE.sub("", text)
        if re.search(script, bare) and not _english_run(bare):
            return False                                 # already theirs: no run of English words in it
    return True


def _english_run(text: str, n: int = 3) -> bool:
    """Three Latin-script words in a row: a piece of an English sentence (a name or a unit alone is not)."""
    run = 0
    for tok in re.split(r"\s+", text):
        if _LATIN_WORD_RE.fullmatch(tok.strip(".,!?:;()\"'")):
            run += 1
            if run >= n:
                return True
        else:
            run = 0
    return False


# ─── words they type to the app ──────────────────────────────────────────────
# A code text that tells them what to TYPE ("Say 'stop the recaps' if you don't want it", "Reply STOP again") must keep
# those words as they are: the code that listens for them matches English only, and the coach has no tool for some
# of them (the recaps switch), so a translated "停止总结" would never be heard (real-model check, PR #639). Which words
# are kept is decided by the listeners themselves, not by a list here: a quoted phrase is kept when one of the code
# paths that answers a text before the coach does (app.py's word-matching steps, the STOP opt-out) would act on it.
# It goes to the model as a placeholder like the links, so the model cannot touch it; the model may add what it means
# in their language in parentheses after it. An answer that drops or doubles one sends the English.

_QUOTED_RE = re.compile(
    r'(?<![A-Za-z])(?:"(?P<d>[^"\n“”]{1,60})"|“(?P<c>[^“”\n]{1,60})”'
    r"|['‘](?P<s>(?:[^'\n‘’]|(?<=[A-Za-z])['’](?=[A-Za-z])){1,60})['’])(?![A-Za-z])"
)
_COMMAND_MAX_WORDS = 6        # words to type are short; a longer quote is an example sentence, not a command
_BARE_COMMANDS_RE = re.compile(r"\b(?:STOP|UNSUBSCRIBE)\b")       # optout.TRIGGERS, said in capitals in a text


def _listeners() -> list:
    """(name, does this code path act on these words?) for every path that answers a text in code, matched on the
    listeners' own patterns, so a phrase they learn to accept is kept with no change here."""
    import nightly_recap
    import optout
    import gym_beats
    import receipts
    from workouts import program
    return [
        ("nightly recap switch", lambda p: nightly_recap._OFF_RE.search(p) or nightly_recap._ON_RE.search(p)),
        ("opt-out", lambda p: optout._TRIGGER_RE.match(p) or optout._is_pause(p.strip()) or optout.is_plain_request(p)),
        ("week-one exercise list", lambda p: program.LIST_RE.search(p)),
        ("gym line", lambda p: any(r.search(p) for r in (gym_beats.HANDLE_RE, gym_beats.STOP_RE, gym_beats.NOT_GOING_RE,
                                                          gym_beats.HEADING_OUT_RE))),
        ("pantry", lambda p: receipts.DEPLETE_RE.search(p) or receipts.INVENTORY_RE.search(p)),
    ]
    # Left out on purpose: the yes/no answers to an offer (water_offer, gym_beats YES_RE/NO_RE). They are answers,
    # not words a text tells them to type, and they match any quote that starts with "no" or "ok".
    # Not here any more: "starting workout" and the like. The coach reads those now and sends the card with its tool
    # (workouts/park.py lost its word list), so they are understood in any language and are translated like the rest.


def is_command(phrase: str) -> bool:
    """Would a code path act on these words if they texted them?"""
    p = " ".join(str(phrase or "").split())
    if not p or len(p.split()) > _COMMAND_MAX_WORDS:
        return False
    for _name, hears in _listeners():
        try:
            if hears(p):
                return True
        except Exception:  # noqa: BLE001 — a listener that cannot be asked keeps nothing
            continue
    return False


def _protect(text: str) -> tuple[str, list[tuple[str, str]]]:
    """The text with its links and the words they type swapped for placeholders, and (placeholder, original) pairs."""
    marks: list[tuple[str, str]] = []

    def _url(m):
        marks.append((f"⟦L{len(marks) + 1}⟧", m.group(0)))
        return marks[-1][0]
    text = _URL_RE.sub(_url, text)

    def _quoted(m):
        inner = m.group("d") or m.group("c") or m.group("s") or ""
        if not is_command(inner):
            return m.group(0)
        marks.append((f"⟦C{len(marks) + 1}⟧", m.group(0)))
        return marks[-1][0]
    text = _QUOTED_RE.sub(_quoted, text)

    def _bare(m):
        marks.append((f"⟦C{len(marks) + 1}⟧", m.group(0)))
        return marks[-1][0]
    return _BARE_COMMANDS_RE.sub(_bare, text), marks


def _restore(text: str, marks: list[tuple[str, str]]) -> str | None:
    for mark, original in marks:
        if text.count(mark) != 1:
            return None
        if mark.startswith("⟦C"):
            # A "meaning" in brackets that only repeats the English words ("STOP (STOP)") says nothing: drop it. A
            # real Haiku 5.5 did this in Spanish on the 12-30 check.
            echo = re.compile(re.escape(mark) + r"\s*[(（]\s*[\"'“”‘’]?" + re.escape(_bare(original))
                              + r"[\"'“”‘’]?\s*[)）]", re.IGNORECASE)
            text = echo.sub(mark, text)
        text = text.replace(mark, original)
    if "⟦L" in text or "⟦C" in text:
        return None
    return text


def _same_shape(src: str, out: str, keep: list[str] | tuple = ()) -> bool:
    """The translation keeps every number, every bubble break, and every phrase they type, word for word."""
    if not out or not out.strip():
        return False
    if any(out.count(k) < src.count(k) for k in keep):
        return False
    if sorted(_DIGITS_RE.findall(src)) != sorted(_DIGITS_RE.findall(out)):
        return False
    return len(_BREAK_RE.findall(src)) == len(_BREAK_RE.findall(out))


def _system(tag: str, words: list | None = None) -> str:
    n = name(tag)
    return (
        f"You translate text messages from a fitness coach into {n} ({tag}). The app wrote them in English. You get a "
        'JSON array of strings; answer with {"translations": [...]}, a list of the same length and order, each '
        "item the matching string in " + n + ". Nothing before or after it.\n"
        f"- Write it the way the coach would text it in {n}: warm, short, everyday words, not formal.\n"
        "- Keep exactly as they are: every placeholder in ⟦ ⟧ brackets (⟦L1⟧, ⟦N2⟧), every number (the same "
        "digits), names of people, places, gyms, foods and apps, emoji, line breaks, and any line that is just ---.\n"
        f"- A ⟦C…⟧ placeholder is words they type to the app, kept in English: keep it exactly, and you may put what "
        f"those words mean in {n} in parentheses right after it.\n"
        f"- Any part already in {n} stays word for word. A string already all in {n} comes back unchanged.\n"
        "- Add nothing and drop nothing: no notes, no quotes, no explanations."
    ) + _words_note(n, words)


def _words_note(n: str, words: list | None) -> str:
    """For each text with words to type, which English words each ⟦C…⟧ stands for, so a meaning the model adds in
    brackets translates those words and is not guessed from the sentence (a real model wrote "pause" for "stop the
    recaps" when it saw only the placeholder). '' when there are none, so the prompt is the same as without."""
    lines = []
    for k, marks in enumerate(words or [], 1):
        named = [f"{m} = the words: {_bare(o)}" for m, o in marks if m.startswith("⟦C")]
        if named:
            lines.append(f"- text {k}: " + "; ".join(named))
    if not lines:
        return ""
    return ("\n\nWords to type in these texts. Each ⟦C…⟧ stands for these English words, which the app keeps as they "
            "are (the numbers count within each text):\n" + "\n".join(lines) + "\n"
            f"Keep each placeholder exactly. If you add a meaning in brackets after one, it must be those words in {n}, "
            "not a guess from the sentence around it.")


def _bare(original: str) -> str:
    """The words without the quotes around them."""
    return original.strip().strip("\"'“”‘’")


# The answer is machine-checked (PR #639 review): structured outputs hold the model to exactly this object, and the
# reply is then parsed strictly, the whole text and nothing else. A real Haiku 5.5 asked for a JSON list in plain text
# sometimes went on after it ("Wait, I need to correct message 5: ...") with a second answer; anything like that here
# fails the parse and the English goes, so no commentary or second version can reach a person.
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {"translations": {"type": "array", "items": {"type": "string"}}},
    "required": ["translations"],
    "additionalProperties": False,
}


def _call(texts: list[str], tag: str, *, user_id=None, words: list | None = None) -> list[str]:
    """One model call: the list in, the list out. Raises on anything but exactly {"translations": [one string per
    text]}: a cut-off or refused answer, text around the object, a second object, a list of another length."""
    from llm_client import make_client
    model = config.LANGUAGE_TRANSLATE_MODEL
    output_config = {"format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}}
    if not model.startswith("claude-haiku-4"):
        output_config["effort"] = "low"
    client = make_client(timeout=config.LANGUAGE_TRANSLATE_TIMEOUT_S, max_retries=1)
    resp = client.messages.create(model=model, system=_system(tag, words), max_tokens=4096, output_config=output_config,
                                  messages=[{"role": "user", "content": json.dumps(texts, ensure_ascii=False)}])
    try:
        from cost_tracking import track
        track(user_id, SITE, model, resp)
    except Exception:  # pragma: no cover — cost tracking never blocks a text
        pass
    stop = getattr(resp, "stop_reason", None)
    if stop != "end_turn":
        raise ValueError(f"stopped on {stop}")
    blocks = [b.text for b in (resp.content or []) if getattr(b, "type", "text") == "text"]
    if len(blocks) != 1:
        raise ValueError(f"{len(blocks)} text blocks, not one")
    data = json.loads(blocks[0])                       # the whole text: anything before or after it is an error
    if not isinstance(data, dict) or set(data) != {"translations"}:
        raise ValueError("not the translations object")
    out = data["translations"]
    if not isinstance(out, list) or len(out) != len(texts) or not all(isinstance(x, str) for x in out):
        raise ValueError(f"not a list of {len(texts)} strings")
    return out


def translate(texts: list[str], tag: str, *, user_id=None, kind: str = "text",
              all_or_nothing: bool = False) -> list[str]:
    """`texts` in `tag`. Each one that does not come back whole (its links, numbers and bubble breaks) stays English;
    with `all_or_nothing`, one such item keeps them ALL English (a poll's options are one set). Never raises."""
    return _translate(texts, tag, user_id=user_id, kind=kind, all_or_nothing=all_or_nothing)[0]


def _translate(texts: list[str], tag: str, *, user_id=None, kind: str = "text",
               all_or_nothing: bool = False) -> tuple[list[str], list[bool]]:
    """translate(), and for each item whether its answer is settled (translated, or nothing to translate) as opposed
    to English because the call failed or the item came back changed."""
    texts = [str(t or "") for t in texts]
    settled = [True] * len(texts)
    if not tag or not texts:
        return texts, settled
    idx = [i for i, t in enumerate(texts) if _needs(t, tag)]
    if not idx:
        return texts, settled
    key = (tag, tuple(texts[i] for i in idx), all_or_nothing)
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if hit is not None:
            _CACHE.move_to_end(key)
    if hit is not None:
        out = list(texts)
        for i, t in zip(idx, hit):
            out[i] = t
        return out, settled
    protected = [_protect(texts[i]) for i in idx]
    try:
        got = _call([p[0] for p in protected], tag, user_id=user_id, words=[p[1] for p in protected])
    except Exception as e:  # noqa: BLE001 — the English goes; a text is never held for its translation
        logger.warning("LANGUAGE_TRANSLATE_FAILED user=%s kind=%s tag=%s n=%d err=%s", user_id, kind, tag, len(idx), e)
        return texts, [i not in idx for i in range(len(texts))]
    done, bad = [], []
    for (_sent, marks), i, t in zip(protected, idx, got):
        back = _restore(t, marks)
        if back is None or not _same_shape(texts[i], back, [o for m, o in marks if m.startswith("⟦C")]):
            bad.append(i)
            done.append(texts[i])
        else:
            done.append(back)
    if bad:
        logger.warning("LANGUAGE_TRANSLATE_SHAPE_CHANGED user=%s kind=%s tag=%s bad=%d of %d%s", user_id, kind, tag,
                       len(bad), len(idx), " — all English" if all_or_nothing else "")
        if all_or_nothing:
            return texts, [i not in idx for i in range(len(texts))]
        for i in bad:
            settled[i] = False
    else:
        with _CACHE_LOCK:
            _CACHE[key] = tuple(done)
            while len(_CACHE) > _CACHE_MAX:
                _CACHE.popitem(last=False)
    out = list(texts)
    for i, t in zip(idx, done):
        out[i] = t
    logger.info("LANGUAGE_TRANSLATED user=%s kind=%s tag=%s n=%d", user_id, kind, tag, len(idx) - len(bad))
    return out, settled


def code_text(text: str, user_id, *, kind: str = "text") -> str:
    """The send door: a text the code wrote, in their language when they have one set. Unchanged otherwise."""
    if not text or not user_id or not enabled():
        return text
    tag = for_user_id(user_id)
    if not tag:
        return text
    return translate([text], tag, user_id=user_id, kind=kind)[0]


def poll_texts(user_id, title: str, options: list[str], *, max_title: int, max_option: int) -> tuple[str, list[str]]:
    """A poll the code asks, in their language: the title and every option, or none of them. Options must stay as
    many, distinct and short enough to tap, else the English poll goes."""
    tag = for_user_id(user_id) if (user_id and enabled()) else None
    if not tag:
        return title, list(options)
    out = translate([title] + list(options), tag, user_id=user_id, kind="poll", all_or_nothing=True)
    t, opts = " ".join(out[0].split()), [" ".join(o.split()) for o in out[1:]]
    if (not t or len(t) > max_title or len(opts) != len(options) or any(not o or len(o) > max_option for o in opts)
            or len({o.lower() for o in opts}) != len(opts) or any(" / " in o for o in opts)):
        logger.warning("LANGUAGE_POLL_KEPT_ENGLISH user=%s tag=%s — the translated poll did not fit", user_id, tag)
        return title, list(options)
    return t, opts


_CARD_TEXT_KEYS = ("caption", "subcaption", "trailingCaption", "trailingSubcaption", "summary")
# A card's captions change with every set logged ("3/12 sets · 2,150 lb — tap to log"), so they are translated as a
# SHAPE: the numbers held out as ⟦N1⟧, ⟦N2⟧…, the shape translated once and kept, the numbers put back exactly as the
# code wrote them. A card that is refreshed on every set costs one call for the shape it has while sets are logged
# (and one for the shape before the first set, one for "done"), never one per set (founder, PR #639 review). Kept in
# memory: a restart costs one call again for a shape in use. A shape whose translation failed is not asked again for
# _CARD_RETRY_S, so an outage costs no call per set either.
_NUM_RE = re.compile(r"\d(?:[\d,.]*\d)?")
_CARD_CACHE: "OrderedDict[tuple, tuple]" = OrderedDict()     # (tag, shape) → (translated shape | None, at)
_CARD_CACHE_MAX = 2000
_CARD_RETRY_S = 600


def _hold_numbers(text: str) -> tuple[str, list[str]]:
    nums: list[str] = []

    def _sub(m):
        nums.append(m.group(0))
        return f"⟦N{len(nums)}⟧"
    return _NUM_RE.sub(_sub, text), nums


def _put_numbers(shape: str, nums: list[str]) -> str | None:
    """The numbers back in, each exactly once; None when the translation lost or doubled one."""
    for i, n in enumerate(nums, 1):
        mark = f"⟦N{i}⟧"
        if shape.count(mark) != 1:
            return None
        shape = shape.replace(mark, n)
    return None if "⟦N" in shape else shape


def card_layout(phone, layout: dict | None) -> dict | None:
    """A card bubble's captions in their language (the picture on it stays English). The card door has the phone."""
    if not layout or not enabled():
        return layout
    keys = [k for k in _CARD_TEXT_KEYS if isinstance(layout.get(k), str) and layout.get(k).strip()]
    if not keys:
        return layout
    user_id, tag = for_phone(phone)
    if not tag:
        return layout
    import time
    now = time.monotonic()
    held = {k: _hold_numbers(layout[k]) for k in keys}
    shapes: dict[str, str | None] = {}
    ask: list[str] = []
    with _CARD_CACHE_LOCK:
        for k in keys:
            shape = held[k][0]
            got = _CARD_CACHE.get((tag, shape))
            if got is not None and (got[0] is not None or now - got[1] < _CARD_RETRY_S):
                _CARD_CACHE.move_to_end((tag, shape))
                shapes[shape] = got[0]
            elif shape not in ask:
                ask.append(shape)
    if ask:
        out, settled = _translate(ask, tag, user_id=user_id, kind="card")
        with _CARD_CACHE_LOCK:
            for shape, t, ok in zip(ask, out, settled):
                shapes[shape] = t if ok else None
                _CARD_CACHE[(tag, shape)] = (t if ok else None, now)
            while len(_CARD_CACHE) > _CARD_CACHE_MAX:
                _CARD_CACHE.popitem(last=False)
    result = dict(layout)
    for k in keys:
        shape, nums = held[k]
        t = shapes.get(shape)
        filled = _put_numbers(t, nums) if t else None
        if filled is not None:
            result[k] = filled
    return result


def vote_in_english(session, user_id: int, vote: dict) -> dict:
    """A tap on a poll that went out translated, with its option put back in the English the code asked in, for the
    code that reads a pick (intake_from_logs, calendar_use). The poll row keeps the English row in edited_from."""
    if not isinstance(vote, dict) or not vote.get("poll_id"):
        return vote
    try:
        from models import Message
        from polls import POLL_MESSAGE_TYPE
        row = (session.query(Message)
               .filter(Message.user_id == user_id, Message.direction == "out",
                       Message.message_type == POLL_MESSAGE_TYPE, Message.provider_sid == str(vote.get("poll_id")))
               .order_by(Message.id.desc()).first())
        if row is None or not row.edited_from:
            return vote
        sent, english = _row_options(row.body), _row_options(row.edited_from)
        option = " ".join(str(vote.get("option") or "").split())
        if not sent or len(sent) != len(english) or option not in sent:
            return vote
        return {**vote, "option": english[sent.index(option)]}
    except Exception as e:  # noqa: BLE001 — the vote goes as it came
        logger.warning("LANGUAGE_VOTE_MAP_FAILED user=%s err=%s", user_id, e)
        return vote


_ROW_OPTIONS_RE = re.compile(r'^\[poll ".*?"(?: \([^()]*\))?: (?P<opts>.*)\]$', re.S)


def _row_options(body: str) -> list[str]:
    m = _ROW_OPTIONS_RE.match(body or "")
    return [o for o in m.group("opts").split(" / ")] if m else []
