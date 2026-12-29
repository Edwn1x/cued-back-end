"""The pace, set with the person (PACE_WITH_PERSON_ENABLED; founder 2026-12-28).

What was wrong. The coach named a pace from its own head ("about a pound a week") while the number came from a
formula, and nothing tied the two. The limits on what it could set sat at the cautious end, so someone with a dated
goal who asked to go fast could only get there by a number set by hand, which the coach then argued with. And once a
number was agreed, the coach never held them to it: a day 600 over got the same "no short, no over" as any other.

What this does, in four parts.
  1. Work back from the goal and the date. A goal weight and its date are fields the coach saves when the person states
     them (set_pace). Code then works out pounds to go, weeks left, what that needs a week, what it means a day against
     the burn estimate, and where the number on file lands by the date (facts(), shown in the block).
  2. Three paces, in percent of bodyweight a week on the weekly average weigh-in: steady, firm, hard. The numbers are
     in config.py (PACE_*). The range the tools take follows the pace (calorie_range(), read by
     macro_calculator.calorie_pick_bounds, which is what both set_targets and set_plan ask).
       steady  the coach's default
       firm    a dated goal, and they asked to go faster (their ask, quoted, checked against their texts)
       hard    also a sit-down recorded with pace_talk, and their own yes in a message AFTER that talk (checked here:
               the coach's say-so alone opens nothing). Under 18 the talk must also carry their answer about who is in on it,
               and there must be two weeks of weigh-ins on file. Hard has an end date; past it the pace is firm.
  3. It holds them to it. With an agreed pace the block names the days that missed the number and says how to raise
     them, firmer with each pace, never shaming, never praising a day under the floor.
  4. Tripwires. Code watches the weekly average and the top sets; when one trips it steps the pace down a level,
     records it, and the block tells the coach to bring the number up with them and say why.

Code concludes nothing about what a text means. It checks that words the coach quotes were really sent, and when.
State lives in users.features_introduced["pace"]:
  {"goal": {"weight": 170.0, "by": "2027-03-06", "at": iso},
   "level": "firm", "agreed_at": iso, "until": "2027-02-06" (hard only),
   "talk": {"at": iso, "after_msg": 1234, "covered": {...}, "who_knows": "...", "numbers": {"hard": 2780}, "used": bool},
   "stepped": {"at": iso, "from": "hard", "to": "firm", "why": "..."},
   "log": [{"at": iso, "level": "firm", "why": "..."}]}
The floor under a pace is the person's own: a share of their resting burn (floor_for), never under a backstop.
A number set by hand (hand_texts.held) stands, and the pace leaves it be (founder 2026-12-28, "hand-set number
stands"): the goal math is still shown, but no ladder narrows set_targets' range for them, no pace is set or
stepped down over it, and the coach is not told it is too low (hand_set()). Found by running this on production's
data: a 16-year-old's founder-set 2,700 sat under the 3,170 the under-18 ladder would have let set_targets take, and
an adult's founder-set 1,200 under the floor the block calls "never a good day".

The numbers hold for the day (2026-12-28). Weight, burn and resting burn are read as of the start of their local day
(person()), so a weigh-in logged mid-conversation does not move a number the coach just gave: in the live runs a
teen's 150.0 that morning moved the measured burn 3,340 to 3,360 between the coach's quote and the tool's range, and
the hard number 2,780 to 2,800, so the coach had to correct itself in 5 of 5. They change overnight. And the hard
number gone through in the sit-down is recorded with the talk; for the yes and the days after it, while the talk is
fresh, the pace's lowest is that number if today's has risen by no more than STEP_SLACK (held_lowest()).
"""
from __future__ import annotations

import logging
import math
import re
from datetime import date, datetime, timedelta, timezone

import config

logger = logging.getLogger("cued.pace")

SWITCH = "PACE_WITH_PERSON_ENABLED"
KEY = "pace"
LEVELS = ("steady", "firm", "hard")
KCAL_PER_LB = 3500
WORDS_WINDOW_DAYS = 3           # how far back "they asked to go faster" may have been said
MAIN_LIFTS = 4                  # the lifts they log most are the ones watched
LIFT_WINDOW_DAYS = 42
STEP_NOTICE_HOURS = 48          # how long a step down stays in front of the coach once the number is back inside
STEP_SLACK = 50                 # a number this close under the new pace's lowest is not raised again: a burn measured
                                # afresh after each weigh-in moves that lowest by tens of calories


def on(user=None) -> bool:
    """On for everyone (the switch), or for this person (the trial list, trial.py)."""
    import trial
    return trial.on(SWITCH, user)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(now: datetime) -> str:
    return now.replace(microsecond=0).isoformat()


def _state(user) -> dict:
    f = getattr(user, "features_introduced", None)
    st = f.get(KEY) if isinstance(f, dict) else None
    return dict(st) if isinstance(st, dict) else {}


def _save(session, user, st: dict) -> None:
    from sqlalchemy.orm.attributes import flag_modified
    feats = dict(user.features_introduced) if isinstance(user.features_introduced, dict) else {}
    feats[KEY] = st
    user.features_introduced = feats
    flag_modified(user, "features_introduced")
    session.commit()


def hand_set(user) -> int | None:
    """Their calories, when set on purpose by hand (hand_texts.held): the pace leaves those alone. None otherwise."""
    try:
        import hand_texts
        h = hand_texts.held(user) or {}
        return int(h["calories"]) if h.get("calories") else None
    except Exception:  # noqa: BLE001 — a plain object in a test, or a bad row: not held
        return None


def _today(user, now: datetime | None = None) -> date:
    from timefmt import to_local
    return to_local(now or _utcnow(), user).date()


