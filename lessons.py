"""
Coaching lessons — the coach's SELF-authored notes about its own past misses with
THIS user. The second general-agent primitive from the college-assistant roadmap.
===========================================================================

What was there: memory stores facts ABOUT the user (user_profile_memory);
delivered_coaching_points stores what the coach EXPLAINED; nudge_guard stores what it
nudged TODAY. Nothing stored "I got this wrong with them before — don't repeat it."
Every lesson in the incident log (pork logged as chicken from a photo, the protein
nudge restated five times in a day, the week rundown that dropped Friday's deadline)
was learned by a human shipping a PR. The system never learned from its own turns.

What it becomes: a correction by the user → a lesson, phrased as an instruction to the
coach, generalized past the one incident, stored in the `coaching_lessons` memory
category and rendered as its own authoritative block (reactive loop AND heartbeat).

Division of labor (ENGINEERING_PLAYBOOK §I):
  code owns   — the trigger gate (correction cues, or with LESSONS_MODEL_GATE_ENABLED every
                exchange), the storage (apply_facts' dedup ladder, ids, history, its own
                soft cap), hygiene (never safety, never stale-closed, pronouns neutralized,
                length/fragment floor), rendering, the check that the quoted correction is
                in their message, and the per-turn budget (one small-model call)
  model owns  — phrasing the lesson and judging whether the correction GENERALIZES
                (a one-off data fix is handled by manage_log and is NOT a lesson)

Two writers, one ladder: the reactive model can write a lesson in-turn via
remember(category="coaching_lessons"); this module's background extractor catches the
corrections the model only apologized for. Both converge on memory.apply_facts.

One lesson per correction (2026-12-22): the background writer yields when a lesson was
saved in the last three minutes, is shown the lessons already held and writes nothing when
one covers the miss, and nightly a lesson that repeats one written within the hour of it
is archived (same_lesson_groups here, consolidation.merge_same_lessons applies it). Read
by hand, 75 of the 97 lessons the background writer saved in its first eight days followed
a text that corrected nothing; the model it ran on was the cause (config.LESSONS_MODEL).

Flags: LESSONS_ENABLED (category writes + render), LESSONS_EXTRACT_ENABLED (the
background extractor). Both default off; flip after the tier-2 gate.
"""

from __future__ import annotations

import json
import logging
import re

import config

logger = logging.getLogger("cued.lessons")

LESSONS_CATEGORY = "coaching_lessons"

BLOCK_HEADER = (
    "## LESSONS FROM COACHING THEM\n"
    "Your own past misses with this user, written by you. These are authoritative — "
    "follow them before any general habit. If they tell you one no longer applies, "
    "invalidate it by id (remember action=invalidate)."
)

# ─── the cue gate ───────────────────────────────────────────────────────────
# A BUDGET gate, not a classifier: a hit costs one Haiku call; a miss costs nothing.
# Precision-biased on the shapes real corrections take ("no that was X", "you already
# said", "stop asking", "i said", "not what i meant", "wrong"), word-boundary anchored
# so "wrong turn" / "not sure" don't fire.

_CUE_PATTERNS = [
    r"^\s*(no|nope|nah)\b[\s,.!-]*(that|it|this|i|you|we|the)\b",   # "no that was pork", "no i said…"
    r"\bthat'?s (wrong|not right|not what|incorrect)\b",
    r"\b(you'?re|your|that is) (wrong|incorrect|off)\b",
    r"^\s*wrong\b",
    r"\bnot what i (meant|said|asked|wanted)\b",
    r"\bi (said|told you|meant|asked for|didn'?t (say|eat|have|do|ask))\b",
    r"\byou (already|just) (said|told|asked|mentioned|logged)\b",
    r"\byou keep (saying|asking|telling|doing|logging)\b",
    r"\b(same thing|again and again|for the (second|third|fourth|fifth|\d+(st|nd|rd|th)) time)\b",
    r"\bstop (asking|saying|telling|repeating|bringing)\b",
    r"\bthat was (yesterday|earlier|last (night|week)|not|a different)\b",
    r"\bit was \w+( \w+)? not \w+\b",            # "it was oat milk not whole milk"
    r"\bwas \w+ not \w+\b",                     # "was pork not chicken"
    r"\b(fix|change|correct) (it|that|this)\b",
    r"\byou (missed|forgot|dropped|skipped|left out)\b",
    r"\bnot (pork|chicken|beef|yesterday|today|friday|thursday|monday|tuesday|wednesday|saturday|sunday)\b.*\b(i said|it was|that was)\b",
]
_CUE_RE = re.compile("|".join(f"(?:{p})" for p in _CUE_PATTERNS), re.IGNORECASE)


