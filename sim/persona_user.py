"""The simulated user: dice in code, voice from a model.

Code decides whether the person replies and when, from the persona's real rates by the kind of
text the coach sent. What the coach wrote never changes the odds. Code also draws a hidden life
for the 14 days (how busy each day is, whether a planned session really happens) before the
first text. The model only writes the words, in the persona's voice, and is told the hidden
facts so that what the person says stays consistent with what really happened.
"""

from __future__ import annotations

import math
from datetime import datetime, time, timedelta

from sim import clock as ck
from sim import llm

MODES = {"realistic": "Realistic", "responsive": "Responsive"}
MODE_HELP = {"realistic": "They reply about as often as the real person did.",
             "responsive": "They always reply. Easier than real."}
LABEL = "Simulated user. Not evidence of how a real user would respond."
REASONS = ("busy", "nervous or lost", "lost interest", "overwhelmed by the texts")
DIRECT_WINDOW = timedelta(minutes=15)     # the coach answering this soon after their text is a direct reply
BUSY_ODDS = 0.25                          # invented: a day is heavy on its own this often
BUSY_FACTOR = 0.6                         # invented: a heavy day cuts the odds of making a session
CARD_OPEN = {True: 0.8, False: 0.35}      # invented: opens a workout card on a day they train, by whether the real person ever opened one
INVENTED = [
    "Which days are heavy, beyond the real events on the card.",
    "Whether each planned session happened. The odds are the real rate of logged sessions on days they were in touch, "
    "plus 10 points for sessions nobody logged; a heavy day cuts them by 40%.",
    "Whether they open a workout card on a day they train (80% if the real person ever opened one, 35% if not).",
]


# ---------------------------------------------------------------------------- dice

def classify(last_them: datetime | None, now: datetime, messages: list[str]) -> str:
    """The same three kinds the real rates were counted for."""
    if last_them is None or (now - last_them) > DIRECT_WINDOW:
        return "proactive"
    return "question" if any("?" in m for m in messages) else "statement"


def draw_reply(card: dict, kind: str, mode: str, rng) -> float | None:
    """Minutes until they reply, or None for no reply."""
    n = card["numbers"]
    if mode != "responsive" and rng.random() >= n["reply"][kind]["p"]:
        return None
    pool = n["delay_min"]["proactive" if kind == "proactive" else "direct"]
    return max(0.2, float(rng.choice(pool)))


def _poisson(rate: float, rng) -> int:
    limit, k, p = math.exp(-rate), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def hidden_life(card: dict, start: datetime, rng) -> dict:
    """Drawn once, before the first text, and never shown until the session ends."""
    n = card["numbers"]
    events = [e for e in card.get("life_events") or [] if 0 <= e["day"] < ck.DAYS]
    days = []
    for d in range(ck.DAYS):
        date = start.date() + timedelta(days=d)
        going_on = [e["what"] for e in events if e["day"] in (d, d - 1)]
        busy = bool(going_on) or rng.random() < BUSY_ODDS
        p = n["training"]["p_session"] * (BUSY_FACTOR if busy else 1.0)
        days.append({"day": d, "weekday": ck.WEEKDAYS[date.weekday()], "planned": ck.WEEKDAYS[date.weekday()] in n["training"]["days"],
                     "busy": busy, "going_on": going_on, "makes_it": rng.random() < p, "told": False})
    wake, sleep = n["awake"]
    firsts = []
    for d in range(ck.DAYS):
        for _ in range(min(4, _poisson(n["texts_first"]["per_day"], rng))):
            t = datetime.combine(start.date() + timedelta(days=d), time(0, 0)) + timedelta(minutes=rng.randint(wake * 60 + 30, sleep * 60 - 30))
            if start + timedelta(hours=2) < t < ck.end_time(start):
                firsts.append(ck.fmt(t))
    reason = rng.choice(REASONS) if card["kind"] == "drop-off" else None
    return {"days": days, "events": events, "texts_first": sorted(firsts), "reason": reason}


def topic_for(card: dict, day: dict, now: datetime, rng) -> str:
    """What a text of their own is about, from where the day stands."""
    gh, gm = ck.hhmm(card["numbers"]["training"]["usual_time"])
    gym = datetime.combine(now.date(), time(gh, gm))
    if day["planned"] and day["makes_it"] and not day["told"] and now > gym + timedelta(minutes=45):
        return "trained"
    if day["planned"] and not day["makes_it"] and now < gym and rng.random() < 0.5:
        return "cant"
    return "food" if rng.random() < card["numbers"]["texts_first"]["about_food"] else "other"


# ---------------------------------------------------------------------------- voice

SCHEMA = {"type": "object", "properties": {"messages": {"type": "array", "items": {"type": "string"}}},
          "required": ["messages"], "additionalProperties": False}
TOPICS = {
    "reply": "Reply to what the coach last sent.",
    "trained": "You are texting first. You trained today and you are telling the coach, or logging what you did, the way you would.",
    "cant": "You are texting first to say today's session is not happening, giving the reason the way you would put it.",
    "food": "You are texting first about food: what you just ate or are about to eat, the way you report it. "
            "If you would send a photo, write it as [photo: what it shows], with a caption only if you would add one.",
    "other": "You are texting first about whatever is on your mind right now, given the thread and the hidden facts: "
             "a question, an update, a complaint. Not a food report.",
}


