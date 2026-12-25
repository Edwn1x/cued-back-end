"""
Food leaves the pantry list (PANTRY_KEEPS_ENABLED).

Production 2026-12-24 (user 110): "a cup of your mung bean milk would get you close to 1,400". She made it on 12-15.
The pantry block had the line, "(on the list for 9 days)" beside it, under a heading that read "what they have at
home — prefer what they have". Nothing takes a line off that list except the person saying it is gone or the coach
logging it as eaten, so 60 of the 69 lines on file that day were over a week old, 17 of them from September.

  HEADING    what the coach reads above the list now: what the list is, and that a line can outlive the food.
  keeps      how many days each kind of food stays good, read once per line by a small model (PANTRY_KEEPS_MODEL)
             and saved on the row (pantry.keeps_days). Code keeps only a whole number from 1 to 365.
  beside     a line for food that does not keep says so: "(on the list for 9 days; this kind of food keeps about 4)".
  sweep()    nightly: reads the lines that have no figure yet, then takes off the list any food that keeps a month
             or less and has been there twice as long as it keeps. Food that keeps for months is never taken off.

Nothing here texts anyone, and no reply waits on the model call.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import config

logger = logging.getLogger(__name__)

PERISHABLE_MAX_DAYS = 30      # food that keeps longer than this is never taken off by age
GONE_AFTER = 2                # times its keeping time on the list, and then it comes off...
GONE_FLOOR_DAYS = 30          # ...but never sooner than this: the reader cannot know what went in the freezer (the
                              # founder's ground beef, "keeps 2 days", was still in his on day 8, 2026-12-24), and a
                              # line taken off wrongly is silent where a line asked about wrongly is one question
ROWS_PER_CALL = 40

HEADING = ("## PANTRY (food they said or showed they had, and how long ago)\n"
           "Nothing comes off this list by itself: a line stays until they say it is finished or you log it as eaten, "
           "so a line can outlive the food. How long each has been on the list is beside it. Food that keeps (dry, "
           "canned, frozen, sealed) is worth preferring when you suggest a meal. Food that does not keep (homemade, "
           "cooked, fresh, opened) is probably eaten or gone after a few days unless it went in the freezer: past that "
           "it is something to ask about (\"still have the…?\"), not a meal to suggest.\n")

_PROMPT = """Each line below is a food someone told their coach they had at home, in their own or the coach's words.
For each one, how many days does that kind of food usually stay good to eat, kept the way people normally keep it:
the fridge for fresh, cooked, opened or homemade food; the cupboard for dry, canned and sealed food; the freezer only
when the line says frozen. Give the usual figure, not the most cautious one. Anything that keeps for months is 365.

{lines}