def looks_like_correction(text) -> bool:
    if not text or not isinstance(text, str):
        return False
    return bool(_CUE_RE.search(text))


# ─── the sanitizer (deterministic floor under whatever the model returns) ───

LESSON_MIN_WORDS = 4


def sanitize_lesson(text) -> str | None:
    """Strip quotes/bullets, cap length, require ≥4 words, neutralize pronouns, no URLs.
    Returns the clean lesson or None."""
    if not text or not isinstance(text, str):
        return None
    t = text.strip().strip("\"'“”‘’").strip()
    t = re.sub(r"^[-•*\d.)\s]+", "", t).strip()
    t = re.sub(r"\s+", " ", t)
    if not t or "http://" in t or "https://" in t:
        return None
    if len(t) > config.LESSONS_MAX_LEN:
        # A lesson longer than the cap is a paragraph, not a lesson — reject rather
        # than truncate mid-instruction (a cut instruction can invert its meaning).
        return None
    words = [w for w in re.split(r"\s+", t) if re.search(r"[A-Za-z0-9]", w)]
    if len(words) < LESSON_MIN_WORDS:
        return None
    try:
        from memory import neutralize_pronouns
        t = neutralize_pronouns(t)          # his/her/him/-self (memory.py leaves he/she alone)
    except Exception:  # pragma: no cover
        pass
    return _neutralize_subject_pronouns(t)


# memory.py's neutralizer skips he/she on purpose (facts have no subject). Lessons DO
# have a subject ("he finds it nagging"), and the prompt forbids gendered pronouns, so
# the floor rewrites he/she → they and repairs the common 3rd-person verb agreement.
_IRREGULAR = {"is": "are", "was": "were", "has": "have", "does": "do", "goes": "go",
              "doesn't": "don't", "isn't": "aren't", "wasn't": "weren't", "hasn't": "haven't"}
_SUBJ_RE = re.compile(r"\b(he|she)\b(\s+)(\w+(?:'t)?)", re.IGNORECASE)
_SUBJ_BARE_RE = re.compile(r"\b(he|she)\b", re.IGNORECASE)


def _neutralize_subject_pronouns(text: str) -> str:
    def _fix(m):
        verb = m.group(3)
        low = verb.lower()
        if low in _IRREGULAR:
            fixed = _IRREGULAR[low]
        elif re.fullmatch(r"[a-z]+ies", low) and len(low) > 4:      # tries → try
            fixed = low[:-3] + "y"
        elif re.fullmatch(r"[a-z]+(ches|shes|sses|xes|zes)", low):    # watches → watch
            fixed = low[:-2]
        elif re.fullmatch(r"[a-z]+s", low) and not low.endswith("ss") and len(low) > 3:
            fixed = low[:-1]                                           # finds → find
        else:
            fixed = verb
        if verb[:1].isupper():
            fixed = fixed[:1].upper() + fixed[1:]
        they = "They" if m.group(1)[:1].isupper() else "they"
        return f"{they}{m.group(2)}{fixed}"
    out = _SUBJ_RE.sub(_fix, text or "")
    return _SUBJ_BARE_RE.sub(lambda m: "They" if m.group(1)[:1].isupper() else "they", out)


# ─── the extractor ──────────────────────────────────────────────────────────

