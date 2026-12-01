"""Persona cards: a simulated user built from one real adult's thread.

    python -m sim.persona_cards            # build the five cards into the git-ignored sim/personas/

A card has two halves. The numbers (how often they replied, how fast, when they are awake,
what they logged) are counted by code from the real thread and are what the simulation's
dice use. The voice (style, example texts, what they engage with, the events of their weeks)
is written by a model from the thread, then scrubbed of names, handles, numbers, home towns
and schools. Each persona has a pseudonym. Sources must be 18 or over on file.
"""

from __future__ import annotations

import argparse
import re
import statistics as st
from datetime import timedelta

from sim import deidentify as dz
from sim import llm
from sim import timeline as tl
from sim.decision_points import tags_of

# pseudonym -> (source thread, kind). Proposed to Edwin on 2026-11-30; swap here to change the set.
PERSONAS = {
    "riley": ("u42", "engaged"),
    "jordan": ("u77", "engaged"),
    "casey": ("u56", "engaged"),
    "morgan": ("u88", "drop-off"),
    "avery": ("u89", "drop-off"),
}
PROACTIVE = {"heartbeat", "reminder", "reminder_checkin", "gym_beat", "onboarding_nudge", "setup_step", "human", "task"}
# Pooled over the nine adult threads (replies within two hours), used to steady small samples.
POOLED = {"question": (71, 82), "statement": (241, 278), "proactive": (50, 369)}
PRIOR_WEIGHT = {"question": 5, "statement": 5, "proactive": 10}
REPLY_WINDOW_MIN = 120            # a text this long after the coach's is a reply; later, it is them texting first
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
SPREAD = {1: ["sat"], 2: ["tue", "sat"], 3: ["mon", "wed", "fri"], 4: ["mon", "tue", "thu", "fri"],
          5: ["mon", "tue", "wed", "thu", "fri"], 6: ["mon", "tue", "wed", "thu", "fri", "sat"], 7: DAYS}
UNLOGGED_BUMP = 0.10              # invented: sessions that happened and were never logged. No data can show it.


def personas_dir(data=None):
    return tl.data_dir(data) / "personas"


def load(name: str, data=None) -> dict:
    if name not in PERSONAS:
        raise KeyError(name)
    card = tl.load_json(personas_dir(data) / f"{name}.json")
    if card is None:
        raise KeyError(name)
    return card


def available(data=None) -> list[dict]:
    out = []
    for name, (_, kind) in PERSONAS.items():
        card = tl.load_json(personas_dir(data) / f"{name}.json")
        if card:
            out.append({"name": name, "kind": kind, "blurb": card.get("blurb", "")})
    return out


# ---------------------------------------------------------------------------- the numbers

def _turns(ev: list[dict]) -> list[dict]:
    """Texts grouped into turns: one side's texts within ten minutes of each other. Tapbacks and
    water stickers are left out; nobody answers those."""
    out, cur = [], None
    for e in ev:
        if e["kind"] not in tl.MESSAGE_KINDS or e.get("sender") in ("tapback", "water"):
            continue
        side, t = ("in" if e["kind"] == "inbound" else "out"), tl.parse_t(e["t"])
        if cur and cur["side"] == side and (t - cur["last"]) <= timedelta(minutes=10):
            cur["last"] = t
            cur["msgs"].append(e)
        else:
            cur = {"side": side, "first": t, "last": t, "msgs": [e]}
            out.append(cur)
    return out


def smoothed(kind: str, k: int, n: int) -> float:
    """The real rate pulled toward the adult average, more when the sample is small."""
    pk, pn = POOLED[kind]
    m = PRIOR_WEIGHT[kind]
    return round((k + m * pk / pn) / (n + m), 3)


