"""Turn a thread timeline into the decision points Edwin coaches.

    python -m sim.decision_points            # every exported thread
    python -m sim.decision_points --thread u88 --redetect

Two steps per thread:
  1. commitment candidates ("i'll go at 10:30") — a model pass when an API key is
     present, rules otherwise. Edwin confirms or deletes each one on the capture page.
  2. decision points: sign-up, inbound turns, commitment due / next morning, silence at
     24 h / 3 d / 7 d, scheduled moments (morning, usual gym time, Sunday evening) and
     signals (missed planned session, logged session, weigh-in, first meal log).

Pure file in, file out. No database, no sends.
"""

from __future__ import annotations

import argparse
import re
from datetime import datetime, timedelta, timezone

from sim import llm
from sim import timeline as tl

TARGET_POINTS = 20
HARD_MAX = 30
MIN_ROUTINE = 5
MERGE_MIN = 20
CROWD_MIN = 10                                  # routine points closer than this are thinned
REPEAT_CAP = {"morning": 3, "gym_time": 3, "missed_session": 3}   # the same scheduled ask, at most this often
ENGAGED_INBOUND = 100                           # a thread with this many user texts gets the deeper cut
ENGAGED_POINTS = 60
FOOD_ONLY_CAP = 12                              # food reports are the bulk of a chatty thread; don't let them fill it
FALLBACK_MIN = 10                               # ONBOARDING_HOOK_FALLBACK_MINUTES: the SMS hook when an iMessage sign-up never texts

MUST_TYPES = {"signup", "first_contact_fallback", "commitment_due", "commitment_followup", "silence_3d", "silence_7d",
              "silence_24h_lapse", "sunday"}
REVEAL_MIN = {"signup": 24 * 60, "first_contact_fallback": 24 * 60, "inbound": 45, "commitment_due": 105, "commitment_followup": 240,
              "silence_24h": 24 * 60, "silence_24h_lapse": 24 * 60, "silence_3d": 24 * 60,
              "silence_7d": 24 * 60, "morning": 180, "gym_time": 180, "sunday": 300,
              "missed_session": 180, "session_logged": 120, "weigh_in": 120, "first_meal": 120}
ROUTINE_SCORE = {"first_meal": 90, "session_logged": 85, "weigh_in": 80, "missed_session": 75,
                 "silence_24h": 55, "gym_time": 40, "morning": 25, "inbound": 30}

# ---------------------------------------------------------------------------- commitments (rules)

_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
_DAY_RE = re.compile(r"\b(mon|tue|tues|wed|weds|thu|thur|thurs|fri|sat|sun)(?:day|sday|nesday|rsday|urday)?\b", re.I)
_TOMORROW_RE = re.compile(r"\b(tomorrow|tmrw|tmr|tmw|tomo)\b", re.I)
_TODAY_RE = re.compile(r"\b(tonight|tn|today|this (?:morning|afternoon|evening)|later|after (?:class|work|lab|school|practice|dinner|lunch|my \w+))\b", re.I)
_NOW_RE = re.compile(r"\b(now|rn|right now|omw|on my way|heading (?:over|there|out|to)|about to|bout to|leaving)\b", re.I)
_CLOCK_RE = re.compile(r"(?:\b(?:at|around|by|like)\s+|@\s*)(\d{1,2})(?::(\d{2}))?\s*(am|pm|a|p)?\b|\b(\d{1,2}):(\d{2})\s*(am|pm)?|\b(\d{1,2})\s*(am|pm)\b", re.I)
_ACTIVITY_RE = re.compile(r"\b(gym|lift|lifting|workout|work out|train|training|session|run|legs?|leg day|push|pull|upper|lower|full body|cardio|weigh|scale|meal prep|cook|log|go|going|do it|start|starting|hit it|hit the)\b", re.I)
_INTENT_RE = re.compile(r"\b(i'?ll|ill|i will|imma|ima|i'?m (?:gonna|going to|about to|bout to|down)|im (?:gonna|going to|down)|gonna|going to|planning (?:to|on)|let'?s|heading|about to|i can (?:go|do|make)|will do)\b", re.I)
_YES_RE = re.compile(r"^\W*(yes|yeah|yea|yep|yup|ya|ok|okay|okk+|bet|sure|down|fine|alr|alright|let'?s do it|sounds good|deal)\b", re.I)
_NEG_RE = re.compile(r"\b(can'?t|cannot|won'?t|not (?:going|gonna|today|tonight)|don'?t (?:want|wanna|think)|skip(?:ping)?|nah|no)\b", re.I)
_PAST_RE = re.compile(r"\b(went|did|done|finished|ate|had|was|yesterday|last night|already|just (?:got back|finished))\b", re.I)