_PROMPT = """You are reading one exchange between a text-message coach and the person it coaches. Your one job: notice when the person TOLD THE COACH IT GOT SOMETHING WRONG, and write down what the coach should do differently with this person from now on.

Most exchanges are not that, and the answer is then lesson = null. Someone logging food, answering the coach's question, adding a detail, asking for something, changing their mind, stating a goal or a plan, sharing how they feel, or pushing back on advice is talking to the coach, not correcting it. You are not grading the coach either: if you think it could have done better but the person did not say so, that is your opinion and not a lesson.

A correction has two parts, and you must be able to point at both:
  - the MISS: something the coach said or did in its earlier message. A fact it got wrong, something it repeated, forgot, dropped, assumed, made up or misread (including how they meant something: a joke, sarcasm, venting taken literally).
  - the WORDS in the person's message that tell the coach so: "no, that was pork", "you already said that", "i ate the steak already wym?", "where did you get that?", "that's not what i put".

When the coach showed its own guess and invited a fix ("I guessed 1 tbsp, tell me if it's off", "is that chicken in there?") and the person gives the real number or item, the log is working as designed. That is not a miss: lesson = null.

When there is a correction, write the lesson as a short INSTRUCTION TO THE COACH (imperative, STRICTLY under {max_len} characters, one sentence, a longer one is thrown away; no names, no gendered pronouns, use "they/them"). Generalize past the single incident, and keep it to what the person actually objected to:
  "no that was pork not chicken"           → "Verify the meat type in a food photo before logging it; ask when it's ambiguous."
  "you already said that five times"       → "Don't restate the same nudge more than once a day; vary the angle or let it rest."
  "you dropped friday, there's a deadline" → "When they ask for the rest of the week, list every day through Friday, deadlines first."
  "stop asking what i ate, you logged it"  → "Check the log before asking what they ate; never ask about something already logged."
  "i was being sarcastic" (a joke taken literally) → "They joke with sarcasm about school; read a cheerful line about something hard as a joke."

Also lesson = null:
  - a one-off data fix with nothing to generalize ("it was 2 eggs not 3" with no pattern claimed): the log gets fixed, and there is nothing to carry forward
  - a new fact about the person ("i'm actually 21", "i switched to oat milk", "i work till 9 tomorrow"): that is a memory fact, not a lesson
  - the person being wrong, or disagreeing with advice the coach should hold ("i don't want to sleep yet")

What the coach had said:
\"\"\"{coach_prior}\"\"\"

What the person texted next:
\"\"\"{user_message}\"\"\"

How the coach answered (context only: an apology here can confirm a miss, but do not judge this answer):
\"\"\"{coach_response}\"\"\"

Lessons the coach already holds about this person:
{held}
If one of them already tells the coach what this correction would, it is written down: return lesson = null and "already_held": true. A second copy of the same lesson only pushes a different one off a short list.

Return ONLY valid JSON:
{{"miss": "<what the coach got wrong in its earlier message, in a few words, or null>", "correction": "<the exact words in the person's message that tell the coach it got that wrong, copied verbatim, or null>", "lesson": "<instruction or null>", "already_held": true|false, "generalizable": true|false, "confidence": "high"|"low"}}
No miss, or no words of theirs that point at it, means lesson = null.
Use "high" only when the correction is explicit and the generalization is obvious."""