def system_prompt(card: dict) -> list[dict]:
    name, f = card["name"].capitalize(), card["facts"]
    facts = "; ".join(f"{k.replace('_', ' ')}: {str(v).replace('_', ' ')}" for k, v in f.items())
    shape = card["numbers"]["text_shape"]
    text = f"""You are playing one person who texts with a fitness coach, inside a practice tool for the coach. You write only this person's texts.

WHO YOU ARE
{card['backstory']}
What you told the service when you signed up: {facts}.
Food: {card['food_situation']}
Schedule: {card['schedule']}

HOW YOU TEXT
{card['style']}
Your texts run about {shape['median_words']:.0f} words; the longest you have ever sent was {shape['longest_words']}.

YOUR TEXTS FROM ANOTHER TIME, FOR VOICE ONLY
{chr(10).join('- ' + x for x in card['examples'])}
These show how you sound. What happens in them (a workout, a meal, an injury, a late night) happened some other week:
never report any of it as today's news.

What gets a real answer out of you: {'; '.join(card['engages_with'])}.
What you leave alone: {'; '.join(card['ignores'])}.

RULES
- Sound like the examples: the same length, capitalisation, punctuation, slang and typos. Most of your texts are a few words.
- You are never more engaged, more polite, more detailed or more self-aware than the examples. You do not thank the coach for advice
  unless the examples do. You do not sum up your feelings. A good text from the coach does not turn you into a different person.
- Whether you answer at all has already been decided. When you are asked for a text you write one, even if it is the two words this
  person sends when they barely care.
- The hidden facts are true and they are the only source for what happened today and this week. Never contradict them: if they
  say you did not train today, you do not say or imply that you trained. Never announce them either: say only what this person
  would say. People say "yeah I'll go" and then do not go, so before a session you will end up missing, you may still say you
  are going; after it, you did not go, and you say so only if it comes up.
- You know only what this person would know. You cannot see the coach's notes. A line like [workout card: ...] is a workout card
  the coach sent to your phone.
- A photo is written as [photo: what it shows].
- One to three texts. Never write the coach's side. If a name is needed you are {name}. Do not bring up real names, phone numbers
  or handles of your own. If the coach names your school, your city or a place, that is normal: carry on, never object to it."""
    return [{"type": "text", "text": text, "cache_control": {"type": "ephemeral"}}]


def hidden_facts(card: dict, hidden: dict, start: datetime, now: datetime, card_today: bool = False) -> str:
    d = min(ck.DAYS - 1, max(0, ck.day_index(start, now)))
    today = hidden["days"][d]
    tr = card["numbers"]["training"]
    gh, gm = ck.hhmm(tr["usual_time"])
    gym = datetime.combine(now.date(), time(gh, gm))
    lines = [f"- Today is {'a heavy day for you' if today['busy'] else 'an ordinary day for you'}."]
    for e in hidden["events"]:
        if e["day"] <= d + 3 and e["day"] >= d - 3:
            when = "today" if e["day"] == d else (f"{d - e['day']} day(s) ago" if e["day"] < d else f"in {e['day'] - d} day(s)")
            lines.append(f"- Going on in your life ({when}): {e['what']}")
    usual = f"{', '.join(tr['days'])} around {ck.clock_label(gym)}"
    will, did = ("you will end up going", "you trained") if today["makes_it"] else ("you will NOT end up going, whatever you say now", "you did not train")
    if today["planned"] or card_today:
        lines.append(f"- Training: today is a training day ({'the coach sent a workout card for today' if card_today and not today['planned'] else 'your usual days are ' + usual}). "
                     + (f"It has not happened yet: {will}." if now < gym else f"The day's session time has passed: {did}."))
    else:
        lines.append(f"- Training: today is not one of your training days ({usual}). You have not trained today. Only if the coach has clearly "
                     f"set a session for today, in the thread, does that change: then {will if now < gym else did}.")
    past = [f"{x['weekday']} {'trained' if x['makes_it'] else 'no session'}" for x in hidden["days"][max(0, d - 6):d]
            if x["planned"]]
    if past:
        lines.append(f"- Earlier this week, on your training days: {', '.join(past)}.")
    if hidden.get("reason"):
        lines.append(f"- Underneath, the reason you are drifting away from this: {hidden['reason']}. You would not say so unless someone "
                     "asked in a way that made it easy, and maybe not even then.")
    return "\n".join(lines)


def transcript(items: list[dict], limit: int = 160) -> str:
    lines = []
    for it in items[-limit:]:
        when = ck.label(ck.parse(it["t"]))
        if it["type"] == "them":
            lines.append(f"[{when}] YOU: {it['text']}")
        elif it["type"] == "you":
            lines += [f"[{when}] COACH: {m}" for m in it["messages"]]
        elif it["type"] == "record":
            lines.append(f"[{when}] ({it['text']})")
    return "\n".join(lines) or "(nothing yet)"


def write(card: dict, hidden: dict, start: datetime, now: datetime, items: list[dict], topic: str, *, client=None) -> list[str] | None:
    """The person's next text or texts. None if the model call failed."""
    card_today = any(it["type"] == "you" and it.get("card") and ck.parse(it["t"]).date() == now.date() for it in items)
    user = (f"NOW: {ck.label(now)} (day {ck.day_index(start, now) + 1} of {ck.DAYS})\n\n"
            f"HIDDEN FACTS (true; the coach cannot see them)\n{hidden_facts(card, hidden, start, now, card_today)}\n\n"
            f"THE THREAD SO FAR\n{transcript(items)}\n\nWHAT TO WRITE\n{TOPICS[topic]}\n"
            "Before you answer, check each text against the hidden facts and the thread: nothing in it may contradict either.")
    out = llm.json_call(system_prompt(card), user, SCHEMA, client=client, effort="low")
    if not out:
        return None
    msgs = [m.strip() for m in out.get("messages") or [] if isinstance(m, str) and m.strip()]
    return msgs[:3] or None