def behaviour(thread: dict) -> dict:
    """Everything the dice need, counted from the real thread."""
    ev, user = tl.events(thread), thread.get("user") or {}
    turns = _turns(ev)
    ins = [x for x in turns if x["side"] == "in"]
    signup, end = tl.parse_t(user["signup_at"]), tl.parse_t(thread["exported_at"])
    counts = {"question": [0, 0], "statement": [0, 0], "proactive": [0, 0]}
    delays = {"direct": [], "proactive": []}
    for i, o in enumerate(turns):
        if o["side"] != "out":
            continue
        senders = {m.get("sender") for m in o["msgs"]}
        prev = turns[i - 1] if i and turns[i - 1]["side"] == "in" else None
        direct = prev is not None and (o["first"] - prev["last"]) <= timedelta(minutes=15) and not (senders <= PROACTIVE)
        kind = "proactive" if not direct else ("question" if any("?" in (m.get("text") or "") for m in o["msgs"]) else "statement")
        nxt = turns[i + 1] if i + 1 < len(turns) and turns[i + 1]["side"] == "in" else None
        mins = (nxt["first"] - o["last"]).total_seconds() / 60 if nxt else None
        counts[kind][1] += 1
        if mins is not None and mins <= REPLY_WINDOW_MIN:
            counts[kind][0] += 1
            delays["proactive" if kind == "proactive" else "direct"].append(round(mins, 1))
    # Texting first: a turn of theirs with nothing from either side in the two hours before it.
    # Counted over their busiest 14 days, because the practice session is 14 days of them being around.
    first = ins[0]["first"] if ins else signup
    day_of = lambda t: (t - first).days                                         # noqa: E731
    starts = [x for i, x in enumerate(turns)
              if x["side"] == "in" and i and (x["first"] - turns[i - 1]["last"]) > timedelta(minutes=REPLY_WINDOW_MIN)]
    last_day = max((day_of(x["first"]) for x in ins), default=0)
    w0 = max(range(0, max(1, last_day - 12)), key=lambda w: (sum(1 for x in ins if w <= day_of(x["first"]) < w + 14), -w))
    in_window = [x for x in starts if w0 <= day_of(x["first"]) < w0 + 14]
    food = sum(1 for x in starts if "food" in tags_of(" ".join(m.get("text") or "" for m in x["msgs"])))
    texts = [e.get("text") or "" for e in ev if e["kind"] == "inbound"]
    hours = sorted((h if h >= 5 else h + 24) for h in (tl.to_local(thread, e["t"]).hour for e in ev if e["kind"] == "inbound"))
    setup = user.get("setup") or {}

    def hh(s):
        try:
            return int(str(s).split(":")[0])
        except (TypeError, ValueError):
            return None

    wake, sleep = hh(setup.get("wake_time")), hh(setup.get("sleep_time"))
    awake_from = "their setup answers"
    if wake is None or sleep is None:
        wake = min(hours[len(hours) // 20], 23) if hours else 9
        sleep = (hours[-1 - len(hours) // 20] + 1) if hours else 24
        awake_from = "the hours they texted"
    if sleep <= wake:
        sleep += 24
    named = [d for d in (user.get("training_days") or []) if d in DAYS]
    per_week = len(named) or next((int(x) for x in [str(setup.get("workout_days") or "")] if x.isdigit() and 1 <= int(x) <= 7), 3)
    days = named or SPREAD[per_week]
    trained = len({tl.to_local(thread, e["t"]).date() for e in ev
                   if e["kind"] == "workout_logged" or (e["kind"] == "session_end" and e.get("status") == "done")})
    days_texted = len({tl.to_local(thread, e["t"]).date() for e in ev if e["kind"] == "inbound"})
    # Sessions can only be logged while they are in touch, so the rate is per planned day on the days they texted.
    logged_rate = min(0.6, (trained + 0.5) / (max(1, days_texted) * per_week / 7 + 5))
    words = [len(t.split()) for t in texts] or [0]
    return {
        "reply": {k: {"real": f"{c[0]} of {c[1]}", "p": smoothed(k, c[0], c[1])} for k, c in counts.items()},
        "delay_min": {"direct": delays["direct"] or [0.5, 1, 2], "proactive": delays["proactive"] or [5, 20, 45, 90]},
        "texts_first": {"real": f"{len(in_window)} times in their busiest 14 days ({len(starts)} over the whole thread)",
                        "per_day": round(len(in_window) / 14, 3), "about_food": round(food / len(starts), 2) if starts else 0.0},
        "window_start_day": w0,
        "awake": [wake, sleep], "awake_from": awake_from,
        "text_shape": {"median_words": st.median(words), "longest_words": max(words),
                       "starts_lowercase": round(sum(1 for t in texts if t[:1].islower()) / max(1, len(texts)), 2),
                       "uses_emoji": round(sum(1 for t in texts if re.search(r"[\U0001F300-\U0001FAFF☀-➿]", t)) / max(1, len(texts)), 2)},
        "real": {"texts": len(texts), "days_texted": days_texted, "last_text_day": last_day, "training_days_logged": trained,
                 "meals_logged": sum(1 for e in ev if e["kind"] == "meal"), "weigh_ins": sum(1 for e in ev if e["kind"] == "weigh_in"),
                 "opened_a_card": any((e["kind"] == "activity" and e.get("signal") == "card_open") or e["kind"] == "session_start" for e in ev)},
        "training": {"days": days, "days_from": "what they said" if named else f"assumed from '{per_week} a week'",
                     "usual_time": setup.get("workout_time") or user.get("usual_gym_time") or "18:00",
                     "p_logged": round(logged_rate, 3), "p_session": round(min(0.75, logged_rate + UNLOGGED_BUMP), 3)},
        "connected": sorted({e.get("source") for e in ev if e["kind"] == "event_logged" and e.get("source") in ("gcal", "bcourses", "canvas")}),
        "first_text_local": tl.to_local(thread, ins[0]["first"]).strftime("%Y-%m-%dT%H:%M") if ins else None,
    }


# ---------------------------------------------------------------------------- the voice

SCHEMA = {
    "type": "object",
    "properties": {
        "style": {"type": "string"},
        "examples": {"type": "array", "items": {"type": "string"}},
        "opening_text": {"type": "string"},
        "engages_with": {"type": "array", "items": {"type": "string"}},
        "ignores": {"type": "array", "items": {"type": "string"}},
        "food_situation": {"type": "string"},
        "schedule": {"type": "string"},
        "backstory": {"type": "string"},
        "life_events": {"type": "array", "items": {
            "type": "object",
            "properties": {"day": {"type": "integer"}, "what": {"type": "string"}, "on_calendar": {"type": "boolean"}},
            "required": ["day", "what", "on_calendar"], "additionalProperties": False}},
    },
    "required": ["style", "examples", "opening_text", "engages_with", "ignores", "food_situation", "schedule", "backstory", "life_events"],
    "additionalProperties": False,
}
SYSTEM = """You are preparing a character sheet so a model can play one real person in a coaching practice tool.
Below is that person's text thread with a fitness coaching service. They appear as USER. Day 0 is the day of their first text.

Write the sheet from the thread only. Do not invent traits it does not show.

- style: four to six sentences on how they text: length, capitalisation, punctuation, slang, typos, emoji, how they say yes and no,
  how they sound when annoyed or unsure.
- examples: 25 of their real texts, copied as written, chosen to cover their range (one-word replies, their longest, a refusal,
  a question, a food report, an excuse, pushback if any). Fewer if they sent fewer. Remove anything that identifies a person or
  place: write "my friend", "my class", "my city" in its place. A photo they sent is "[photo: what it showed, if the thread makes
  that clear]".
- opening_text: the first thing they texted, as written.
- engages_with: what gets a real answer out of them. ignores: what they leave unanswered. Short phrases, three to six each.
- food_situation: where their food comes from and how they talk about it. schedule: classes, work, sleep, when they train.
- backstory: three sentences on who this is as a trainee: goal, history, what gets in the way. Call them "they".
- life_events: things that happened in their weeks that a coach would care about (sick, an injury, an exam week, a trip, a deadline),
  each with the day number it started and whether it would be on a connected calendar. At most ten. None is a fine answer.

Never include a real name, username, phone number, email, street, home town, school or employer name."""


def _transcript(thread: dict, name: str | None) -> str:
    first = next((tl.parse_t(e["t"]) for e in tl.events(thread) if e["kind"] == "inbound"), None)
    lines = []
    for e in tl.events(thread):
        if e["kind"] not in tl.MESSAGE_KINDS or e.get("sender") in ("tapback", "water") or first is None:
            continue
        t = tl.parse_t(e["t"])
        who = "USER" if e["kind"] == "inbound" else "COACH"
        body = (e.get("text") or "").replace("\n", " / ")
        lines.append(f"day {(t - first).days} {tl.to_local(thread, e['t']).strftime('%a %H:%M')} {who}: {body if who == 'USER' else body[:220]}")
    text, _ = dz.patterns("\n".join(lines), [name or ""], "USER")
    return text.replace("[USER]", "USER")


def _facts(thread: dict) -> dict:
    """The sign-up answers a coach has on hand. Adults only; the exact age is not carried over."""
    user = thread.get("user") or {}
    form, setup = user.get("form") or {}, user.get("setup") or {}
    age = form.get("age")
    if not isinstance(age, (int, float)) or age < 18:
        raise ValueError(f"{thread['thread_id']}: personas are built from adults only (age on file: {age})")
    keep = {"age": "18 to 22" if age <= 22 else ("23 to 29" if age <= 29 else "30 or over"), "gender": form.get("gender"),
            "goal": form.get("goal"), "experience": form.get("experience"), "equipment": form.get("equipment"),
            "hard_part": form.get("biggest_obstacle"), "diet": form.get("diet"), "allergies": form.get("restrictions"),
            "does": "student" if "student" in (form.get("occupation") or "").lower() else ("working" if form.get("occupation") else None),
            "height": f"{setup['height_ft']}'{setup.get('height_in') or 0}\"" if setup.get("height_ft") else None,
            "weight_lb": setup.get("weight_lbs"), "injuries": setup.get("injuries"), "cooking": setup.get("cooking_situation"),
            "texts_on": user.get("channel")}
    return {k: v for k, v in keep.items() if v not in (None, "")}


def _strings(obj):
    """Every string in the voice half, with a setter, so each is scrubbed on its own."""
    for key, val in obj.items():
        if isinstance(val, str):
            yield val, (lambda v, k=key: obj.__setitem__(k, v))
        elif isinstance(val, list):
            for i, item in enumerate(val):
                if isinstance(item, str):
                    yield item, (lambda v, lst=val, j=i: lst.__setitem__(j, v))
                elif isinstance(item, dict) and isinstance(item.get("what"), str):
                    yield item["what"], (lambda v, d=item: d.__setitem__("what", v))


def scrub(voice: dict, pseudonym: str, real_names: list[str], *, client=None, rounds: int = 3) -> dict:
    """Patterns first (links, emails, phones, handles, the user's own name), then model passes that
    list any other name, town, school or workplace, until a pass comes back empty."""
    for text, put in list(_strings(voice)):
        put(dz.patterns(text, real_names, pseudonym)[0].replace(f"[{pseudonym}]", pseudonym))
    numbering: dict[str, str] = {}
    left = None
    for _ in range(rounds):
        items = dz.find_identifiers("\n".join(t for t, _ in _strings(voice)), client=client)
        if items is None:
            raise RuntimeError("the scrub pass failed; no card written")
        items = [i for i in items if i["text"].lower() != pseudonym.lower()]
        left = len(items)
        if not items:
            break
        for text, put in list(_strings(voice)):
            put(dz.apply_items(text, items, numbering)[0])
    joined = "\n".join(t for t, _ in _strings(voice))
    return {"replaced": len(numbering), "left_after_last_pass": left,
            "user_name_left": [n for n in real_names if n and re.search(rf"\b{re.escape(n)}\b", joined, re.I)]}


def build_card(name: str, data=None, client=None) -> dict:
    tid, kind = PERSONAS[name]
    thread = tl.load_thread(tid, data)
    facts = _facts(thread)                              # raises for a minor or a missing age
    real = [n for n in {(thread.get("user") or {}).get("name"), ((thread.get("user") or {}).get("form") or {}).get("name")} if n]
    real += [part for n in list(real) for part in n.split() if len(part) >= 3]
    pseudonym = name.capitalize()
    numbers = behaviour(thread)
    voice = llm.json_call(SYSTEM, _transcript(thread, real[0] if real else None), SCHEMA, client=client, effort="medium", stream=client is None)
    if voice is None:
        raise RuntimeError(f"{name}: the model pass failed; no card written")
    report = scrub(voice, pseudonym, real, client=client)
    for e in voice["life_events"]:                      # practice day 0 is the start of their busiest 14 days
        e["real_day"], e["day"] = e["day"], e["day"] - numbers["window_start_day"]
    for key in ("injuries", "cooking", "allergies"):
        if isinstance(facts.get(key), str):
            facts[key] = dz.patterns(facts[key], real, pseudonym)[0]
    goal = (facts.get("goal") or "").split(",")[0].replace("_", " ")
    card = {"name": name, "kind": kind, "source": tid, "facts": facts, "numbers": numbers, **voice,
            "blurb": ", ".join(x for x in [{"none": "never lifted"}.get(facts.get("experience"), facts.get("experience")), goal,
                                           "went quiet early" if kind == "drop-off" else "stayed"] if x),
            "scrubbed": report}
    tl.save_json(personas_dir(data) / f"{name}.json", card)
    return card


def summary(card: dict) -> str:
    n = card["numbers"]
    r = n["reply"]
    return (f"{card['name']} ({card['kind']}, from {card['source']}): replied to a question {r['question']['real']} (dice use {r['question']['p']}), "
            f"a statement {r['statement']['real']} ({r['statement']['p']}), a nudge {r['proactive']['real']} ({r['proactive']['p']}); "
            f"texted first {n['texts_first']['real']} ({n['texts_first']['per_day']}/day, {n['texts_first']['about_food']} about food); "
            f"awake {n['awake']} from {n['awake_from']}; trains {','.join(n['training']['days'])} at {n['training']['usual_time']} ({n['training']['days_from']}), "
            f"session odds {n['training']['p_session']} (logged {n['training']['p_logged']}); connected {n['connected'] or 'nothing'}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build persona cards from adult threads.")
    ap.add_argument("--data", default=None)
    ap.add_argument("--only", default=None, help="one pseudonym")
    ap.add_argument("--numbers", action="store_true", help="print the counted numbers only; no model call, nothing written")
    args = ap.parse_args(argv)
    names = [args.only] if args.only else list(PERSONAS)
    if args.numbers:
        for name in names:
            thread = tl.load_thread(PERSONAS[name][0], args.data)
            _facts(thread)
            print(summary({"name": name, "kind": PERSONAS[name][1], "source": PERSONAS[name][0], "numbers": behaviour(thread)}), flush=True)
        return 0
    if not llm.available():
        print("no API key")
        return 2
    for name in names:
        c = build_card(name, args.data)
        in_window = sum(1 for e in c["life_events"] if 0 <= e["day"] < 14)
        print(summary(c) + f"; {len(c['examples'])} example texts; {len(c['life_events'])} life events ({in_window} in the first 14 days); "
              f"scrub {c['scrubbed']}", flush=True)
    print(f"about ${llm.cost_usd():.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