# The writer as it ran until the 2026-12-23 merge, kept for everyone LESSONS_FROM_CORRECTIONS_ENABLED is not on for
# (trial.py: the founder's account first). Delete both with the switch once it is on for everyone.
LESSONS_MODEL_BEFORE = "claude-haiku-4-5-20251001"
_PROMPT_BEFORE = """You are reviewing one exchange between a text-message coach and a user, looking for a LESSON the coach should carry forward about how to coach THIS user.

A lesson exists only when the user CORRECTED the coach — on a fact the coach got wrong, a thing it did that annoyed them, something it repeated, forgot, dropped, or misread (including how they meant something: a joke, sarcasm, venting taken literally) — AND the correction generalizes to future turns. Most exchanges have no correction at all: then return lesson = null.

Write the lesson as a short INSTRUCTION TO THE COACH (imperative, STRICTLY under {max_len} characters — one sentence, a longer one is thrown away — no names, no gendered pronouns — use "they/them"). Generalize past the single incident:
  "no that was pork not chicken"           → "Verify the meat type in a food photo before logging it; ask when it's ambiguous."
  "you already said that five times"       → "Don't restate the same nudge more than once a day; vary the angle or let it rest."
  "you dropped friday, there's a deadline" → "When they ask for the rest of the week, list every day through Friday, deadlines first."
  "stop asking what i ate, you logged it"  → "Check the log before asking what they ate; never ask about something already logged."
  "i was being sarcastic" (a joke taken literally) → "They joke with sarcasm about school; read a cheerful line about something hard as a joke."

NOT a lesson (return lesson = null):
  - a one-off data fix with nothing to generalize ("it was 2 eggs not 3" with no pattern claimed)
  - a new fact about the user ("i'm actually 21", "i switched to oat milk") — that's a memory fact, not a lesson
  - disagreement with advice that the coach should hold ("i don't want to sleep yet")
  - the user being wrong

The coach's message BEFORE the correction:
\"\"\"{coach_prior}\"\"\"

The user's message (the correction):
\"\"\"{user_message}\"\"\"

The coach's reply to it:
\"\"\"{coach_response}\"\"\"

Return ONLY valid JSON:
{{"correction": "<the exact words in the user's message that correct the coach, copied verbatim, or null>", "lesson": "<instruction or null>", "generalizable": true|false, "confidence": "high"|"low"}}
No correction words in their message means no lesson: a hard day, a joke, venting or news is not a correction.
Use "high" only when the correction is explicit and the generalization is obvious."""


def from_corrections(user_id=None) -> bool:
    """The 2026-12-22 writer (the new instruction and model, shown the lessons held, yielding to a lesson archived
    this turn) is on for them: for everyone (the switch), or the trial list."""
    import trial
    return trial.on("LESSONS_FROM_CORRECTIONS_ENABLED", user_id)


def _call_settings(model: str) -> dict:
    """Haiku 4.5 answers straight away in 300 tokens. The models after it think by default and thinking counts
    toward max_tokens, so they get room at low effort (the same settings heartbeat's screen call uses)."""
    if model.startswith("claude-haiku-4"):
        return {"max_tokens": 300}
    return {"max_tokens": 2048, "output_config": {"effort": "low"}}