Return ONLY valid JSON, one whole number of days per id: {{"<id>": <days>, ...}}"""


def enabled() -> bool:
    return bool(getattr(config, "PANTRY_KEEPS_ENABLED", False)) and bool(getattr(config, "RECEIPTS_ENABLED", False))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _call_settings(model: str) -> dict:
    """The models after Haiku 4.5 think by default and thinking counts toward max_tokens (as in lessons.py)."""
    if model.startswith("claude-haiku-4"):
        return {"max_tokens": 600}
    return {"max_tokens": 2048, "output_config": {"effort": "low"}}


def beside(item, days: int) -> str:
    """What goes beside a line that has been on the list `days` days, when the food on it does not keep."""
    keeps = getattr(item, "keeps_days", None)
    if not enabled() or not keeps or keeps > PERISHABLE_MAX_DAYS or days <= 0:
        return ""
    return f"; this kind of food keeps about {keeps} day{'s' if keeps != 1 else ''}"


def read_keeps(rows: list, *, user_id=None, client=None) -> dict[int, int]:
    """{row id: days it keeps} for these rows, from one small-model call. Only whole numbers from 1 to 365 for ids
    that were asked about come back; anything else is left for another night. Never raises."""
    if not rows:
        return {}
    try:
        from llm_client import make_client
        client = client or make_client()
        model = config.PANTRY_KEEPS_MODEL
        lines = "\n".join(f"{r.id}: {' '.join(str(r.label or r.item or '').split())[:120]}" for r in rows)
        resp = client.messages.create(model=model, messages=[{"role": "user", "content": _PROMPT.format(lines=lines)}],
                                      **_call_settings(model))
        try:
            from cost_tracking import track
            track(user_id, "pantry.keeps", model, resp)
        except Exception:  # pragma: no cover — cost tracking never blocks this
            pass
        raw = next((b.text for b in (resp.content or [])
                    if getattr(b, "type", "text") == "text" and getattr(b, "text", None)), "")
        raw = raw.strip().replace("```json", "").replace("```", "").strip()
        if "{" in raw and "}" in raw:
            raw = raw[raw.index("{"):raw.rindex("}") + 1]
        data = json.loads(raw)
        if not isinstance(data, dict):
            return {}
        asked = {r.id for r in rows}
        out = {}
        for k, v in data.items():
            try:
                rid, days = int(k), int(v)
            except (TypeError, ValueError):
                continue
            if rid in asked and not isinstance(v, bool) and 1 <= days <= 365:
                out[rid] = days
        return out
    except Exception as e:  # noqa: BLE001
        logger.warning("PANTRY_KEEPS_READ_FAILED user=%s err=%s", user_id, e.__class__.__name__)
        return {}


def gone(item, now: datetime) -> bool:
    """Food that keeps a month or less, on the list twice as long as it keeps and at least GONE_FLOOR_DAYS."""
    keeps, added = getattr(item, "keeps_days", None), getattr(item, "added_at", None)
    if not keeps or not added or keeps > PERISHABLE_MAX_DAYS:
        return False
    return (now - added).days >= max(GONE_AFTER * keeps, GONE_FLOOR_DAYS)


def sweep(now: datetime | None = None, *, client=None) -> dict:
    """Nightly. Returns {'read': n, 'taken_off': n}."""
    out = {"read": 0, "taken_off": 0}
    if not enabled():
        return out
    from models import PantryItem, get_session
    now = now or _utcnow()
    session = get_session()
    try:
        unread = (session.query(PantryItem).filter(PantryItem.depleted_at.is_(None), PantryItem.keeps_days.is_(None))
                  .order_by(PantryItem.user_id, PantryItem.id).all())
        by_user: dict[int, list] = {}
        for r in unread:
            by_user.setdefault(r.user_id, []).append(r)
        asks = [(uid, rows[i:i + ROWS_PER_CALL]) for uid, rows in by_user.items() for i in range(0, len(rows), ROWS_PER_CALL)]
    finally:
        session.close()
    for uid, rows in asks:                       # the model calls are made with no session or lock held
        keeps = read_keeps(rows, user_id=uid, client=client)
        if not keeps:
            continue
        session = get_session()
        try:
            for r in session.query(PantryItem).filter(PantryItem.id.in_(list(keeps))).all():
                r.keeps_days = keeps[r.id]
                out["read"] += 1
            session.commit()
        finally:
            session.close()
    session = get_session()
    try:
        for r in (session.query(PantryItem).filter(PantryItem.depleted_at.is_(None), PantryItem.keeps_days.isnot(None),
                                                   PantryItem.keeps_days <= PERISHABLE_MAX_DAYS).all()):
            if gone(r, now):
                r.depleted_at = now
                out["taken_off"] += 1
                logger.info("PANTRY_AGED_OUT user=%s id=%s item=%r on_list_days=%s keeps_days=%s",
                            r.user_id, r.id, r.label or r.item, (now - r.added_at).days, r.keeps_days)
        session.commit()
    finally:
        session.close()
    logger.info("PANTRY_KEEPS_SWEEP read=%s taken_off=%s", out["read"], out["taken_off"])
    return out