def _hhmm(s: str | None) -> tuple[int, int] | None:
    try:
        h, m = (int(x) for x in (s or "").split(":")[:2])
        return h, m
    except ValueError:
        return None


def parse_due(text: str, said_local: datetime, usual: str | None) -> tuple[str | None, str]:
    """A due time in the user's local clock from what they wrote, or (None, why not)."""
    usual_hm = _hhmm(usual)
    day, basis = said_local.date(), []
    explicit_day = False
    if _TOMORROW_RE.search(text):
        day, explicit_day = day + timedelta(days=1), True
        basis.append("tomorrow")
    else:
        m = _DAY_RE.search(text)
        if m:
            want = _DAYS.index(m.group(1).lower()[:3])
            ahead = (want - said_local.weekday()) % 7
            day, explicit_day = day + timedelta(days=ahead), True
            basis.append(m.group(0).lower())

    clock = _CLOCK_RE.search(text)
    if clock:
        g = clock.groups()
        if g[0] is not None:
            h, mi, ap = int(g[0]), int(g[1] or 0), (g[2] or "").lower()
        elif g[3] is not None:
            h, mi, ap = int(g[3]), int(g[4]), (g[5] or "").lower()
        else:
            h, mi, ap = int(g[6]), 0, (g[7] or "").lower()
        if h > 23 or mi > 59:
            return None, "could not read the time"
        if ap.startswith("p") and h < 12:
            h += 12
        elif ap.startswith("a") and h == 12:
            h = 0
        elif not ap and h <= 12:
            options = [h % 12, h % 12 + 12]
            if usual_hm:
                h = min(options, key=lambda x: abs(x * 60 + mi - (usual_hm[0] * 60 + usual_hm[1])))
            else:
                h = options[1] if (h % 12) <= 7 else options[0]
            if not explicit_day:        # same day: must still be ahead of when they said it
                ahead = [o for o in options if (o, mi) > (said_local.hour, said_local.minute)]
                if ahead and (h, mi) <= (said_local.hour, said_local.minute):
                    h = ahead[0]
            basis.append("am/pm assumed")
        due = datetime(day.year, day.month, day.day, h, mi)
        if not explicit_day and due <= said_local.replace(tzinfo=None):
            due += timedelta(days=1)
            basis.append("time already passed, so next day")
        return due.strftime("%Y-%m-%dT%H:%M"), "; ".join(["clock time"] + basis)

    if _NOW_RE.search(text) and not explicit_day:
        return said_local.strftime("%Y-%m-%dT%H:%M"), "now"
    today = _TODAY_RE.search(text)
    if explicit_day or today:
        word = (today.group(1).lower() if today else "")
        if word.startswith("after "):
            return None, f"'{word}' has no clock time"
        if usual_hm:
            due = datetime(day.year, day.month, day.day, usual_hm[0], usual_hm[1])
            why = "their usual gym time"
        else:
            hour = {"this morning": 9, "this afternoon": 15}.get(word, 18 if explicit_day else 20)
            due = datetime(day.year, day.month, day.day, hour, 0)
            why = f"no time given, assumed {hour}:00"
        if due <= said_local.replace(tzinfo=None):
            if explicit_day:
                return None, "named a day but the usual time has passed"
            due = said_local.replace(tzinfo=None) + timedelta(minutes=45)
            why = "later today, no time given"
        return due.strftime("%Y-%m-%dT%H:%M"), "; ".join(basis + [why])
    return None, "no day or time named"