def extract_lesson(user_message: str, coach_prior: str, coach_response: str, *,
                   user_id=None, client=None, held=None) -> str | None:
    """One small-model call → a sanitized lesson or None. `held` is the lessons already kept for this person,
    so one correction is written down once. Never raises."""
    try:
        from llm_client import make_client
        client = client or make_client()
        new = from_corrections(user_id)
        said = dict(max_len=config.LESSONS_MAX_LEN, coach_prior=(coach_prior or "(none)")[:1500],
                    user_message=(user_message or "")[:1500], coach_response=(coach_response or "(none)")[:1500])
        prompt = (_PROMPT.format(held="\n".join(f"- {t}" for t in (held or [])) or "(none yet)", **said) if new
                  else _PROMPT_BEFORE.format(**said))
        model = config.LESSONS_MODEL if new else LESSONS_MODEL_BEFORE
        resp = client.messages.create(model=model, messages=[{"role": "user", "content": prompt}],
                                      **_call_settings(model))
        try:
            from cost_tracking import track
            track(user_id, "lessons.extract", model, resp)
        except Exception:  # pragma: no cover — cost tracking must never block a lesson
            pass
        raw = next((b.text for b in (resp.content or [])
                    if getattr(b, "type", "text") == "text" and getattr(b, "text", None)), "")
        raw = raw.strip().replace("```json", "").replace("```", "").strip()
        if "{" in raw and "}" in raw:
            raw = raw[raw.index("{"):raw.rindex("}") + 1]
        data = json.loads(raw)
        if not isinstance(data, dict):
            return None
        quote = " ".join(str(data.get("correction") or "").lower().split())
        if getattr(config, "LESSONS_MODEL_GATE_ENABLED", False) and (
                len(quote) < 3 or quote not in " ".join((user_message or "").lower().split())):
            # Read on every exchange, the model must point at the words that correct it (live check 2026-12-14:
            # "lol that final was rough" came back once as a lesson about humour). Code checks they are there.
            logger.info("LESSON_SKIPPED user=%s reason=no_correction_quote quote=%r", user_id, quote[:60])
            return None
        if data.get("already_held") is True:
            logger.info("LESSON_SKIPPED user=%s reason=already_held", user_id)
            return None
        if str(data.get("confidence", "")).lower() != "high" or not data.get("generalizable"):
            logger.info("LESSON_SKIPPED user=%s reason=gate confidence=%r generalizable=%r",
                        user_id, data.get("confidence"), data.get("generalizable"))
            return None
        raw_lesson = str(data.get("lesson") or "")
        lesson = sanitize_lesson(raw_lesson)
        if not lesson and len(raw_lesson) > config.LESSONS_MAX_LEN and "; " in raw_lesson:
            # Over the cap: keep its first whole clause rather than lose it (live check 2026-12-14, 1 in 3 sarcasm
            # lessons ran ~10 characters long). A whole clause, never a cut mid-sentence.
            first = raw_lesson.split("; ")[0].strip().rstrip(".,") + "."
            lesson = sanitize_lesson(first)
            if lesson:
                logger.info("LESSON_FIRST_CLAUSE user=%s raw=%r", user_id, raw_lesson[:200])
        if not lesson:
            logger.info("LESSON_SKIPPED user=%s reason=sanitize raw=%r", user_id, raw_lesson[:120])
        return lesson
    except Exception as e:  # noqa: BLE001 — a background learner must never raise
        logger.warning("LESSON_EXTRACT_FAILED user=%s err=%s", user_id, e.__class__.__name__)
        return None


def _prior_coach_message(user_id: int, coach_response: str) -> str:
    """The coach's most recent OUTBOUND before the reply to the correction. The reply
    itself is usually already persisted when this runs, so skip a body equal to it."""
    from models import get_session, Message
    s = get_session()
    try:
        rows = (s.query(Message).filter(Message.user_id == user_id, Message.direction == "out")
                .order_by(Message.created_at.desc(), Message.id.desc()).limit(4).all())
    finally:
        s.close()
    for m in rows:
        if (m.body or "").strip() and (m.body or "").strip() != (coach_response or "").strip():
            return m.body
    return ""


FRESH_LESSON_WINDOW_S = 180


def _lesson_written_recently(user_id: int, *, now=None) -> bool:
    """True when a lesson was written within FRESH_LESSON_WINDOW_S, whether it is still held or was archived
    since (one the list had no room for was still written this turn; until 2026-12-22 that was every new one on
    a full list, so this check saw nothing and both writers saved the same correction)."""
    from datetime import datetime, timezone
    from models import get_session, User
    from memory import HISTORY_KEY
    now = now or datetime.now(timezone.utc)
    s = get_session()
    try:
        u = s.get(User, user_id)
        profile = (u.user_profile_memory or {}) if u else {}
    finally:
        s.close()
    entries = list(profile.get(LESSONS_CATEGORY) or [])
    if from_corrections(user_id):
        entries += [e for e in (profile.get(HISTORY_KEY) or []) if e.get("category") == LESSONS_CATEGORY]
    for e in entries:
        ts = e.get("ts")
        if not ts:
            continue
        try:
            t = datetime.fromisoformat(ts)
            if t.tzinfo is None:
                t = t.replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            continue
        if 0 <= (now - t).total_seconds() <= FRESH_LESSON_WINDOW_S:
            return True
    return False