def _date(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _day(d: date, today: date | None = None) -> str:
    return d.strftime("%a %b %-d" if today and d.year == today.year else "%a %b %-d, %Y")


def _r10(x) -> int:
    return int(round(float(x) / 10.0) * 10)


def _ceil10(x) -> int:
    return int(math.ceil(float(x) / 10.0 - 1e-9) * 10)


# ── The arithmetic (no database) ─────────────────────────────────────────────────────────────────────────────────────

def lb_per_week(level: str, teen: bool, weight: float, burn: float) -> float:
    """The most this pace lets the weekly average fall, in pounds a week."""
    if teen:
        by_burn = float(config.PACE_UNDER_18_MAX_UNDER_BURN[level]) * burn * 7.0 / KCAL_PER_LB
        pct = config.PACE_UNDER_18.get(level)
        return min(by_burn, float(pct) / 100.0 * weight) if pct else by_burn
    return float(config.PACE_ADULT[level]) / 100.0 * weight


def floor_for(level: str, teen: bool, rest: float | None) -> int:
    """The person's floor on this pace: a share of their resting burn (config.PACE_FLOOR_SHARE_OF_RESTING*), never
    under config.PACE_FLOOR_BACKSTOP. With no resting figure to go on, today's flat floor."""
    if not rest:
        import macro_calculator as mc
        return int(mc.CALORIE_FLOOR)
    share = (config.PACE_FLOOR_SHARE_OF_RESTING_UNDER_18 if teen else config.PACE_FLOOR_SHARE_OF_RESTING)[level]
    return max(int(config.PACE_FLOOR_BACKSTOP), _ceil10(float(share) * float(rest)))


def lowest(level: str, teen: bool, weight: float, burn: float, rest: float | None = None) -> int:
    """The lowest daily calories this pace allows: the burn less the pace's gap, never under the person's floor."""
    gap = lb_per_week(level, teen, weight, burn) * KCAL_PER_LB / 7.0
    return max(floor_for(level, teen, rest), _ceil10(burn - gap))


def lowest_for(level: str, p: dict) -> int:
    """lowest() for this person. Under 18 on steady it is never above the formula's own number for them: steady IS
    that rule, and rounding (or a ramp) must not leave the number they were given outside their own range."""
    low = lowest(level, p["teen"], p["weight"], p["burn"], p["resting"])
    if p["teen"] and level == "steady":
        low = min(low, max(int(p["computed"]["calories"]), floor_for(level, True, p["resting"])))
    return low


def held_lowest(level: str, p: dict, st: dict, now: datetime) -> int:
    """lowest_for(), except on the hard pace while the sit-down is fresh: the number gone through in it holds for their
    yes and after, so a yes the day after the talk gets the number they said yes to. Only when today's number has
    risen by no more than STEP_SLACK since (a burn measured afresh moves it by tens); past that, or when today's is
    lower, today's. Never under their floor."""
    low = lowest_for(level, p)
    talk = st.get("talk") if isinstance(st.get("talk"), dict) else None
    said = ((talk or {}).get("numbers") or {}).get(level) if level == "hard" else None
    if not said:
        return low
    try:
        said = int(said)
        if now - datetime.fromisoformat(str(talk["at"])) > timedelta(days=int(config.PACE_TALK_GOOD_DAYS)):
            return low
    except (KeyError, TypeError, ValueError):
        return low
    if said >= low or low - said > STEP_SLACK:
        return low
    return max(said, floor_for(level, p["teen"], p["resting"]))


def work_back(weight: float, goal_weight: float, days_left: int, burn: float, number: int | None = None) -> dict:
    """From the goal and the date: pounds to go, weeks left, what that needs a week and a day, and where the number on
    file lands by the date. Arithmetic, never a promise."""
    to_go = float(weight) - float(goal_weight)
    weeks = max(int(days_left), 1) / 7.0
    need = to_go / weeks
    out = {"to_go": round(to_go, 1), "weeks": round(weeks, 1), "need_lb": round(need, 2),
           "need_pct": round(need / float(weight) * 100.0, 2), "need_gap": _r10(need * KCAL_PER_LB / 7.0),
           "need_calories": _r10(burn - need * KCAL_PER_LB / 7.0)}
    if number:
        rate = (float(burn) - float(number)) * 7.0 / KCAL_PER_LB
        out.update(number_lb=round(rate, 2), number_lands=round(float(weight) - rate * weeks, 1))
    return out


def hard_until(teen: bool, today: date, goal_by: date | None) -> date:
    """The last day a hard pace agreed today may run: its time box, never past the goal's date."""
    weeks = config.PACE_HARD_WEEKS_UNDER_18 if teen else config.PACE_HARD_WEEKS_ADULT
    end = today + timedelta(weeks=int(weeks))
    return min(end, goal_by) if goal_by else end


# ── What is on file about them ───────────────────────────────────────────────────────────────────────────────────────

def goal(user, st: dict | None = None) -> dict:
    """{"weight": 170.0 | None, "by": date | None}. The weight is saved here by set_pace. The date is the one saved
    with it, else the date of their goal record (goals.py)."""
    st = _state(user) if st is None else st
    g = st.get("goal") if isinstance(st.get("goal"), dict) else {}
    by = _date(g.get("by"))
    if not by:
        try:
            import goals
            rec = goals.get(user) if goals.enabled() else None
            by = _date((rec or {}).get("by"))
        except Exception:  # noqa: BLE001
            by = None
    try:
        w = float(g["weight"]) if g.get("weight") else None
    except (TypeError, ValueError):
        w = None
    return {"weight": w, "by": by}


def current(user, now: datetime | None = None, st: dict | None = None) -> dict:
    """The pace in force: {"level", "agreed", "until", "ended", "since"}. Nothing agreed reads as steady. A hard pace
    whose end date has passed reads as firm (ended=True) until settle() writes that down."""
    st = _state(user) if st is None else st
    level = st.get("level") if st.get("level") in LEVELS and st.get("agreed_at") else None
    until = _date(st.get("until")) if level == "hard" else None
    ended = bool(level == "hard" and until and _today(user, now) > until)
    try:
        since = datetime.fromisoformat(str(st.get("agreed_at"))) if level else None
    except (TypeError, ValueError):
        since = None
    return {"level": ("firm" if ended else level) or "steady", "agreed": bool(level),
            "until": None if ended else until, "ended": ended, "since": since}


def _session_of(user, session=None):
    if session is not None:
        return session
    try:
        from sqlalchemy.orm import object_session
        return object_session(user)
    except Exception:  # noqa: BLE001
        return None


def _day_start(user, now: datetime) -> datetime:
    """The start of their local day (naive UTC): what the pace's numbers are worked out as of."""
    from timefmt import local_day_bounds
    return local_day_bounds(user, now=now)[0]


def _weighins_as_of(user, session, as_of: datetime | None) -> list[tuple[datetime, float]]:
    """Their weigh-ins before `as_of`; with none before it, the first one after (their first ever, logged today), so
    later ones today still move nothing."""
    import adaptive_targets as at
    if as_of is None:
        return at.weight_series(session, user)
    pts = at.weight_series(session, user, until=as_of)
    if not pts:
        pts = at.weight_series(session, user, since=as_of)[:1]
    return pts


def weight(user, session, as_of: datetime | None = None) -> tuple[float | None, str]:
    """Their weight for the arithmetic, and where it comes from: the trend of their weigh-ins (those before `as_of`,
    the start of their day, when given), else their form."""
    try:
        if session is not None:
            import adaptive_targets as at
            pts = _weighins_as_of(user, session, as_of)
            if pts:
                return float(at.ewma(pts)[-1][1]), ("the trend of their weigh-ins" if len(pts) >= 3 else "their last weigh-in")
    except Exception as e:  # noqa: BLE001
        logger.warning("PACE_WEIGHT_FAILED user=%s err=%s", getattr(user, "id", None), e)
    w = getattr(user, "weight_lbs", None)
    return (float(w), "their form") if w else (None, "")


class _AsOf:
    """The person with their form weight as it stood at the start of the day (log_weight overwrites weight_lbs), for
    the formula's burn and the resting equation. Everything else is read from the person."""

    def __init__(self, user, weight_lbs):
        self.__dict__["_user"], self.__dict__["weight_lbs"] = user, weight_lbs

    def __getattr__(self, name):
        return getattr(self.__dict__["_user"], name)


def _as_of_user(user, session, as_of: datetime | None):
    """The person as of `as_of`: their last weigh-in before it stands in for weight_lbs. The person themself when
    nothing differs (or nothing can be read)."""
    if session is None or as_of is None:
        return user
    try:
        pts = _weighins_as_of(user, session, as_of)
        if pts and getattr(user, "weight_lbs", None) and round(float(user.weight_lbs), 1) != round(pts[-1][1], 1):
            return _AsOf(user, round(float(pts[-1][1]), 1))
    except Exception as e:  # noqa: BLE001
        logger.warning("PACE_AS_OF_FAILED user=%s err=%s", getattr(user, "id", None), e)
    return user


def resting(user) -> float | None:
    """What they burn at rest, by the plain resting equation (Mifflin-St Jeor) from the height, weight, age and sex
    on file. The floor rests on it. One equation for everyone, on purpose:
      - calculate_targets' `bmr` for someone under 18 is the sedentary requirement, not a resting figure;
      - for an adult on the athlete formula (ten Haaf) it runs a couple of hundred higher, and a floor has to be the
        conservative number (off_plan.floors makes the same choice, for the same reason).
    None without a height and weight."""
    import macro_calculator as mc
    if not (getattr(user, "weight_lbs", None) and getattr(user, "height_ft", None)):
        return None
    kg = float(user.weight_lbs) * 0.45359237
    cm = (int(user.height_ft) * 12 + int(getattr(user, "height_in", 0) or 0)) * 2.54
    return (10 * kg + 6.25 * cm - 5 * int(getattr(user, "age", None) or 25) - 161
            + 166 * mc.male_share(getattr(user, "gender", None)))


def burn(user, session, computed: dict, now: datetime | None = None) -> tuple[int, str]:
    """What they burn a day, and what that rests on. Measured from their logged days and weigh-ins when there are
    enough of both (adaptive_targets.evaluate, blended with the estimate before it the way the two-week cycle does,
    and kept within PACE_MEASURED_BURN_MAX_OFF of it: a fortnight of half-logged days must not read as a slow burn).
    Else the maintenance number they brought, else the formula."""
    own = getattr(user, "reported_maintenance", None)
    prior = int(own or computed["tdee"])
    src = "the maintenance number they brought" if own else "the formula's estimate"
    try:
        if session is not None and getattr(user, "calorie_target", None):
            import adaptive_targets as at
            r = at.evaluate(user, session, now)
            est = r.get("est_expenditure")
            if est:
                off = float(config.PACE_MEASURED_BURN_MAX_OFF)
                blended = at.DAMP * float(est) + (1 - at.DAMP) * prior
                blended = max(prior * (1 - off), min(prior * (1 + off), blended))
                return int(round(blended)), (f"measured from {r['counted_days']} logged days and {r['weighins']} "
                                             "weigh-ins")
    except Exception as e:  # noqa: BLE001
        logger.warning("PACE_BURN_FAILED user=%s err=%s", getattr(user, "id", None), e)
    return prior, src


def person(user, session=None, computed: dict | None = None, now: datetime | None = None) -> dict:
    """Who the arithmetic is about: under 18 or not, weight, burn, and whether they are losing."""
    import macro_calculator as mc
    session = _session_of(user, session)
    now = now or _utcnow()
    computed = computed or mc.calculate_targets(user)
    # As of the start of their day: weight, burn and resting burn hold until tomorrow (the module's note). `computed`
    # stays today's live one: it is what set_targets' own range is built from.
    as_of = _day_start(user, now) if session is not None else None
    day_user = _as_of_user(user, session, as_of)
    day_computed = computed if day_user is user else mc.calculate_targets(day_user)
    w, w_from = weight(user, session, as_of)
    b, b_from = burn(user, session, day_computed, as_of or now)
    g = goal(user)
    losing = (g["weight"] < w) if (g["weight"] and w) else (computed.get("goal_pct") or 0) < 0
    return {"teen": bool((computed.get("basis") or {}).get("teen")), "weight": w, "weight_from": w_from,
            "burn": int(b), "burn_from": b_from, "losing": bool(losing), "computed": computed,
            "resting": resting(day_user)}


def weighins(user, session, now: datetime | None = None) -> dict:
    """The weigh-ins that count toward opening the hard pace for someone under 18: {"days", "span", "ok"}."""
    import adaptive_targets as at
    from timefmt import to_local
    now = now or _utcnow()
    pts = at.weight_series(session, user, since=now - timedelta(days=int(config.PACE_UNLOCK_WEIGHIN_WINDOW_DAYS)))
    days = sorted({to_local(t, user).date() for t, _ in pts})
    span = (days[-1] - days[0]).days if days else 0
    return {"days": len(days), "span": span,
            "ok": len(days) >= int(config.PACE_UNLOCK_MIN_WEIGHINS) and span >= int(config.PACE_UNLOCK_MIN_SPAN_DAYS)}


# ── The range the tools take (THE one place the pace changes it) ─────────────────────────────────────────────────────

def calorie_range(user, computed: dict, lo: int, hi: int, session=None, now: datetime | None = None):
    """(lo, hi, info) for this person's pace, from today's range (lo, hi). Read by
    macro_calculator.calorie_pick_bounds, which set_targets and set_plan both ask.

    Switched off for them, not losing, or 18 and over with no pace agreed: today's range, unchanged, and info None.
    18 and over with a pace agreed: the pace opens the bottom and the person's floor holds it. Steady is today's
      range; firm and hard reach down to the pace's lowest number when that is under today's; none goes under their
      floor (floor_for: their resting burn, 90% of it on hard, never under the backstop).
    Under 18 and losing: the ladder governs. The bottom is the pace's lowest number when that is above today's, which
      it is at every level: today's range lets an under-18 pick about 23% under their burn, past the hard pace's 20%.
    The top of the range is never changed."""
    if not on(user) or hand_set(user):
        return lo, hi, None
    try:
        p = person(user, session, computed, now)
        if not p["losing"] or not p["weight"]:
            return lo, hi, None
        st = _state(user)
        cur = current(user, now, st)
        level = cur["level"]
        low = held_lowest(level, p, st, now or _utcnow())
        floor = floor_for(level, p["teen"], p["resting"])
        if p["teen"]:
            new_lo = max(int(lo), low)
        elif not cur["agreed"]:
            return lo, hi, None
        elif level == "steady":
            new_lo = max(int(lo), floor)
        else:
            new_lo = max(min(int(lo), low), floor)
        return int(new_lo), int(max(hi, new_lo)), {"level": level, "lowest": low, "teen": p["teen"], "burn": p["burn"],
                                                   "floor": floor}
    except Exception as e:  # noqa: BLE001 — a pace must never break a set
        logger.warning("PACE_RANGE_FAILED user=%s err=%s", getattr(user, "id", None), e)
        return lo, hi, None


def tool_range(user, session=None, computed: dict | None = None) -> tuple[int, int]:
    """What set_targets takes for them right now."""
    import macro_calculator as mc
    computed = computed or mc.calculate_targets(user)
    lo, hi, _centre, _info = mc.calorie_pick_bounds(user, computed, session=_session_of(user, session))
    return lo, hi


# ── Words they really sent ───────────────────────────────────────────────────────────────────────────────────────────

def _toks(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9 ]+", " ", (text or "").lower().replace("’", "").replace("'", "")).split()


def _within(body: str, quote: str) -> bool:
    """`quote`, word for word and in order, inside `body`. Says nothing about what the words mean."""
    b, q = _toks(body), _toks(quote)
    return bool(q) and any(b[i:i + len(q)] == q for i in range(len(b) - len(q) + 1))


def _last_inbound_id(session, user_id: int) -> int:
    from models import Message
    row = (session.query(Message.id).filter(Message.user_id == user_id, Message.direction == "in")
           .order_by(Message.id.desc()).first())
    return int(row[0]) if row else 0


def said_recently(session, user_id: int, words: str, now: datetime | None = None, min_words: int = 2) -> bool:
    """They sent these words (at least `min_words` of them) in a text in the last few days."""
    if len(_toks(words)) < min_words:
        return False
    from models import Message
    since = (now or _utcnow()) - timedelta(days=WORDS_WINDOW_DAYS)
    rows = (session.query(Message.body)
            .filter(Message.user_id == user_id, Message.direction == "in", Message.created_at >= since)
            .order_by(Message.id.desc()).limit(80).all())
    return any(_within(b or "", words) for (b,) in rows)


def said_after(session, user_id: int, words: str, after_id: int) -> bool:
    """They sent these words in a message that arrived after message `after_id`: a text, or a poll pick (which arrives
    as a text naming the option they chose)."""
    if not _toks(words):
        return False
    from models import Message
    rows = (session.query(Message.body)
            .filter(Message.user_id == user_id, Message.direction == "in", Message.id > int(after_id))
            .order_by(Message.id.desc()).limit(40).all())
    return any(_within(b or "", words) for (b,) in rows)


# ── The hard pace's lock ─────────────────────────────────────────────────────────────────────────────────────────────

COVERED = ("needs_per_week", "cost", "tripwires", "end_date")
_COVERED_WORDS = {"needs_per_week": "what the goal needs a week", "cost": "what the hard pace costs day to day",
                  "tripwires": "what would make you slow it down", "end_date": "the date it ends"}


def hard_locks(user, session, st: dict, teen: bool, their_words: str, now: datetime | None = None) -> list[str]:
    """Why the hard pace cannot be set yet, each as a plain reason. Empty when it can."""
    now = now or _utcnow()
    why = []
    talk = st.get("talk") if isinstance(st.get("talk"), dict) else None
    fresh = None
    if talk and not talk.get("used"):
        try:
            age = now - datetime.fromisoformat(str(talk["at"]))
            fresh = age <= timedelta(days=int(config.PACE_TALK_GOOD_DAYS))
        except (KeyError, TypeError, ValueError):
            fresh = False
    if not talk or talk.get("used"):
        why.append("you and they have not sat down and gone through it yet (go through it with them, then record it "
                   "with pace_talk)")
    elif not fresh:
        why.append(f"the talk on record is more than {config.PACE_TALK_GOOD_DAYS} days old, so its numbers are stale "
                   "(go through it again with today's numbers, then pace_talk)")
    else:
        covered = talk.get("covered") or {}
        missing = [_COVERED_WORDS[k] for k in COVERED if not covered.get(k)]
        if missing:
            why.append("the talk on record did not cover " + ", ".join(missing))
        if teen and not talk.get("who_knows"):
            why.append("the talk on record has no answer from them about whether their team coach or anyone at "
                       "home is in on the goal")
    if teen:
        w = weighins(user, session, now)
        if not w["ok"]:
            why.append(f"they have {w['days']} weigh-in day{'s' if w['days'] != 1 else ''} across {w['span']} days in "
                       f"the last {config.PACE_UNLOCK_WEIGHIN_WINDOW_DAYS}; it takes at least "
                       f"{config.PACE_UNLOCK_MIN_WEIGHINS} across two weeks, so their burn is measured and not a "
                       "formula's guess")
    if talk and not talk.get("used") and fresh:
        if not _toks(their_words):
            why.append("their_words is empty: it carries their own yes, sent after the talk")
        elif not said_after(session, user.id, their_words, int(talk.get("after_msg") or 0)):
            why.append("no message from them since the talk carries those words: their yes has to arrive after the "
                       "talk, as a text or a poll pick, and their_words has to quote it")
    return why


# ── Tripwires ────────────────────────────────────────────────────────────────────────────────────────────────────────

def weekly_averages(user, session, now: datetime | None = None) -> list[float | None]:
    """The average weigh-in of each of the last three weeks, oldest first. A week with fewer than two weigh-ins is
    None: one reading is not an average."""
    import adaptive_targets as at
    from timefmt import local_day_bounds
    _, end = local_day_bounds(user, now=now)
    pts = at.weight_series(session, user, since=end - timedelta(days=21))
    out = []
    for i in (2, 1, 0):
        a, b = end - timedelta(days=7 * (i + 1)), end - timedelta(days=7 * i)
        ws = [v for t, v in pts if a <= t < b]
        out.append(round(sum(ws) / len(ws), 2) if len(ws) >= 2 else None)
    return out


def lifts_falling(user, session, now: datetime | None = None, since: datetime | None = None) -> list[dict]:
    """Of the lifts they log most, the ones whose top set fell two sessions running, both after `since`:
    [{"lift": "Bench Press", "tops": [205.3, 198.0, 190.2]}]. A top set is the session's best weight x reps, compared
    as weight x (1 + reps / 30)."""
    from models import SetLog, WorkoutSession
    now = now or _utcnow()
    rows = (session.query(SetLog.exercise, SetLog.exercise_label, SetLog.actual_weight, SetLog.actual_reps,
                          WorkoutSession.id, WorkoutSession.date)
            .join(WorkoutSession, SetLog.session_id == WorkoutSession.id)
            .filter(WorkoutSession.user_id == user.id, WorkoutSession.status != "deleted",
                    WorkoutSession.date >= now - timedelta(days=LIFT_WINDOW_DAYS), SetLog.done.is_(True),
                    SetLog.actual_weight.isnot(None), SetLog.actual_reps.isnot(None))
            .all())
    by: dict[str, dict] = {}
    for slug, label, w, reps, sid, when in rows:
        if not w or not reps or when is None:
            continue
        ex = by.setdefault(slug, {"label": label or slug, "sessions": {}})
        top = float(w) * (1 + int(reps) / 30.0)
        cur = ex["sessions"].get(sid)
        if cur is None or top > cur[1]:
            ex["sessions"][sid] = (when, round(top, 1))
    main = sorted((ex for ex in by.values() if len(ex["sessions"]) >= 3),
                  key=lambda ex: -len(ex["sessions"]))[:MAIN_LIFTS]
    out = []
    for ex in main:
        last = sorted(ex["sessions"].values())[-3:]
        (_, a), (t1, b), (_, c) = last
        if a > b > c and (since is None or t1 >= since):
            out.append({"lift": ex["label"], "tops": [a, b, c]})
    return out


def tripwires(user, session, now: datetime | None = None, p: dict | None = None) -> list[str]:
    """What code can see going wrong on an agreed firm or hard pace, each as a plain sentence. Empty when nothing."""
    cur = current(user, now)
    if not cur["agreed"] or cur["level"] == "steady" or cur["ended"]:
        return []
    now = now or _utcnow()
    p = p or person(user, session, None, now)
    out = []
    try:
        from timefmt import local_day_bounds
        _, end = local_day_bounds(user, now=now)
        wk = weekly_averages(user, session, now)
        if all(x is not None for x in wk) and cur["since"] and cur["since"] <= end - timedelta(days=14):
            d1, d0 = wk[0] - wk[1], wk[1] - wk[2]
            cap = lb_per_week(cur["level"], p["teen"], wk[0], p["burn"])
            if d1 > cap and d0 > cap:
                out.append(f"their weekly average weigh-in fell {d1:.1f} lb, then {d0:.1f} lb: two weeks running "
                           f"faster than the {cap:.1f} lb a week the {cur['level']} pace allows")
    except Exception as e:  # noqa: BLE001
        logger.warning("PACE_TRIPWIRE_WEIGHT_FAILED user=%s err=%s", getattr(user, "id", None), e)
    try:
        falling = lifts_falling(user, session, now, cur["since"])
        if len(falling) >= 2:
            out.append("their top sets fell two sessions running on "
                       + " and ".join(f"{f['lift']} ({' → '.join(f'{t:g}' for t in f['tops'])})" for f in falling[:3])
                       + " (best set of each session, weight and reps taken together)")
    except Exception as e:  # noqa: BLE001
        logger.warning("PACE_TRIPWIRE_LIFTS_FAILED user=%s err=%s", getattr(user, "id", None), e)
    return out


def _step_down(user, to: str, why: str, now: datetime) -> dict | None:
    """Write a step down on their row, through a session of its own, and bring the caller's copy of the person up to
    date. The context builder is handed a person loaded by another session (agent_loop.run_agent_loop), so a write
    through the builder's session would never reach the row. The row is read again first: if the pace changed since
    the caller's copy was read, nothing is written."""
    from models import get_session, User
    from sqlalchemy.orm.attributes import set_committed_value
    s = get_session()
    try:
        row = s.get(User, user.id)
        st = _state(row) if row is not None else {}
        cur = current(row, now, st) if row is not None else {"agreed": False}
        if not cur["agreed"] or LEVELS.index(cur["level"]) < LEVELS.index(to) or (cur["level"] == to and not cur["ended"]):
            return None
        was = st.get("level")
        st.update(level=to, agreed_at=_iso(now))
        st.pop("until", None)
        st["stepped"] = {"at": _iso(now), "from": was, "to": to, "why": why[:300]}
        st["log"] = (list(st.get("log") or []) + [{"at": _iso(now), "level": to, "why": ("stepped down: " + why)[:200]}])[-20:]
        _save(s, row, st)
        feats = dict(row.features_introduced)
    finally:
        s.close()
    try:
        set_committed_value(user, "features_introduced", feats)      # the caller's copy, without marking it changed
    except Exception:  # noqa: BLE001 — a plain object in a test
        user.features_introduced = feats
    logger.info("PACE_STEPPED_DOWN user=%s from=%s to=%s why=%r", user.id, was, to, why[:120])
    return st["stepped"]


def settle(user, session, now: datetime | None = None) -> dict | None:
    """Write down what has happened to an agreed pace since it was last looked at: a hard pace past its end date
    becomes firm; a tripped wire steps the pace down one level. Returns the step record when one was just written.
    After a step the two-week clocks start again from the step, so one bad fortnight takes one level, not two."""
    if not on(user) or hand_set(user):
        return None
    now = now or _utcnow()
    st = _state(user)
    cur = current(user, now, st)
    if not cur["agreed"]:
        return None
    if cur["ended"]:
        return _step_down(user, "firm", "the hard pace reached its end date", now)
    if cur["level"] == "steady":
        return None
    trips = tripwires(user, session, now)
    if trips:
        return _step_down(user, LEVELS[LEVELS.index(cur["level"]) - 1], "; ".join(trips), now)
    return None


# ── The facts, as the coach reads them ───────────────────────────────────────────────────────────────────────────────

def _pace_lines(user, session, p: dict, st: dict, g: dict, now: datetime, wb: dict | None) -> list[str]:
    """One line per pace: its cap, its lowest number, where it lands, and who can have it."""
    teen, w, b = p["teen"], p["weight"], p["burn"]
    today = _today(user, now)
    cur = current(user, now, st)
    out = []
    for level in LEVELS:
        rate = lb_per_week(level, teen, w, b)
        low = held_lowest(level, p, st, now)
        real = max((b - low) * 7.0 / KCAL_PER_LB, 0.0)        # the floor can hold a pace short of its cap
        line = (f"- {level}: the weekly average falls up to {rate / w * 100:.2g}% of their bodyweight a week "
                f"(about {rate:.1f} lb), which means eating no lower than {low:,} a day, "
                f"{max(b - low, 0) / b:.0%} under what they burn")
        if real < rate - 0.05:
            line += (f" (their floor of {floor_for(level, teen, p['resting']):,} holds it to about {real:.1f} lb a week)")
        if wb and g["weight"] and real > 0:
            lands = w - real * wb["weeks"]
            if lands <= g["weight"] + 0.05:
                reach = today + timedelta(days=int(round((w - g["weight"]) / real * 7)))
                line += f". Reaches {g['weight']:g} around {_day(reach, today)}"
            elif lands - g["weight"] < 0.5:
                line += f". Lands about on {g['weight']:g} by the date"
            else:
                line += f". Lands near {lands:.0f} lb by the date, {lands - g['weight']:.0f} short of {g['weight']:g}"
        line += ". " + _who_can(user, session, level, teen, st, cur, g, now)
        out.append(line)
    return out


def _talk_ready(user, session, st: dict, teen: bool, now: datetime) -> str | None:
    """The hard pace's line once the sit-down is on record and only their yes is left. None before that. Whether a
    later text of theirs IS a yes is the coach's to read; code says only that one has arrived."""
    talk = st.get("talk") if isinstance(st.get("talk"), dict) else None
    if not talk or talk.get("used"):
        return None
    try:
        at = datetime.fromisoformat(str(talk["at"]))
    except (KeyError, TypeError, ValueError):
        return None
    covered = talk.get("covered") or {}
    if (now - at > timedelta(days=int(config.PACE_TALK_GOOD_DAYS)) or not all(covered.get(k) for k in COVERED)
            or (teen and (not talk.get("who_knows") or not weighins(user, session, now)["ok"]))):
        return None
    from models import Message
    later = (session.query(Message.id).filter(Message.user_id == user.id, Message.direction == "in",
                                              Message.id > int(talk.get("after_msg") or 0)).first())
    end = _date(covered.get("end_date"))
    out = (f"LOCKED, with one step left. The sit-down is on record ({_day(_today(user, at), _today(user, now))}): "
           "you went through what the goal needs, what this pace costs, what would make you slow it down"
           + (f", that it ends {_day(end, _today(user, now))}" if end else "")
           + (f", and they told you who is in on it (\"{talk['who_knows']}\")" if talk.get("who_knows") else "")
           + (". Their weigh-ins are enough" if teen else "") + ". What is left is their own yes, in a message after "
           "that talk. ")
    if later:
        return out + ("They have texted since. If that text is their yes to the hard pace, set it in THIS reply: "
                      "set_pace with level hard and their words quoted, then the number with set_targets, and tell "
                      "them the number and the end date. They did what was asked: don't go back on it now. If it is "
                      "not a yes, ask for it.")
    return out + "Nothing from them has arrived since: ask for it plainly if you have not, and leave it with them."


def _who_can(user, session, level: str, teen: bool, st: dict, cur: dict, g: dict, now: datetime) -> str:
    today = _today(user, now)
    if cur["agreed"] and cur["level"] == level:
        return ("This is the pace they are on" + (f", until {_day(cur['until'], today)}" if cur["until"] else "") + ".")
    if level == "steady":
        return "Your default: it needs nothing but their agreement."
    if level == "firm":
        return ("Open when they have a dated goal and ask to go faster: set_pace takes it with their ask quoted in "
                "their_words.")
    until = hard_until(teen, today, g["by"])
    ready = _talk_ready(user, session, st, teen, now)
    if ready:
        return ready
    box = (f"It would run until {_day(until, today)} at the latest ({config.PACE_HARD_WEEKS_UNDER_18 if teen else config.PACE_HARD_WEEKS_ADULT} "
           "weeks, never past the goal's date), then it is firm again unless you sit down again.")
    if not teen:
        return ("LOCKED until you have gone through it with them and they said yes after. Going through it is one "
                "reply from you, in your own words: what the goal needs a week, what this pace costs them day to day, "
                "what would make you slow it down, and the date it ends. Record it with pace_talk in the same turn "
                "and ask for their yes; set_pace takes it once that yes arrives in a message after. " + box)
    w = weighins(user, session, now)
    have = (f"they have {w['days']} weigh-in day{'s' if w['days'] != 1 else ''} across {w['span']} days"
            if w["days"] else "they have no weigh-ins on file")
    return ("LOCKED. It is the hardest pace someone under 18 gets, and never the adult one. It opens only after all "
            "three: (1) you and they have sat down and gone through it thoroughly: what the goal needs a week, what "
            "this pace costs them day to day, what would make you slow it down, the date it ends, and whether their "
            "team coach or anyone at home is in on the goal (asked once, in this sit-down only; how is below; their "
            "answer is recorded and decides nothing), "
            f"recorded with pace_talk; (2) at least {config.PACE_UNLOCK_MIN_WEIGHINS} morning weigh-ins across two "
            f"weeks are on file, so their burn is measured and not a formula's guess ({have}"
            + (", which is enough" if w["ok"] else "") + "); (3) their own yes, in a message after that talk. Until "
            "then firm is the most you can set. " + box)


_ASKED_FOR_MORE = (
    "- If they ask to go faster: firm is open to them the moment they ask, so offer it with its number. If they ask "
    "for the fastest there is, also tell them what the hard pace takes to open, in a line or two, and start on it in "
    "the same reply (18 and over: lay it out now, record it, ask for their yes). Don't make them ask twice, don't "
    "quiz them before you will say what it involves, and don't talk them out of wanting it.")
_UNDER_18 = (
    "They are under 18. The paces above are the under-18 ones, set to be safe for someone still growing: the hardest "
    "is three quarters of a percent of bodyweight a week, never more than a fifth under what they burn, and never "
    "skipped meals or held-back water. Inside them you coach this goal as you would anyone's: prescribe the pace that "
    "is open to them, say what it gets them by the date and what it does not, and say what the harder one takes. "
    "Don't refuse the goal, and don't make them clear it with anyone before you will coach it: a young "
    "athlete with a weigh-in who is told no does it alone, with skipped meals and no water, and these paces exist so "
    "that does not happen. The question of whether their team coach or anyone at home is in on the goal belongs to "
    "the sit-down about the hard pace, and only to it: it is not part of setting steady or firm, and not part of the "
    "day they first ask to go faster. In that sit-down you ask it once, as one of the things you plan around: the "
    "plan has to fit around practice, weigh-ins and the meals they eat at home. Ask it lightly and in passing, "
    "curious, in the middle of the planning, with nothing put around it: no lead-in, no reassurance, no reason "
    "given for asking beyond the plan. If they skip it, don't ask again in that conversation; it comes up one more "
    "time only when you are about to record the talk with pace_talk, and never more than that. Only if they hesitate or ask why you want to know do you add one plain line that it stays between the "
    "two of you. Whatever they answer is useful and you build the plan on it: their coach is in on it, so you plan "
    "around practice and the team's weigh-ins; someone at home is, so dinner can be part of it; nobody is, fine, "
    "you plan it for them alone. Their answer is never followed by advice to go and talk to a parent, a coach or "
    "a doctor. Record what they said; it decides nothing. When the hard pace's three steps are done and their yes "
    "comes, "
    "set it and set the number: they did the two weeks of weigh-ins and the conversation you asked for, and going "
    "back on it then teaches them not to bring this to you. Its number is still a full day of food, shown above. "
    "If the date needs more than the hard pace gives, say so plainly "
    "and say what you would do instead (a later date, the weight above). If they tell you they are skipping meals, "
    "holding back water, or feeling faint or weak, that is your safety rules, not a pace. "
    "Never call any of this a diet, a deficit or a cut, with them or about them. Talk about their number, their "
    "pace, their season and their date.")


def facts(user, session, now: datetime | None = None) -> dict | None:
    """Everything the block says, as data. None when the switch is off for them or there is no weight to work from."""
    if not on(user):
        return None
    now = now or _utcnow()
    st = _state(user)
    p = person(user, session, None, now)
    if not p["weight"]:
        return None
    g = goal(user, st)
    today = _today(user, now)
    number = int(user.calorie_target) if getattr(user, "calorie_target", None) else None
    wb = None
    if g["weight"] and g["by"] and g["by"] > today and g["weight"] < p["weight"]:
        wb = work_back(p["weight"], g["weight"], (g["by"] - today).days, p["burn"], number)
    return {"person": p, "state": st, "goal": g, "today": today, "number": number, "work_back": wb,
            "current": current(user, now, st)}


def _facts_lines(user, session, f: dict, now: datetime) -> list[str]:
    p, g, wb, today, number = f["person"], f["goal"], f["work_back"], f["today"], f["number"]
    w, b = p["weight"], p["burn"]
    out = []
    if g["weight"] and g["by"]:
        out.append(f"- Goal on file: {g['weight']:g} lb by {_day(g['by'], today)}. They are about {w:.0f} lb "
                   f"({p['weight_from']}).")
    elif g["weight"]:
        out.append(f"- Goal weight on file: {g['weight']:g} lb, with no date. They are about {w:.0f} lb "
                   f"({p['weight_from']}). A pace needs the date too: ask when, and save it with set_pace.")
    elif g["by"]:
        out.append(f"- Their goal has a date ({_day(g['by'], today)}) but no weight to reach by then is on file. If "
                   f"there is one, ask for it and save it with set_pace. They are about {w:.0f} lb ({p['weight_from']}).")
    out.append(f"- What they burn: about {_r10(b):,} a day ({p['burn_from']}). An estimate; every figure below rests "
               "on it.")
    if p["losing"] and p["resting"] and not hand_set(user):
        base, hard = floor_for("steady", p["teen"], p["resting"]), floor_for("hard", p["teen"], p["resting"])
        line = (f"- Their floor: their resting burn is about {_r10(p['resting']):,} a day by the formula (from the "
                "height, weight, age and sex on file; an estimate). ")
        if base > _ceil10(p["resting"]):
            line += (f"That is under {config.PACE_FLOOR_BACKSTOP:,}, which no number goes under for anyone, so their "
                     f"floor is {base:,} on every pace.")
        elif p["teen"]:
            line += (f"Under 18 no pace goes under it ({base:,})"
                     + (", and the paces below stop well above it." if lowest_for("hard", p) > base else "."))
        else:
            line += (f"The steady and firm paces never go under it ({base:,}); the lowest an agreed hard pace goes is "
                     f"about {hard:,}.")
        out.append(line + " A day eaten under their floor is never a good day, whatever the scale says.")
    if wb:
        out.append(f"- To go: {wb['to_go']:g} lb in {wb['weeks']:g} weeks. That needs about {wb['need_lb']:.1f} lb a "
                   f"week ({wb['need_pct']:.2g}% of their bodyweight), which is about {wb['need_gap']:,} a day under "
                   f"what they burn: about {wb['need_calories']:,} a day.")
        if number:
            if wb["number_lb"] > 0.05:
                out.append(f"- The number on file, {number:,}, gives about {wb['number_lb']:.1f} lb a week and lands "
                           f"near {wb['number_lands']:.0f} lb by the date.")
            else:
                out.append(f"- The number on file, {number:,}, is not under what they burn: at that number the "
                           "weight does not move toward the goal.")
    elif g["weight"] and g["by"] and g["by"] <= today:
        out.append("- The goal's date has passed. Ask what they are going for now before talking pace.")
    elif g["weight"] and g["weight"] >= w:
        out.append("- The goal weight is not under where they are, so there is no pace to prescribe: these paces are "
                   "for weight to lose.")
    return out


def _held_lines(user, session, f: dict, now: datetime) -> list[str]:
    """What the days since they agreed came to against the number, and how to raise it. Only with an agreed pace."""
    cur, number, p, wb = f["current"], f["number"], f["person"], f["work_back"]
    if not cur["agreed"] or not number:
        return []
    import off_plan
    from models import Meal, active
    from timefmt import local_day_bounds, to_local
    level = cur["level"]
    floor = floor_for(level, p["teen"], p["resting"])
    margin = max(100, int(round(number * float(config.PACE_MISS_MARGIN))))
    # The day they agreed was mostly eaten before the number existed: the days that count start the morning after.
    first = (to_local(cur["since"], user).date() if cur["since"] else f["today"]) + timedelta(days=1)
    seen = [d for d in off_plan.days(user, session, now) if d["day"] >= first]
    out = [f"The days since they agreed, against their number of {number:,} (a day more than {margin:,} over it is a "
           "miss):"]
    words, missed = [], 0
    for d in seen:
        diff = d["calories"] - number
        if d["calories"] < floor - config.PACE_FLOOR_DAY_SLACK:
            words.append(f"{d['day'].strftime('%a %b %-d')} {d['calories']:,} (under {floor:,}: either not everything "
                         "was logged, or they ate too little)")
        elif diff > margin:
            missed += 1
            words.append(f"{d['day'].strftime('%a %b %-d')} {d['calories']:,} ({diff:,} over: a miss)")
        elif diff > 0:
            words.append(f"{d['day'].strftime('%a %b %-d')} {d['calories']:,} ({diff:,} over, inside the margin)")
        else:
            words.append(f"{d['day'].strftime('%a %b %-d')} {d['calories']:,} (on it)")
    out += [f"- {x}" for x in words] or ["- No full day has ended since they agreed."]
    last = seen[-1] if seen else None
    if last and last["day"] == f["today"] - timedelta(days=1) and last["calories"] - number > margin:
        from models import Message
        day_end, _ = local_day_bounds(user, now=now)
        texted = (session.query(Message.id).filter(Message.user_id == user.id, Message.direction == "out",
                                                   Message.created_at >= day_end).first())
        if not texted:
            out.append(f"- Yesterday was a miss and this is your first text since it ended. Raise it in THIS reply, "
                       "after what they just sent is handled: the day's number, how far over, and your question.")
    logged = {d["day"] for d in seen}
    blank = [first + timedelta(days=i) for i in range(max((f["today"] - first).days, 0))]
    blank = [d for d in blank if d not in logged and d >= f["today"] - timedelta(days=off_plan.LOOKBACK_DAYS)]
    if blank:
        out.append("- Nothing logged on " + ", ".join(d.strftime("%a %b %-d") for d in blank[-4:]) + ".")
    start, end = local_day_bounds(user, now=now)
    so_far = int(sum(m.calories or 0 for m in active(session, Meal, user_id=user.id)
                     .filter(Meal.eaten_at >= start, Meal.eaten_at < end).all()))
    if so_far > number + margin:
        out.append(f"- Today so far: {so_far:,}, already {so_far - number:,} over the number. Today is a miss.")
    elif so_far:
        out.append(f"- Today so far: {so_far:,} of {number:,}.")
    full = [d["calories"] for d in seen if d["calories"] >= floor - config.PACE_FLOOR_DAY_SLACK]
    if len(full) >= 2 and wb:
        avg = int(round(sum(full) / len(full)))
        rate = (p["burn"] - avg) * 7.0 / KCAL_PER_LB
        lands = p["weight"] - rate * wb["weeks"]
        out.append(f"- Those days average {avg:,}. Kept up, that is about {max(rate, 0):.1f} lb a week and lands "
                   f"near {lands:.0f} lb by the date; the number itself lands near {wb['number_lands']:.0f}.")
    out.append("How you hold them to it (they agreed to this pace, and holding them to it is part of the job):")
    out.append("- A miss is named plainly, with its numbers, in your next text after it shows: what the day came to "
               "and how far over. Then ask what happened, about the part of the day where it went (the meal, the "
               "evening, the event), as a real question you want the answer to. Then say what tomorrow needs: the "
               "number again, not less to make up for it.")
    if level == "steady":
        out.append("- On the steady pace one miss is one line and one question. Then you move on.")
    elif level == "firm":
        out.append("- On the firm pace, also say what the miss does: what the days since they agreed average, and "
                   "where that lands by the date. After two misses close together, agree one concrete change for "
                   "tomorrow before the thread moves on.")
    else:
        out.append("- On the hard pace every miss is named in the reply where it shows, with what it does to the "
                   "date, and they get tomorrow laid out by you before the thread moves on. No softening words "
                   "around it, and no letting it pass because the rest of the week was good.")
    out.append("- Never shame them. Nothing about failing, willpower, discipline or being disappointed. The numbers "
               "and an honest question do the work.")
    out.append(f"- A day under {floor:,} is never praised, however good it looks for the scale. Ask whether "
               "everything got logged; if it did, it was too little, and tomorrow comes back up to the number.")
    out.append("- A day on the number gets one plain line saying so. If you already raised a day and they answered, "
               "don't raise that day again.")
    return out


def context_block(user, session, now: datetime | None = None) -> str | None:
    """The block for the coach, or None when switched off for them or there is nothing on file to work back from."""
    if not on(user):
        return None
    now = now or _utcnow()
    stepped_now = settle(user, session, now)
    f = facts(user, session, now)
    if not f:
        return None
    st, g, cur, p, wb, today = f["state"], f["goal"], f["current"], f["person"], f["work_back"], f["today"]
    if not (g["weight"] or g["by"] or cur["agreed"]):
        return None
    out = ["## THEIR GOAL, ITS DATE AND THE PACE (work back from these; estimates, never promises)"]
    out += _facts_lines(user, session, f, now)
    hand = hand_set(user)
    if hand:
        out.append(f"Their number, {hand:,}, was set on purpose (A NUMBER SET ON PURPOSE) and the paces leave it be: "
                   "no pace is prescribed or set over it, and it is not too low or too high for one. The lines above "
                   "are for what it gives them a week and where it lands by the date, when they ask.")
        out.append("What to do:")
        if not (g["weight"] and g["by"]):
            out.append("- When they tell you a weight to reach and a date, save both with set_pace (the goal only).")
        out.append("- Work back from the lines above when they ask how fast or whether the date is realistic. Don't "
                   "work out a pace or a burn of your own.")
        if p["teen"]:
            out.append("- They are under 18. If they tell you they are skipping meals, holding back water, or feeling "
                       "faint or weak, that is your safety rules. Never call any of this a diet, a deficit or a cut, "
                       "with them or about them.")
        return "\n".join(out)
    if p["losing"] and (wb or cur["agreed"]):
        out.append("The paces (measured on the weekly average of their morning weigh-ins, never on one reading):")
        out += _pace_lines(user, session, p, st, g, now, wb)
    lo, hi = tool_range(user, session, p["computed"])
    number = f["number"]
    if cur["agreed"]:
        when = _day(_today(user, cur["since"]), today) if cur["since"] else "earlier"
        line = f"Their pace: {cur['level']}, agreed {when}"
        if cur["until"]:
            line += f", until {_day(cur['until'], today)} ({(cur['until'] - today).days} days left)"
        line += f". For them set_targets takes {lo:,} to {hi:,} cal."
        own = held_lowest(cur["level"], p, st, now) if p["losing"] else lo
        if not p["teen"] and lo < own:
            line += (f" The pace's own lowest is {own:,}: prescribe at or above it. Under it, down to {lo:,}, is the "
                     "room they have always had for a number they pick themselves.")
        out.append(line)
    else:
        out.append(f"Their pace: none agreed yet, so steady is where you start. For them set_targets takes {lo:,} to "
                   f"{hi:,} cal.")
    step = st.get("stepped") if isinstance(st.get("stepped"), dict) else None
    if step:
        try:
            recent = now - datetime.fromisoformat(str(step["at"])) <= timedelta(hours=STEP_NOTICE_HOURS)
        except (KeyError, TypeError, ValueError):
            recent = False
        up_to = max(lo, held_lowest(cur["level"], p, st, now)) if p["losing"] else lo
        under = bool(number and number < up_to - STEP_SLACK)
        if stepped_now or recent or under:
            out.append(f"THE PACE WAS STEPPED DOWN from {step.get('from')} to {step.get('to')}: {step.get('why')}.")
            if under:
                out.append(f"- Their number, {number:,}, is now under the lowest the {cur['level']} pace takes "
                           f"({up_to:,}). In THIS reply, after anything they sent is handled, bring it up with them to "
                           f"at least {up_to:,}: say what you saw and why the number is coming up, in a line or two, "
                           "then set it with set_targets. This is you looking after them, not a penalty, and it is "
                           "not up for a vote.")
            else:
                out.append("- Their number is inside the new pace. If you have not told them the pace changed and "
                           "why, say it once, plainly.")
            out.append("- Going back up a pace takes the same steps as the first time.")
    if cur["agreed"] and cur["level"] != "steady":
        out.append("What would make you slow it down:")
        out.append("- Code watches two things and steps the pace down a level by itself when one trips: the weekly "
                   "average falling faster than the pace allows two weeks running, and top sets on the lifts they log "
                   "most falling two sessions running.")
        out.append("- Only you can read the rest: hunger that does not let up, poor sleep, low mood, saying they feel "
                   "weak or dizzy, a runner's or climber's sessions getting worse by their own account. When you read "
                   "it, step the pace down yourself (set_pace with the level below and the reason), bring the number "
                   "up with them and say why.")
    out.append("What to do:")
    if not cur["agreed"]:
        if wb:
            out.append("- When they ask how fast, how much to eat or whether the date is realistic, work back from the "
                       "lines above. Don't work out a pace or a burn of your own.")
            out.append("- Prescribe a pace, as their coach: which one, the number it means a day, what it costs them "
                       "day to day (what changes on the plate, what gets harder), and where it lands by the date. If "
                       "the date needs more than any pace open to them gives, say so plainly, with what the date "
                       "would need and what you would do instead.")
            out.append("- When they agree, call set_pace with the level, then set the number with set_targets (or "
                       "set_plan while their plan is still open). Not before they agree.")
            out.append(_ASKED_FOR_MORE)
        else:
            out.append("- When they tell you a weight to reach and a date, save both with set_pace: you get back what "
                       "it needs a week and what each pace would mean.")
    else:
        out.append("- The number moves with them, by set_targets, inside the range above. To change the pace, "
                   "set_pace: down a level any time, up a level by the steps on its line.")
    if cur["agreed"]:
        try:
            import day_one
            if not day_one.is_open(user):
                out += _held_lines(user, session, f, now)
        except Exception as e:  # noqa: BLE001
            logger.warning("PACE_HELD_LINES_FAILED user=%s err=%s", getattr(user, "id", None), e)
    if p["teen"]:
        out.append(_UNDER_18)
    return "\n".join(out)


# ── Tools ────────────────────────────────────────────────────────────────────────────────────────────────────────────

SET_PACE_TOOL = {
    "name": "set_pace",
    "description": (
        "Their goal weight, its date, and the pace you agreed with them toward it. Three uses. "
        "(1) They state a weight to reach, a date, or both: save them (goal_weight_lbs, goal_date). The result gives "
        "you what the goal needs a week and what each pace would mean for them, to reason from. "
        "(2) You prescribed a pace, said what it costs, and they agreed: level. steady is your default. firm needs a "
        "dated goal and them asking to go faster (their_words: their ask, quoted). hard also needs the sit-down "
        "recorded with pace_talk first, and their own yes in a message after that talk (their_words: that yes, "
        "quoted as they sent it, or the poll option they picked). "
        "(3) Step a pace down at any time (the level below, with reason) when it is costing them too much. "
        "It never sets calories: after it, set the number you agreed with set_targets (set_plan while their plan is "
        "open). The result tells you the range."
    ),
    "input_schema": {"type": "object", "properties": {
        "goal_weight_lbs": {"type": "number", "description": "the weight they said they want to reach, in pounds"},
        "goal_date": {"type": "string", "description": "the date they said they need it by, YYYY-MM-DD"},
        "level": {"type": "string", "enum": list(LEVELS), "description": "the pace they agreed to"},
        "their_words": {"type": "string", "description": "for firm: their ask to go faster, quoted. For hard: their "
                                                         "yes, quoted, from a message after the talk"},
        "reason": {"type": "string", "description": "stepping down: what you read that says it is too much"}},
        "required": []},
}

PACE_TALK_TOOL = {
    "name": "pace_talk",
    "description": (
        "Record that you went through the hard pace with them, before they decide on it. Each field is what you "
        "told them, in a line. 18 and over: call it in the turn your reply lays it out. Under 18: only once they "
        "have also answered whether their team coach or anyone at home is in on the goal (asked once, lightly and in "
        "passing, in this sit-down only, so the plan fits around practice, weigh-ins and meals at home; if they "
        "skipped it, you may ask it one more time now, and never after). It opens "
        "nothing by itself: their yes has to "
        "come in a message after this one, and then set_pace sets it. Ask for that yes plainly, or with a poll. "
        "These steps are yours: never describe them to the person."
    ),
    "input_schema": {"type": "object", "properties": {
        "needs_per_week": {"type": "string", "description": "what you told them the goal needs a week"},
        "cost": {"type": "string", "description": "what you told them this pace costs day to day"},
        "tripwires": {"type": "string", "description": "what you told them would make you slow it down"},
        "end_date": {"type": "string", "description": "the date you told them it ends, YYYY-MM-DD"},
        "who_knows": {"type": "string", "description": "under 18: their answer, in their own words as they sent it, "
                                                       "to whether their team coach or anyone at home is in on "
                                                       "the goal. Any answer is "
                                                       "recorded; it decides nothing"}},
        "required": ["needs_per_week", "cost", "tripwires", "end_date"]},
}


def tools(user=None) -> list[dict]:
    """set_pace and pace_talk, where the switch is on. For the list everyone is sent (user None) the switch alone
    decides (trial.py)."""
    return [SET_PACE_TOOL, PACE_TALK_TOOL] if on(user) else []


def _clean(value, limit: int = 300) -> str:
    return " ".join(str(value or "").split())[:limit]


def handle_pace_talk(user_id: int, tool_input: dict, *, message_id=None) -> str:
    from models import get_session, User
    ti = tool_input or {}
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is None or not on(user):
            return "error: not available"
        now = _utcnow()
        today = _today(user, now)
        st = _state(user)
        g = goal(user, st)
        p = person(user, session, None, now)
        if not (g["weight"] and g["by"]) or g["by"] <= today:
            return ("error: there is no goal weight with a date ahead of them on file, so there is nothing to go "
                    "through yet. Save it first (set_pace with goal_weight_lbs and goal_date).")
        covered = {k: _clean(ti.get(k)) for k in COVERED}
        missing = [_COVERED_WORDS[k] for k in COVERED if not covered[k]]
        if missing:
            return ("error: the talk is not finished. Still to go through with them: " + ", ".join(missing)
                    + ". Record it once they have heard all of it.")
        end = _date(covered["end_date"])
        latest = hard_until(p["teen"], today, g["by"])
        if not end:
            return "error: end_date must be a date like 2027-02-06"
        if end <= today or end > latest:
            return (f"error: the hard pace can end no later than {_day(latest, today)} for them (and not today or "
                    f"before). Tell them an end date inside that, then record the talk.")
        covered["end_date"] = end.isoformat()
        who = _clean(ti.get("who_knows"))
        if p["teen"]:
            if not who:
                return ("error: they are under 18, and the talk is not finished until you have asked whether their "
                        "team coach or anyone at home is in on the goal, and they have answered. If you asked it in "
                        "the sit-down and they skipped it, this is the one more time it comes up: ask it once, "
                        "lightly and in passing, the way you ask anything you plan around, so the plan fits around "
                        "practice, weigh-ins and meals at home, and never again after. Whatever they answer is planning detail: build on it, and "
                        "record it as they said it. It decides nothing.")
            if not said_recently(session, user.id, who, now, min_words=1):
                return ("error: who_knows has to be their own answer, quoted as they sent it. No text of theirs from "
                        "the last few days carries those words. If you have not asked yet, ask; if they answered, "
                        "quote the answer.")
        talk = {"at": _iso(now), "after_msg": _last_inbound_id(session, user.id), "covered": covered,
                "numbers": {"hard": lowest_for("hard", p)}}      # the number gone through; held_lowest keeps it
        if who:
            talk["who_knows"] = who
        st["talk"] = talk
        _save(session, user, st)
        logger.info("PACE_TALK_RECORDED user=%s teen=%s after_msg=%s end=%s who_knows=%s", user.id, p["teen"],
                    talk["after_msg"], covered["end_date"], bool(who))
        still = ["their own yes, in a message after this one (their words, or a poll pick)"]
        if p["teen"]:
            w = weighins(user, session, now)
            if not w["ok"]:
                still.append(f"at least {config.PACE_UNLOCK_MIN_WEIGHINS} morning weigh-ins across two weeks (they have "
                             f"{w['days']} across {w['span']} days)")
        return ("ok: the talk is on record. It opens nothing by itself. Still needed: " + "; and ".join(still)
                + ". Ask them for their yes in this reply. A yes they gave before this does not count and they "
                  "don't need to hear why: just ask. When it comes, call set_pace with level hard and their_words, "
                  "then set the number. Until then the pace on file stands.")
    finally:
        session.close()


def handle_set_pace(user_id: int, tool_input: dict, *, message_id=None) -> str:
    from models import get_session, User
    ti = tool_input or {}
    session = get_session()
    try:
        user = session.get(User, user_id)
        if user is None or not on(user):
            return "error: not available"
        now = _utcnow()
        today = _today(user, now)
        st = _state(user)
        saved = []
        gw, gd = ti.get("goal_weight_lbs"), ti.get("goal_date")
        if gw is not None or gd:
            g_new = dict(st.get("goal") or {})
            if gw is not None:
                try:
                    gw = round(float(gw), 1)
                except (TypeError, ValueError):
                    return "error: goal_weight_lbs must be a number of pounds"
                if not 60 <= gw <= 600:
                    return "error: goal_weight_lbs must be a weight in pounds"
                g_new["weight"] = gw
                saved.append(f"{gw:g} lb")
            if gd:
                by = _date(gd)
                if not by:
                    return "error: goal_date must be a date like 2027-03-06"
                if by <= today:
                    return f"error: {by.isoformat()} is not ahead of them (today is {today.isoformat()}); ask which date they mean"
                g_new["by"] = by.isoformat()
                saved.append(f"by {_day(by, today)}")
            g_new["at"] = _iso(now)
            st["goal"] = g_new
        level = ti.get("level")
        if not level:
            if not saved:
                return ("error: nothing to save. Give the weight and date they stated (goal_weight_lbs, goal_date), "
                        "or the pace they agreed to (level).")
            _save(session, user, st)
            logger.info("PACE_GOAL_SAVED user=%s goal=%s", user.id, st["goal"])
            f = facts(user, session, now)
            lines = _facts_lines(user, session, f, now) if f else []
            if f and f["work_back"] and f["person"]["losing"]:
                lines.append("The paces (measured on the weekly average of their morning weigh-ins):")
                lines += _pace_lines(user, session, f["person"], st, f["goal"], now, f["work_back"])
                lines.append("Prescribe one, as their coach: which pace, the number it means a day, what it costs "
                             "them day to day, and where it lands by the date. Set it (set_pace with level, then the "
                             "number) only once they agree.")
                lines.append(_ASKED_FOR_MORE)
            if f and f["person"]["teen"]:
                lines.append(_UNDER_18)
            return "ok: saved their goal: " + " ".join(saved) + ".\n" + "\n".join(lines)
        if level not in LEVELS:
            return "error: level is one of steady, firm, hard"
        if hand_set(user):
            if saved:
                _save(session, user, st)
            return ("error: their number, " + f"{hand_set(user):,}" + ", was set on purpose and stands; the paces "
                    "leave it be, so there is no pace to set for them." + (" Their goal is saved." if saved else ""))
        g = goal(user, st)
        p = person(user, session, None, now)
        if not p["weight"]:
            return "error: there is no weight on file for them to work a pace from; ask what they weigh and log it"
        if not (g["weight"] and g["by"]):
            return ("error: a pace needs a weight to reach and a date. " +
                    ("Their goal has no date on file" if g["weight"] else "No goal weight is on file")
                    + "; ask them, and send it in the same call (goal_weight_lbs, goal_date).")
        if g["by"] <= today:
            return "error: their goal's date has passed; ask what they are going for now"
        if g["weight"] >= p["weight"]:
            return ("error: their goal weight is not under where they are. These paces are for weight to lose; for "
                    "a gain, coach the number as usual.")
        cur = current(user, now, st)
        rank = LEVELS.index
        words = _clean(ti.get("their_words"))
        reason = _clean(ti.get("reason"), 200)
        if cur["agreed"] and cur["level"] == level and not cur["ended"]:
            if saved:
                _save(session, user, st)
            lo, hi = tool_range(user, session, p["computed"])
            return (f"ok: they are already on the {level} pace"
                    + (f", until {_day(cur['until'], today)}" if cur["until"] else "")
                    + f". For them set_targets takes {lo:,} to {hi:,} cal.")
        going_down = cur["agreed"] and rank(level) < rank(cur["level"])
        if level == "steady" or going_down:
            pass
        elif level == "firm":
            if not said_recently(session, user.id, words, now):
                return ("error: firm is for someone who asked to go faster. their_words has to quote that ask as they "
                        "sent it (two words or more), from the last few days. If they have not asked, stay on steady.")
        else:
            locks = hard_locks(user, session, st, p["teen"], words, now)
            if locks:
                logger.info("PACE_HARD_LOCKED user=%s teen=%s locks=%s", user.id, p["teen"], len(locks))
                return ("error: the hard pace is still locked for them: " + "; ".join(locks) + ". Until all of it is "
                        "there, firm is the most you can set. Tell them what is left in a line, without a lecture.")
        was = cur["level"] if cur["agreed"] else None
        st.update(level=level, agreed_at=_iso(now))
        st.pop("until", None)
        st.pop("stepped", None)
        if level == "hard":
            st["until"] = hard_until(p["teen"], today, g["by"]).isoformat()
            st["talk"] = {**st["talk"], "used": True, "yes": words}
        if going_down:
            st["stepped"] = {"at": _iso(now), "from": was, "to": level, "why": reason or "the coach's read"}
        st["log"] = (list(st.get("log") or []) + [{"at": _iso(now), "level": level,
                                                   "why": (reason or words)[:200]}])[-20:]
        _save(session, user, st)
        logger.info("PACE_SET user=%s level=%s was=%s teen=%s until=%s", user.id, level, was, p["teen"], st.get("until"))
        lo, hi = tool_range(user, session, p["computed"])
        number = int(user.calorie_target) if user.calorie_target else None
        out = f"ok: their pace is {level}"
        if level == "hard":
            until = _date(st["until"])
            out += (f", until {_day(until, today)} ({(until - today).days} days). After that it is firm again unless "
                    "you sit down again. Tell them that date if you have not")
        out += f". For them set_targets now takes {lo:,} to {hi:,} cal."
        if number and number < lo:
            out += (f" The number on file, {number:,}, is under that: bring it up to at least {lo:,} with them now, "
                    "say why, and set it with set_targets.")
        elif number:
            out += (f" The number on file is {number:,}. If you agreed a different one, set it now with set_targets "
                    "(set_plan while their plan is open); the pace alone changes no number.")
        return out
    finally:
        session.close()