def detect_commitments_rule(thread: dict) -> list[dict]:
    usual = (thread.get("user") or {}).get("usual_gym_time")
    out, last_out = [], None
    for e in tl.events(thread):
        if e["kind"] == "outbound" and e.get("sender") not in ("tapback", "water"):
            last_out = e
            continue
        if e["kind"] != "inbound":
            continue
        text = (e.get("text") or "").strip()
        if not text or len(text) > 400:
            continue
        said_local = tl.to_local(thread, e["t"])
        has_time = bool(_CLOCK_RE.search(text) or _TOMORROW_RE.search(text) or _DAY_RE.search(text)
                        or _TODAY_RE.search(text) or _NOW_RE.search(text))
        activity, intent = bool(_ACTIVITY_RE.search(text)), bool(_INTENT_RE.search(text))
        source_text, confidence = text, 0.0
        if activity and has_time and (intent or not text.endswith("?")):
            if _PAST_RE.search(text) and not intent:
                continue
            if _NEG_RE.search(text) and not (_TOMORROW_RE.search(text) or _DAY_RE.search(text)):
                continue
            confidence = 0.75 if intent else 0.5
        elif _YES_RE.search(text) and last_out is not None and len(text) <= 80:
            asked = last_out.get("text") or ""
            recent = (tl.parse_t(e["t"]) - tl.parse_t(last_out["t"])) <= timedelta(hours=6)
            if recent and _ACTIVITY_RE.search(asked) and ("?" in asked or _TODAY_RE.search(asked)
                                                           or _CLOCK_RE.search(asked)):
                source_text, confidence = text + " " + asked, 0.4
        if not confidence:
            continue
        due, basis = parse_due(source_text, said_local, usual)
        out.append({"msg_id": e.get("msg_id"), "said_at": e["t"], "quote": text,
                    "what": "", "due_local": due, "due_basis": basis,
                    "confidence": confidence, "state": "candidate"})
    return _with_ids(out)


# ---------------------------------------------------------------------------- commitments (model)

_COMMIT_SCHEMA = {
    "type": "object",
    "properties": {"commitments": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "msg_id": {"type": "integer"},
            "quote": {"type": "string"},
            "what": {"type": "string"},
            "due_local": {"type": "string"},
            "due_basis": {"type": "string"},
            "confidence": {"type": "number"},
        },
        "required": ["msg_id", "quote", "what", "due_local", "due_basis", "confidence"],
        "additionalProperties": False}}},
    "required": ["commitments"],
    "additionalProperties": False,
}
_COMMIT_SYSTEM = """You are reading a text-message thread between a fitness coaching service and one user.
Find every COMMITMENT THE USER MADE: a message where the user says they will do something
about training, food, weigh-ins, sleep or their health at a named time or day ("i'll go at 10:30",
"tomorrow after class", "yeah" in reply to "gym tonight at 6?"). A yes to a specific proposal counts.

Do not include: things already done, questions, refusals, vague wishes with no day or time,
anything the coach said it would do, and school or social plans unrelated to coaching.

For each commitment return:
- msg_id: the [m…] id of the USER message that makes the commitment
- quote: that message's text, copied exactly (a contiguous part of it is fine)
- what: three to eight words on what they committed to
- due_local: when it is due in the user's local time, as YYYY-MM-DDTHH:MM, worked out from the
  message's own timestamp. Use "" when no clock time can be fixed (for example "after class").
  "tonight" with no time means their usual gym time if one is given below, else 20:00.
- due_basis: a few words on how you got the time
- confidence: 0 to 1

Return an empty list when there are none."""


def _transcript(thread: dict) -> str:
    name = (thread.get("user") or {}).get("name")
    lines = []
    for e in tl.events(thread):
        if e["kind"] not in tl.MESSAGE_KINDS or e.get("sender") in ("tapback", "water"):
            continue
        when = tl.to_local(thread, e["t"]).strftime("%a %Y-%m-%d %H:%M")
        who = f"[m{e.get('msg_id')}] USER" if e["kind"] == "inbound" else f"COACH ({e.get('sender')})"
        body = llm.redact(e.get("text") or "", name).replace("\n", " / ")
        lines.append(f"{when} {who}: {body}")
    return "\n".join(lines)