def held_lessons(user_id: int) -> list[str]:
    """The lessons kept for this person right now, as text, for the writer to check a new one against: the list,
    and where their lessons are kept on the page (person_page.hands_over), the page's lines too."""
    from models import get_session, User
    s = get_session()
    try:
        u = s.get(User, user_id)
        entries = ((u.user_profile_memory or {}).get(LESSONS_CATEGORY) or []) if u else []
        on_page = []
        try:
            import person_page
            if u is not None and person_page.hands_over(u):
                on_page = person_page.page_lessons(s, user_id)
        except Exception as e:  # noqa: BLE001 — the list alone is what the writer had before
            logger.warning("LESSONS_PAGE_LINES_FAILED user=%s err=%s", user_id, e.__class__.__name__)
    finally:
        s.close()
    return [e["text"] for e in entries if e.get("text")] + on_page


def store_lesson(user_id: int, lesson: str) -> dict | None:
    """Write one lesson through apply_facts under the row lock. Returns stats or None."""
    from models import get_session, User
    from memory import apply_facts
    from sqlalchemy.orm.attributes import flag_modified
    session = get_session()
    try:
        user = session.query(User).filter(User.id == user_id).with_for_update().one_or_none()
        if not user:
            return None
        profile = dict(user.user_profile_memory or {})
        new_profile, stats = apply_facts(
            profile, [{"action": "add", "category": LESSONS_CATEGORY, "text": lesson}], user_id=user_id)
        user.user_profile_memory = new_profile
        flag_modified(user, "user_profile_memory")
        session.commit()
        return stats
    finally:
        session.close()


def extract_and_store_lesson_task(user_id: int, user_message: str, coach_response: str) -> None:
    """Background daemon task (spawned next to the other post-turn extractors).
    Gate (flag, cue or model gate, nothing saved just now) → one small-model call shown the lessons already
    held → sanitize → apply_facts. Never raises."""
    try:
        if not (config.LESSONS_ENABLED and config.LESSONS_EXTRACT_ENABLED):
            return
        # LESSONS_MODEL_GATE_ENABLED: every exchange is read and the model decides (live 2026-12-14, user 51: "I was
        # being sarcastic dumbass" matched no phrase on the list and nothing was learned).
        if not getattr(config, "LESSONS_MODEL_GATE_ENABLED", False) and not looks_like_correction(user_message):
            return
        if _lesson_written_recently(user_id):
            # The reactive model already saved a lesson this turn (remember tool). Two
            # writers converge on the dedup ladder for near-identical text, but a
            # paraphrase slips past Jaccard (live 2026-10-05: both stored one) — so the
            # background writer yields when a lesson is fresh.
            logger.info("LESSON_SKIPPED user=%s reason=fresh_lesson_this_turn", user_id)
            return
        prior = _prior_coach_message(user_id, coach_response)
        held = held_lessons(user_id) if from_corrections(user_id) else None
        lesson = extract_lesson(user_message, prior, coach_response, user_id=user_id, held=held)
        if not lesson:
            return
        stats = store_lesson(user_id, lesson)
        logger.info("LESSON_STORED user=%s text=%r stats=%s", user_id, lesson, stats)
    except Exception as e:  # noqa: BLE001
        logger.warning("LESSON_TASK_FAILED user=%s err=%s", user_id, e.__class__.__name__)


# ─── the nightly merge ──────────────────────────────────────────────────────

_SAME_PROMPT = """These are the lessons a coach keeps about one person: short notes on its own past misses with them. The list is short, so a lesson that only repeats another one takes a place a different lesson needs.

Find the repeats. A lesson repeats another when both come from the same kind of miss and tell the coach to do the same thing about it. Different wording, a different example, or an extra detail of the same instruction does not make it a different lesson.

It IS a different lesson when it is about a different situation or asks for a different action, even on the same subject: "check the gym's posted hours before sending them there" and "don't guess this year's holiday hours from last year's page" are two lessons. When you are not sure, they are different. Most lists have no repeats.

For each repeat, name the lesson to keep (the one that says it most completely), and for each lesson you would drop say what would be lost: an instruction the coach would no longer have (a different situation or a different action, not a detail or an example). If something would be lost, write it down, and that lesson is kept.

{lessons}

Return ONLY valid JSON: {{"groups": [{{"keep": "<id>", "drop": [{{"id": "<id>", "lost": "<the instruction only this lesson gives, or null>"}}]}}]}}
An empty list when there are no repeats."""


def same_lesson_groups(entries: list, *, user_id=None, client=None) -> list[dict]:
    """One small-model call over a person's held lessons → [{"keep": id, "drop": [ids]}], checked in code: every id
    is a held lesson, none is named twice, and a lesson the model says would lose something if dropped is not
    dropped. [] on fewer than two lessons, on nothing to merge and on any failure."""
    entries = [e for e in (entries or []) if e.get("id") and e.get("text")]
    if len(entries) < 2:
        return []
    try:
        from llm_client import make_client
        client = client or make_client()
        model = config.LESSONS_MODEL
        prompt = _SAME_PROMPT.format(lessons="\n".join(f"[{e['id']}] {e['text']}" for e in entries))
        settings = _call_settings(model)
        settings["max_tokens"] = max(settings["max_tokens"], 6000)   # a whole list to compare: 13 lessons ran past 2048
        resp = client.messages.create(model=model, messages=[{"role": "user", "content": prompt}], **settings)
        try:
            from cost_tracking import track
            track(user_id, "lessons.merge", model, resp)
        except Exception:  # pragma: no cover
            pass
        raw = next((b.text for b in (resp.content or [])
                    if getattr(b, "type", "text") == "text" and getattr(b, "text", None)), "")
        raw = raw.strip().replace("```json", "").replace("```", "").strip()
        if "{" in raw and "}" in raw:
            raw = raw[raw.index("{"):raw.rindex("}") + 1]
        data = json.loads(raw)
        held = {e["id"] for e in entries}
        seen: set = set()
        out = []
        for g in (data.get("groups") or []) if isinstance(data, dict) else []:
            keep = g.get("keep") if isinstance(g, dict) else None
            drop = []
            for d in (g.get("drop") or []) if isinstance(g, dict) else []:
                did, lost = (d.get("id"), d.get("lost")) if isinstance(d, dict) else (None, "not said")
                if lost and str(lost).strip().lower() not in ("null", "none", "nothing"):
                    logger.info("LESSON_MERGE_KEPT user=%s id=%s lost=%r", user_id, did, str(lost)[:120])
                    continue          # the model named something only this lesson says: it stays
                if did in held and did != keep:
                    drop.append(did)
            ids = [keep] + drop
            if keep not in held or not drop or seen & set(ids) or len(set(ids)) != len(ids):
                continue
            seen |= set(ids)
            out.append({"keep": keep, "drop": drop})
        return out
    except Exception as e:  # noqa: BLE001 — a nightly tidy must never raise
        logger.warning("LESSON_MERGE_FAILED user=%s err=%s", user_id, e.__class__.__name__)
        return []


# ─── rendering ──────────────────────────────────────────────────────────────

def lessons_block(user) -> tuple[str | None, list]:
    """(block_text, rendered_ids) for the loop/heartbeat context; (None, []) when the
    flag is off or there are no lessons. Ids are always shown — invalidation needs them."""
    if not config.LESSONS_ENABLED:
        return None, []
    profile = getattr(user, "user_profile_memory", None) or {}
    entries = [e for e in (profile.get(LESSONS_CATEGORY) or []) if e.get("text")]
    if not entries:
        return None, []
    lines = [f"- {e['text']} [id:{e.get('id')}]" for e in entries]
    return BLOCK_HEADER + "\n" + "\n".join(lines), [e.get("id") for e in entries]