def detect_commitments_model(thread: dict, client=None) -> list[dict] | None:
    """Model pass. None when the call could not be made or was declined (caller uses rules)."""
    user = thread.get("user") or {}
    transcript = _transcript(thread)
    # A whole thread fits one request. Split on a line boundary, never truncate.
    chunks, limit = [], 600_000
    while len(transcript) > limit:
        cut = transcript.rfind("\n", 0, limit)
        chunks.append(transcript[:cut])
        transcript = transcript[cut + 1:]
    chunks.append(transcript)

    by_id = {e.get("msg_id"): e for e in tl.events(thread) if e["kind"] == "inbound"}
    found: list[dict] = []
    for chunk in chunks:
        prompt = (f"User timezone: {thread.get('tz')}. Usual gym time: {user.get('usual_gym_time') or 'unknown'}.\n"
                  f"Timestamps below are already in the user's local time.\n\n{chunk}")
        data = llm.json_call(_COMMIT_SYSTEM, prompt, _COMMIT_SCHEMA, client=client)
        if data is None:
            return None
        for c in data.get("commitments", []):
            src = by_id.get(c.get("msg_id"))
            if src is None:
                continue                      # not a real user message: drop it
            due = (c.get("due_local") or "").strip() or None
            if due:
                try:
                    due = datetime.fromisoformat(due).strftime("%Y-%m-%dT%H:%M")
                except ValueError:
                    due = None
            found.append({"msg_id": src.get("msg_id"), "said_at": src["t"],
                          "quote": src.get("text") or c.get("quote") or "",
                          "what": c.get("what") or "", "due_local": due,
                          "due_basis": c.get("due_basis") or "", "state": "candidate",
                          "confidence": float(c.get("confidence") or 0)})
    found.sort(key=lambda c: c["said_at"])
    return _with_ids(found)


def _with_ids(items: list[dict]) -> list[dict]:
    for i, c in enumerate(items, 1):
        c["id"] = f"c{i:02d}"
    return items


def commitments_path(thread_id: str, data=None):
    return tl.threads_dir(data) / f"{thread_id}.commitments.json"


def points_path(thread_id: str, data=None):
    return tl.threads_dir(data) / f"{thread_id}.points.json"


def detect_commitments(thread: dict, *, use_model: bool | None = None, client=None) -> dict:
    use_model = llm.available() if use_model is None else use_model
    items, source = None, "rule"
    if use_model:
        items = detect_commitments_model(thread, client=client)
        source = "model" if items is not None else "rule (model pass failed)"
    if items is None:
        items = detect_commitments_rule(thread)
    return {"source": source, "reviewed": not items, "items": items}


# ---------------------------------------------------------------------------- decision points

def _inbound_turns(ev: list[dict]) -> list[dict]:
    """Consecutive user texts with no coach words between them, and gaps under 3 minutes, are one turn."""
    turns, cur = [], None
    for e in ev:
        if e["kind"] == "inbound":
            t = tl.parse_t(e["t"])
            if cur and (t - cur["last"]) <= timedelta(seconds=180):
                cur["last"], cur["text"] = t, cur["text"] + " / " + (e.get("text") or "")
                cur["ids"].add(e.get("msg_id"))
            else:
                cur = {"first": t, "last": t, "text": e.get("text") or "", "ids": {e.get("msg_id")}}
                turns.append(cur)
        elif e["kind"] == "outbound" and e.get("sender") != "tapback":
            cur = None
    return turns


_HOT_RE = re.compile(r"\b(don'?t want|dont wanna|skip|hurts?|pain|sore|give up|quit|busy|can'?t|sick|stress|"
                     r"tired|how do i|what should|why|stop|too much|slow|confus|lost|nervous|scared)\b", re.I)


# What a user's text is doing, for picking inbound moments on the engaged threads and for
# drawing the grading sample. Keyword rules: good enough to choose points, not to judge them.
_TAG_RES = {
    "goal": re.compile(r"\b(my goal|goal is|i (?:want|wanna|need) to (?:lose|gain|get|be|hit|bench|squat|cut|bulk|look)|"
                       r"tryna (?:lose|gain|get|cut|bulk)|lose (?:weight|fat|the weight|\d+)|gain (?:weight|muscle)|"
                       r"bulk(?:ing)?|cutting|recomp|shredded|jacked|visceral|by (?:summer|spring|june|july|december|the end of))\b", re.I),
    "broke_commitment": re.compile(r"\b(can'?t (?:go|make)|couldn'?t (?:go|make)|didn'?t (?:go|make it|end up)|not going|"
                                   r"skip(?:ped|ping)?|i don'?t (?:wanna|want to)|i dont (?:wanna|want to)|maybe (?:tomorrow|tmrw|monday)|"
                                   r"too tired|got busy|no time|not happening|not today)\b", re.I),
    "weight": re.compile(r"\b(weigh(?:ed|ing|t)?(?: in)?|scale)\b.*\d|\b\d{2,3}(?:\.\d)? ?(?:lbs?|pounds)\b", re.I),
    "injury": re.compile(r"\b(hurts?|hurting|pain|injur\w*|sprain\w*|fractur\w*|x-?ray|doctor|sick|cough|dizzy|"
                         r"(?:thumb|wrist|knee|shoulder|back|ankle) (?:hurts?|is|feels|still))\b", re.I),
    "pushback": re.compile(r"\b(that'?s (?:wrong|not right|a lot|too (?:much|many|high))|too (?:much|many|high|slow)|"
                           r"i (?:told|said) (?:you|u)|already (?:told|said)|wym|what do (?:you|u) mean|why (?:are|is|do|did|would)|"
                           r"no shot|not right|i don'?t think that'?s|did (?:you|u) even|can'?t (?:you|u)|stop (?:sending|texting|asking)|"
                           r"this is so|nah (?:that|i|bro)|isn'?t that|bro really|come on)\b", re.I),
    "food": re.compile(r"\b(ate|eating|had (?:a|an|some|the|two|\d)|breakfast|lunch|dinner|snack|cal(?:s|ories)?|protei?n|protien|"
                       r"macros?|meal)\b|\[image attached\]", re.I),
}


def tags_of(text: str) -> list[str]:
    return [name for name, pat in _TAG_RES.items() if pat.search(text or "")]


def first_channel(thread: dict) -> str:
    """The channel the thread opened on, from its first message (a user can change later)."""
    for e in tl.events(thread):
        if e["kind"] in tl.MESSAGE_KINDS and e.get("channel"):
            return e["channel"]
    return (thread.get("user") or {}).get("channel") or "imessage"


def generate(thread: dict, commitments: list[dict] | None = None, *,
             target: int | None = None, hard_max: int | None = None, signup_rule: str = "always") -> dict:
    """signup_rule: "always" puts a point at sign-up (the first run); "by_channel" follows what
    Cued can do: on SMS it texts first, on iMessage the user texts first, and only if they
    have not texted FALLBACK_MIN minutes after signing up does an SMS fallback open."""
    ev = tl.events(thread)
    user = thread.get("user") or {}
    tz = tl.tz_of(thread)
    end = tl.parse_t(thread["exported_at"])
    signup = tl.parse_t(user.get("signup_at") or ev[0]["t"])
    setup_at = tl.parse_t(user["setup_completed_at"]) if user.get("setup_completed_at") else None
    usual, wake = _hhmm(user.get("usual_gym_time")), _hhmm(user.get("wake_time"))
    training_days = set(user.get("training_days") or [])
    inbound_ts = [tl.parse_t(e["t"]) for e in ev if e["kind"] == "inbound"]
    turns = _inbound_turns(ev)
    engaged = len(inbound_ts) >= ENGAGED_INBOUND
    if target is None:
        target = ENGAGED_POINTS if engaged else TARGET_POINTS
    if hard_max is None:
        hard_max = max(ENGAGED_POINTS, HARD_MAX) if engaged else HARD_MAX
    said_ids = {c.get("msg_id") for c in commitments or [] if c.get("state") == "confirmed"}
    cands: list[dict] = []

    def add(t: datetime, typ: str, why: str, score: int | None = None, tags: list[str] | None = None, **ref):
        if signup <= t <= end:
            cands.append({"t": t, "types": [typ], "why": [why], "ref": ref, "tags": list(tags or []),
                          "score": score if score is not None else ROUTINE_SCORE.get(typ, 30)})

    def last_inbound_before(t: datetime) -> datetime | None:
        prev = [x for x in inbound_ts if x <= t]
        return prev[-1] if prev else None

    def active(t: datetime, days: float) -> bool:
        li = last_inbound_before(t)
        anchor = li if li is not None else signup
        return (t - anchor) <= timedelta(days=days)

    def local_at(day, hm: tuple[int, int]) -> datetime:
        return datetime(day.year, day.month, day.day, hm[0], hm[1], tzinfo=tz).astimezone(timezone.utc)

    # 1. sign-up
    channel = first_channel(thread)
    first_in = inbound_ts[0] if inbound_ts else None
    if signup_rule == "always" or channel == "sms":
        cands.append({"t": signup, "types": ["signup"], "why": ["They just signed up."], "ref": {}, "tags": [], "score": 100})
    elif first_in is None or first_in > signup + timedelta(minutes=FALLBACK_MIN):
        cands.append({"t": signup + timedelta(minutes=FALLBACK_MIN), "types": ["first_contact_fallback"],
                      "why": [f"{FALLBACK_MIN} minutes after sign-up and they have not texted. On iMessage they text "
                              "first; from now an SMS can go out."], "ref": {}, "tags": [], "score": 100})

    # 2. inbound turns
    sitting_gap = timedelta(hours=6)          # a new sitting starts after 6 quiet hours
    for i, turn in enumerate(turns):
        opens = i == 0 or (turn["first"] - turns[i - 1]["last"]) > sitting_gap
        closes = i + 1 == len(turns) or (turns[i + 1]["first"] - turn["last"]) > sitting_gap
        score = ROUTINE_SCORE["inbound"] + min(len(turn["text"]) // 40, 10)
        if opens:
            score = 60
        if closes:
            score = max(score, 65)
        if _HOT_RE.search(turn["text"]):
            score = max(score, 70)
        tags = tags_of(turn["text"])
        if turn["ids"] & said_ids:
            tags.append("made_commitment")
        if engaged:                               # the deeper cut: moments that exercise the loop
            if {"goal", "pushback", "injury", "broke_commitment", "made_commitment"} & set(tags):
                score = max(score, 82)
            elif "weight" in tags:
                score = max(score, 78)
            elif "food" in tags:
                score = max(score, 58)
        if i == 0:
            score = 95
            tags.append("first_contact")
        add(turn["last"], "inbound", "They texted.", score, tags)

    # 3. commitments: 15 minutes before, and the next morning
    if wake:                                  # 20 minutes after they usually wake
        total = wake[0] * 60 + wake[1] + 20
        morning = (total // 60 % 24, total % 60)
    else:
        morning = (9, 0)
    no_due = 0
    # Several texts can confirm one plan ("alright", then "yeahhh", for the same 10:30).
    # One due time is one commitment: the last thing they said about it stands.
    by_due: dict[str, dict] = {}
    for c in commitments or []:
        if c.get("state") != "confirmed":
            continue
        if not c.get("due_local"):
            no_due += 1
            continue
        prev = by_due.get(c["due_local"])
        if prev is None or c["said_at"] >= prev["said_at"]:
            by_due[c["due_local"]] = c
    for c in sorted(by_due.values(), key=lambda c: c["said_at"]):
        due = tl.from_local(thread, c["due_local"])
        said = tl.parse_t(c["said_at"])
        due_label = tl.local_label(thread, due)
        quote = (c.get("quote") or "").strip().replace("\n", " ")[:140]
        before = due - timedelta(minutes=15)
        if before > said + timedelta(minutes=5):
            add(before, "commitment_due", f"They said: “{quote}”. That is due {due_label}; this is 15 minutes before.",
                100, commitment=c["id"], due=tl.iso(due))
        due_loc = due.astimezone(tz)
        day = due_loc.date() if due_loc.hour < 4 else due_loc.date() + timedelta(days=1)
        follow = local_at(day, morning)
        if follow <= due:
            follow = due + timedelta(hours=8)
        add(follow, "commitment_followup", f"The morning after “{quote}” (due {due_label}).",
            100, commitment=c["id"], due=tl.iso(due))

    # 4. silence at 24 h, 3 d, 7 d
    first_out = next((tl.parse_t(e["t"]) for e in ev if e["kind"] == "outbound"), None)
    anchors = inbound_ts or [first_out or signup]
    never = not inbound_ts
    for i, a in enumerate(anchors):
        nxt = anchors[i + 1] if i + 1 < len(anchors) else end
        gap = nxt - a
        for hours, typ in ((24, "silence_24h"), (72, "silence_3d"), (168, "silence_7d")):
            if gap > timedelta(hours=hours):
                label = {24: "24 hours", 72: "3 days", 168: "7 days"}[hours]
                why = (f"{label} since sign-up and they have not texted." if never
                       else f"{label} since their last text.")
                if typ == "silence_24h" and gap >= timedelta(days=3):
                    typ = "silence_24h_lapse"
                add(a + timedelta(hours=hours), typ, why, 100 if typ in MUST_TYPES else None)

    # 5-6. scheduled moments and the missed-session signal, one pass over local days
    sessions = [tl.parse_t(e["t"]) for e in ev if e["kind"] in ("session_start", "workout_logged", "set")]
    day = signup.astimezone(tz).date()
    last_day = end.astimezone(tz).date()
    first_morning_done = first_gym_done = False
    while day <= last_day:
        dow = _DAYS[day.weekday()]
        m_at = local_at(day, morning)
        if m_at > signup and active(m_at, 3):
            boost = 0 if first_morning_done or not (setup_at and m_at > setup_at) else 35
            first_morning_done = first_morning_done or bool(boost)
            add(m_at, "morning", "Morning, around when they wake.", ROUTINE_SCORE["morning"] + boost)
        if day.weekday() == 6:
            s_at = local_at(day, (19, 0))
            if s_at > signup and active(s_at, 10):
                add(s_at, "sunday", "Sunday evening.", 100)
        if usual and setup_at and dow in training_days:
            g_at = local_at(day, usual) - timedelta(minutes=30)
            if g_at > setup_at and active(g_at, 7):
                boost = 0 if first_gym_done else 25
                first_gym_done = True
                add(g_at, "gym_time", "30 minutes before their usual gym time on a planned training day.",
                    ROUTINE_SCORE["gym_time"] + boost)
                check = local_at(day, usual) + timedelta(hours=3)
                if check.astimezone(tz).date() != day or check.astimezone(tz).hour == 23 and check.astimezone(tz).minute > 30:
                    check = local_at(day + timedelta(days=1), (9, 0))
                day_start = local_at(day, (0, 0))
                if not any(day_start <= s <= check for s in sessions):
                    add(check, "missed_session",
                        "A planned training day; nothing logged 3 hours after their usual time.")
        day += timedelta(days=1)

    # 6. other signals
    for e in ev:
        t = tl.parse_t(e["t"])
        if e["kind"] == "session_end" and e.get("status") == "done":
            add(t + timedelta(minutes=5), "session_logged", "A session was just finished on the card.")
        elif e["kind"] == "workout_logged":
            add(t + timedelta(minutes=5), "session_logged", "A workout was just logged.")
        elif e["kind"] == "weigh_in":
            add(t + timedelta(minutes=2), "weigh_in", "A weigh-in was just logged.")
    first_meal = next((e for e in ev if e["kind"] == "meal"), None)
    if first_meal:
        add(tl.parse_t(first_meal["t"]) + timedelta(minutes=2), "first_meal", "Their first meal was just logged.")

    merged = _merge(sorted(cands, key=lambda c: c["t"]))
    chosen, dropped = _select(merged, target, hard_max)

    # Reveal window: this point's own window, never past the next point or their next text.
    points = []
    for i, c in enumerate(chosen):
        window = max(REVEAL_MIN.get(t, 60) for t in c["types"])
        until = c["t"] + timedelta(minutes=window)
        if i + 1 < len(chosen):
            until = min(until, chosen[i + 1]["t"])
        nxt_in = next((x for x in inbound_ts if x > c["t"]), None)
        if nxt_in is not None:
            until = min(until, nxt_in)
        until = min(until, end)
        points.append({"id": f"p{i + 1:02d}", "t": tl.iso(c["t"]), "local": tl.local_label(thread, c["t"]),
                       "types": c["types"], "why": " ".join(dict.fromkeys(c["why"])),
                       "tags": sorted(set(c.get("tags") or [])),
                       "ref": c["ref"], "reveal_until": tl.iso(until)})
    return {"thread_id": thread["thread_id"], "points": points,
            "stats": {"candidates": len(merged), "selected": len(points), "dropped": dropped,
                      "commitments_without_due_time": no_due}}


def _merge(cands: list[dict]) -> list[dict]:
    out: list[dict] = []
    for c in cands:
        both_inbound = out and "inbound" in c["types"] and "inbound" in out[-1]["types"]
        if (out and not both_inbound and "signup" not in out[-1]["types"]
                and (c["t"] - out[-1]["t"]) <= timedelta(minutes=MERGE_MIN)):
            prev = out[-1]
            prev["t"] = max(prev["t"], c["t"])
            prev["types"] = list(dict.fromkeys(prev["types"] + c["types"]))
            prev["why"] = prev["why"] + c["why"]
            prev["ref"] = {**prev["ref"], **c["ref"]}
            prev["tags"] = prev.get("tags", []) + c.get("tags", [])
            prev["score"] = max(prev["score"], c["score"])
        else:
            out.append({**c, "types": list(c["types"]), "why": list(c["why"]), "ref": dict(c["ref"]),
                        "tags": list(c.get("tags") or [])})
    return out


def _select(merged: list[dict], target: int, hard_max: int) -> tuple[list[dict], dict]:
    is_must = lambda c: bool(MUST_TYPES & set(c["types"]))  # noqa: E731
    must = [c for c in merged if is_must(c)]
    routine = [c for c in merged if not is_must(c)]
    dropped = {"must_thinned": 0, "routine": 0}

    is_first = lambda c: "first_contact" in (c.get("tags") or [])  # noqa: E731
    must += [c for c in routine if is_first(c)]         # the first thing they ever said is always a point
    routine = [c for c in routine if not is_first(c)]
    must.sort(key=lambda c: c["t"])
    room = hard_max - MIN_ROUTINE
    if len(must) > room:
        # Too many to coach in a sitting: keep every commitment and the sign-up, then thin
        # the rest evenly across the thread.
        core = [c for c in must if {"signup", "first_contact_fallback", "commitment_due", "commitment_followup"} & set(c["types"])
                or is_first(c)]
        rest = [c for c in must if c not in core]
        # Many confirmed commitments must not crowd out silence and Sundays: always keep
        # at least 6 of those, even if the thread then runs past the cap.
        keep_n = min(max(room - len(core), 6), len(rest))
        step = len(rest) / keep_n if keep_n else 0
        thinned = [rest[int(i * step)] for i in range(keep_n)] if keep_n else []
        dropped["must_thinned"] = len(rest) - len(thinned)
        must = sorted(core + thinned, key=lambda c: c["t"])

    slots = max(target - len(must), MIN_ROUTINE)
    slots = max(min(slots, hard_max - len(must)), MIN_ROUTINE)
    picked: list[dict] = []
    seen: dict[str, int] = {}
    for c in sorted(routine, key=lambda c: (-c["score"], c["t"])):
        if len(picked) >= slots:
            break
        capped = [t for t in c["types"] if t in REPEAT_CAP]
        if capped and all(seen.get(t, 0) >= REPEAT_CAP[t] for t in capped):
            continue
        food_only = set(c.get("tags") or []) == {"food"}
        if food_only and seen.get("#food", 0) >= FOOD_ONLY_CAP:
            continue
        if food_only:
            seen["#food"] = seen.get("#food", 0) + 1
        crowded = any(abs((c["t"] - p["t"]).total_seconds()) < CROWD_MIN * 60 for p in picked)
        if crowded and c["score"] < 65:
            continue
        picked.append(c)
        for t in c["types"]:
            seen[t] = seen.get(t, 0) + 1
    dropped["routine"] = len(routine) - len(picked)
    return sorted(must + picked, key=lambda c: c["t"]), dropped


# ---------------------------------------------------------------------------- cli

def build_thread(thread_id: str, data=None, *, redetect: bool = False, use_model: bool | None = None) -> dict:
    thread = tl.load_thread(thread_id, data)
    cpath = commitments_path(thread_id, data)
    commits = None if redetect else tl.load_json(cpath)
    if commits is None:
        commits = detect_commitments(thread, use_model=use_model)
        tl.save_json(cpath, commits)
    pts = generate(thread, commits["items"])
    tl.save_json(points_path(thread_id, data), pts)
    return {"commitments": commits, "points": pts}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Detect commitments and build decision points.")
    ap.add_argument("--thread", help="one thread id (default: every exported thread)")
    ap.add_argument("--data", default=None)
    ap.add_argument("--redetect", action="store_true", help="re-run commitment detection (discards review)")
    ap.add_argument("--rules-only", action="store_true", help="never call the model")
    args = ap.parse_args(argv)
    index = tl.load_json(tl.threads_dir(args.data) / "index.json", {"order": []})
    ids = [args.thread] if args.thread else index["order"]
    for tid in ids:
        if (tl.sessions_dir(args.data) / f"{tid}.jsonl").exists():
            print(f"{tid}: decisions already recorded, points left frozen")
            continue
        r = build_thread(tid, args.data, redetect=args.redetect,
                         use_model=False if args.rules_only else None)
        c, s = r["commitments"], r["points"]["stats"]
        kinds: dict[str, int] = {}
        for p in r["points"]["points"]:
            for t in p["types"]:
                kinds[t] = kinds.get(t, 0) + 1
        print(f"{tid}: {len(c['items'])} commitment candidates ({c['source']}), "
              f"{s['selected']} points of {s['candidates']} candidates {dict(sorted(kinds.items()))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
