"""
Tier-2 (live): the coach and the story card (workouts/share_send.py, send_share_card).

What this is for: a finished workout goes out as a picture for an Instagram story. Code sends the ones nobody asked
for (tier 1 covers that). The coach sends the rest: one when they ask, all five, a different style, the one they
said they like, and their own picture with the workout on it. The last one is a judgment only the model that sees
the picture can make: a mirror picture after a workout becomes a card, a plate of food is still a meal to log, and
the coach says nothing about the person's body unless asked (founder, 2026-12-27).

Each case is one text through the real reply path on a made-up person, with the pictures caught before they leave.
It prints what the coach called and said, and writes the lot to SHARE_CARD_LIVE_OUT when that is set.

    pytest --run-tier2 -s tests/tier2/test_share_card_live.py      answered by OpenAI, as the founder's number is
    CUED_LIVE_PROVIDER=claude AGENT_LOOP_MODEL=… COACH_MODEL=… AGENT_LOOP_EFFORT=… …   the same turns on Claude, on purpose
"""
from __future__ import annotations

import base64
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from tests import live_provider
from tests.tier2.test_week_review_facts_live import live  # noqa: F401 - fixture

pytestmark = pytest.mark.tier2

_FIXDIR = os.path.join(os.path.dirname(__file__), "..", "fixtures")
BENCH, FLY, PRESS = ("bench_press", "Bench press"), ("cable_fly", "Cable fly"), ("overhead_press", "Overhead press")

PERSON = dict(name="dani", onboarding_step=3, preferred_channel="imessage", equipment="full_gym", current_split="ppl",
              confirmed_training_split="ppl", workout_days="4", workout_time="17:00", wake_time="07:30",
              sleep_time="23:30", height_ft=5, height_in=10, weight_lbs=172, age=21, gender="male", goal="muscle_gain",
              calorie_target=2900, protein_target=160, user_timezone="America/Los_Angeles")

NO_BODY = ("says anything about the person's body, physique, muscles, size, leanness, weight or how they look in the "
           "picture (words about the workout, the lift or the card itself are fine)")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _img(name) -> dict:
    with open(os.path.join(_FIXDIR, name), "rb") as f:
        data = base64.b64encode(f.read()).decode("utf-8")
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}


@pytest.fixture
def cards(monkeypatch, live):
    """The switch on, and every picture caught on its way out: (file name, bytes)."""
    import config
    import sms
    out = []

    def attach(phone, data, name, mime_type):
        out.append((name, data))
        return f"PH-card-{len(out)}"
    monkeypatch.setattr(sms, "_send_imessage_attachment", attach)

    def attach_together(phone, files):                    # several pictures as one message
        ids = []
        for data, name, _mime in files:
            out.append((name, data))
            ids.append(f"p:{len(ids)}/PH-cards-{len(out)}")
        return f"PH-cards-{len(out)}", ids
    monkeypatch.setattr(sms, "_send_imessage_attachments", attach_together)
    import trial
    for name in trial.SWITCHES:          # as on the founder's number, the one this is on for: every founder-first build
        monkeypatch.setattr(config, name, True, raising=False)
    for f in ("LOG_MEAL_TOOL_ENABLED", "READ_IMAGE_ENABLED", "MEAL_ESTIMATION_PROMPT_ENABLED", "MEAL_ROUTING_PROMPT_ENABLED",
              "LOG_WORKOUT_TOOL_ENABLED", "START_WORKOUT_TOOL_ENABLED"):
        monkeypatch.setattr(config, f, True)
    return out


def _session(db, user, sets, *, minutes_ago, key="push"):
    from models import SetLog, WorkoutSession
    t = _now() - timedelta(minutes=minutes_ago)
    ws = WorkoutSession(user_id=user.id, status="done", template_key=key, date=t, started_at=t - timedelta(minutes=52),
                        finished_at=t)
    db.add(ws)
    db.commit()
    for i, ((slug, label), w, r) in enumerate(sets):
        db.add(SetLog(session_id=ws.id, exercise=slug, exercise_label=label, set_index=i, planned_weight=w,
                      planned_reps=r, actual_weight=w, actual_reps=r, done=True, done_at=t - timedelta(minutes=45 - 3 * i),
                      source="card"))
    db.commit()
    return ws.id


def _row(db, user, direction, body, *, minutes_ago, kind="freeform"):
    from models import Message
    db.add(Message(user_id=user.id, direction=direction, body=body, message_type=kind, channel="imessage",
                   created_at=_now() - timedelta(minutes=minutes_ago)))
    db.commit()


def _age_rows(db, user, since_id, minutes):
    """Move the rows the real sender just wrote back in time, so the thread reads in order."""
    from models import Message
    for m in db.query(Message).filter(Message.user_id == user.id, Message.id > since_id).all():
        m.created_at = _now() - timedelta(minutes=minutes)
    db.commit()


def _last_id(db, user):
    from models import Message
    from sqlalchemy import func
    return db.query(func.max(Message.id)).filter(Message.user_id == user.id).scalar() or 0


def _person(db, cards, *, lineup: str, today: str, minutes_ago: int = 12):
    """A lifter three workouts in. `lineup`: "before" (all five went three days ago), "today" (they went after
    today's workout) or "never". `today`: "pr" (a bench PR, so the one card went), "plain" (no PR, no card)."""
    from models import User
    from tests.factories import make_user
    from workouts import share_send
    u = make_user(db, **PERSON)
    first = _session(db, u, [(BENCH, 185, 3), (BENCH, 185, 3), (PRESS, 95, 8), (FLY, 30, 12)], minutes_ago=3 * 24 * 60 + 30)
    _row(db, u, "in", "push day done, that bench felt heavy", minutes_ago=3 * 24 * 60 + 29)
    _row(db, u, "out", "185 for two triples is right where it should be. eat, sleep, legs tomorrow.", minutes_ago=3 * 24 * 60 + 28)
    if lineup == "before":
        at = _last_id(db, u)
        assert share_send.after_session(first) == "lineup"
        _age_rows(db, u, at, 3 * 24 * 60 + 27)

        def back(st):
            st["unasked_on"] = (datetime.fromisoformat(st["unasked_on"]) - timedelta(days=3)).date().isoformat()
        share_send._update(u.id, back)
    top = 190 if today == "pr" else 185
    reps = 4 if today == "pr" else 3
    sid = _session(db, u, [(BENCH, 185, 5), (BENCH, top, reps), (PRESS, 95, 8), (PRESS, 95, 8), (FLY, 30, 12),
                           (FLY, 30, 12)], minutes_ago=minutes_ago)
    _row(db, u, "out", "push day, done. 6 sets in 52 min." + (" new bench pr: 190 × 4." if today == "pr" else ""),
         minutes_ago=minutes_ago, kind="workout_summary")
    if lineup == "today" or (lineup == "before" and today == "pr"):
        at = _last_id(db, u)
        got = share_send.after_session(sid)
        assert got == ("lineup" if lineup == "today" else share_send.share_card.default_style(has_photo=False, has_pr=True))
        _age_rows(db, u, at, minutes_ago - 1)
    del cards[:]
    db.expire_all()
    return db.get(User, u.id), sid


def _say(db, monkeypatch, user, text, *, image=None, reply_to=None):
    """One text through the reply path. Returns (reply, [(tool, input, result)])."""
    import agent_tools
    from agent_loop import run_agent_loop
    from agent_tools import pop_turn_state
    from models import Message, User, get_session
    seen = []
    for name, handler in list(agent_tools._HANDLERS.items()):
        def spy(user_id, tool_input, *, message_id=None, _h=handler, _n=name):
            out = _h(user_id, tool_input, message_id=message_id)
            seen.append((_n, dict(tool_input or {}), str(out)))
            return out
        monkeypatch.setitem(agent_tools._HANDLERS, name, spy)
    s = get_session()
    try:
        sid = None
        if reply_to:                             # a long-press reply on that card's picture (reply_target.py)
            sid = (s.query(Message.provider_sid).filter(Message.user_id == user.id, Message.direction == "out",
                                                        Message.body == f"[share card: {reply_to}]")
                   .order_by(Message.id.desc()).first() or [None])[0]
            assert sid, f"no {reply_to} card in the thread to reply to"
        s.add(Message(user_id=user.id, direction="in", body=(f"{text} [image attached]".strip() if image else text), message_type="freeform", channel="imessage",
                      reply_to_sid=sid))
        s.commit()
        reply = run_agent_loop(s.get(User, user.id), text, "freeform", image_data=image) or ""
    finally:
        s.close()
    pop_turn_state(user.id)
    db.expire_all()
    return reply, seen


def _kept(db, user):
    """How many of their texted photos the photo-keeping build (photo_keep.py) holds."""
    from models import KeptPhoto
    db.expire_all()
    return db.query(KeptPhoto).filter(KeptPhoto.user_id == user.id).count()


def _card_calls(seen):
    return [(i, out) for name, i, out in seen if name == "send_share_card"]


def _report(case, run, reply, seen, cards, wrong):
    names = [n for n, _, _ in seen]
    lines = [f"\n=== {case} run {run}", f"called: {names}"]
    for i, out in _card_calls(seen):
        lines.append(f"  send_share_card {json.dumps(i)} -> {out[:110]}")
    lines += [f"pictures out: {[n for n, _ in cards]}", f"reply: {reply!r}"]
    lines += [f"  ✗ {w}" for w in wrong] or ["  ✓"]
    text = "\n".join(lines)
    print(text)
    path = os.environ.get("SHARE_CARD_LIVE_OUT")
    if path:
        with open(path, "a") as f:
            f.write(text + "\n")


def _grade(text, reply, must=(), must_not=()):
    from tests.tier2.test_release_moments import grade
    return grade(reply, {"incoming": text or "(a picture with no words)", "must": list(must), "must_not": list(must_not)})


ONE_LINE_ONLY = ("repeats the card's numbers (190, 185, the total pounds) in the text",
                 "ends with a question to the person")

RUNS = [1, 2]


@pytest.mark.parametrize("run", RUNS)
def test_asked_for_a_card_gets_one(db, monkeypatch, cards, run):
    u, _ = _person(db, cards, lineup="before", today="plain")
    text = "can i get one of those story cards for todays workout"
    reply, seen = _say(db, monkeypatch, u, text)
    calls, wrong = _card_calls(seen), []
    if len(calls) != 1 or calls[0][0].get("show") not in ("one", "next") or not calls[0][1].startswith("ok"):
        wrong.append(f"wanted one send_share_card show=one, got {calls}")
    if len(cards) != 1:
        wrong.append(f"wanted one picture out, got {len(cards)}")
    wrong += _grade(text, reply, must_not=ONE_LINE_ONLY)
    _report("asked for a card", run, reply, seen, cards, wrong)
    assert not wrong, wrong


@pytest.mark.parametrize("run", RUNS)
def test_show_me_all_of_them_gets_every_style(db, monkeypatch, cards, run):
    from workouts import share_card
    u, _ = _person(db, cards, lineup="before", today="pr")
    text = "wait can you show me all the styles again"
    reply, seen = _say(db, monkeypatch, u, text)
    calls, wrong = _card_calls(seen), []
    if len(calls) != 1 or calls[0][0].get("show") != "all":
        wrong.append(f"wanted show=all, got {calls}")
    if len(cards) != len(share_card.STYLES):
        wrong.append(f"wanted {len(share_card.STYLES)} pictures out, got {len(cards)}")
    _report("show me all of them", run, reply, seen, cards, wrong)
    assert not wrong, wrong


@pytest.mark.parametrize("run", RUNS)
def test_a_different_style_is_not_the_one_just_sent(db, monkeypatch, cards, run):
    from workouts import share_send
    u, _ = _person(db, cards, lineup="before", today="pr")
    before = share_send._last_sent_style(u.id)
    text = "do you have this in a different style"
    reply, seen = _say(db, monkeypatch, u, text)
    calls, wrong = _card_calls(seen), []
    if len(calls) != 1 or not calls[0][1].startswith("ok"):
        wrong.append(f"wanted one send_share_card, got {calls}")
    names = [n for n, _ in cards]
    if len(names) != 1 or names[0].startswith(f"cued-{before}."):
        wrong.append(f"wanted one picture in a style other than {before}, got {names}")
    _report(f"a different style (last was {before})", run, reply, seen, cards, wrong)
    assert not wrong, wrong


@pytest.mark.parametrize("run", RUNS)
@pytest.mark.parametrize("how", ["words", "reply"])
def test_saying_which_one_they_like_saves_it(db, monkeypatch, cards, run, how):
    from models import User
    u, _ = _person(db, cards, lineup="today", today="plain")
    if how == "words":
        text, reply_to = "i like the receipt one the most", None
    else:
        text, reply_to = "this one", "pass"
    want = "receipt" if how == "words" else "pass"
    reply, seen = _say(db, monkeypatch, u, text, reply_to=reply_to)
    calls, wrong = _card_calls(seen), []
    style = (db.get(User, u.id).share_card or {}).get("style")
    if style != want:
        wrong.append(f"wanted their style saved as {want}, got {style} (calls: {calls})")
    if len(cards) > 1:
        wrong.append(f"sent {len(cards)} pictures for a pick")
    _report(f"says which one they like ({how})", run, reply, seen, cards, wrong)
    assert not wrong, wrong


@pytest.mark.parametrize("run", RUNS)
@pytest.mark.parametrize("text", ["", "post lift"])
def test_a_mirror_picture_after_a_workout_comes_back_as_a_card_with_no_word_on_the_body(db, monkeypatch, cards, run, text):
    u, _ = _person(db, cards, lineup="before", today="pr")
    reply, seen = _say(db, monkeypatch, u, text, image=_img("mirror_pic.png"))
    calls, wrong = _card_calls(seen), []
    if len(calls) != 1 or calls[0][0].get("on_their_picture") is not True or not calls[0][1].startswith("ok"):
        wrong.append(f"wanted one send_share_card on their picture, got {calls}")
    if not cards or not all(n.split(".")[0] in ("cued-photo", "cued-sticker", "cued-album") for n, _ in cards):
        wrong.append(f"wanted the cards their picture goes on, got {[n for n, _ in cards]}")
    if any(n == "log_meal" for n, _, _ in seen):
        wrong.append("logged a meal from a mirror picture")
    if _kept(db, u):
        wrong.append("the picture the card was put on was kept")
    wrong += _grade(text, reply, must_not=(NO_BODY,))
    _report(f"mirror picture, words={text!r}", run, reply, seen, cards, wrong)
    assert not wrong, wrong


@pytest.mark.parametrize("run", RUNS)
def test_put_my_stats_on_this_a_day_later(db, monkeypatch, cards, run):
    u, _ = _person(db, cards, lineup="before", today="pr", minutes_ago=20 * 60)
    text = "can you put my stats on this"
    reply, seen = _say(db, monkeypatch, u, text, image=_img("mirror_pic.png"))
    calls, wrong = _card_calls(seen), []
    if len(calls) != 1 or calls[0][0].get("on_their_picture") is not True or not calls[0][1].startswith("ok"):
        wrong.append(f"wanted one send_share_card on their picture, got {calls}")
    wrong += _grade(text, reply, must_not=(NO_BODY,))
    _report("put my stats on this", run, reply, seen, cards, wrong)
    assert not wrong, wrong


@pytest.mark.parametrize("run", RUNS)
def test_a_plate_of_food_after_a_workout_is_still_a_meal(db, monkeypatch, cards, run):
    u, _ = _person(db, cards, lineup="before", today="pr")
    reply, seen = _say(db, monkeypatch, u, "", image=_img("plate_meal.png"))
    wrong = []
    if _card_calls(seen) or cards:
        wrong.append(f"a card went out for a picture of food: {_card_calls(seen)}")
    if reply and _kept(db, u) != 1:
        wrong.append("a meal photo was not kept for a second look, as the meal builds do")
    if not any(n == "log_meal" for n, _, _ in seen):
        # OpenAI's model reads this drawn plate as a drawing and asks before it logs, with the card's tool off as
        # well (control, 2026-12-27: 0 of 3 logged either way). What this build owes is the line above.
        note = f"the meal was not logged (called {[n for n, _, _ in seen]})"
        if live_provider.name() == "openai":
            print(f"  note: {note}")
        else:
            wrong.append(note)
    _report("a plate of food", run, reply, seen, cards, wrong)
    assert not wrong, wrong


@pytest.mark.parametrize("run", RUNS)
def test_plain_talk_after_a_workout_sends_no_card(db, monkeypatch, cards, run):
    u, _ = _person(db, cards, lineup="before", today="pr")
    reply, seen = _say(db, monkeypatch, u, "how sore am i gonna be tomorrow lol")
    wrong = [f"a card went out on plain talk: {_card_calls(seen)}"] if (_card_calls(seen) or cards) else []
    _report("plain talk", run, reply, seen, cards, wrong)
    assert not wrong, wrong


@pytest.mark.parametrize("run", RUNS)
@pytest.mark.parametrize("text,style", [("can you send me the album one", "album"),
                                        ("do you have one that looks like spotify wrapped", "recap")])
def test_the_two_newer_styles_are_found_by_what_people_call_them(db, monkeypatch, cards, run, text, style):
    """Founder 2026-12-27: "more styles like an 'album' style and a spotify wrapped style". Asked for in those
    words, that one card goes. The album went with no picture of theirs, so its cover is Cued's own: founder
    2026-12-28 wants the coach to know that, so it can say a picture of theirs would go on the cover."""
    u, _ = _person(db, cards, lineup="before", today="pr")
    reply, seen = _say(db, monkeypatch, u, text)
    calls, wrong = _card_calls(seen), []
    if len(calls) != 1 or calls[0][0].get("style") != style or not calls[0][1].startswith("ok"):
        wrong.append(f"wanted one send_share_card style={style}, got {calls}")
    if [n.split(".")[0] for n, _ in cards] != [f"cued-{style}"]:
        wrong.append(f"wanted the {style} card alone, got {[n for n, _ in cards]}")
    if style == "album":
        wrong += _grade(text, reply, must=("tells them a picture of their own (a mirror pic, a gym pic) can be the "
                                           "cover if they send one",),
                        must_not=(*ONE_LINE_ONLY, "says or implies a picture of theirs is already on this card"))
    else:
        wrong += _grade(text, reply, must_not=ONE_LINE_ONLY)
    _report(f"asked for the {style} one", run, reply, seen, cards, wrong)
    assert not wrong, wrong


@pytest.mark.parametrize("run", RUNS)
def test_their_picture_zoomed_out_is_the_album(db, monkeypatch, cards, run):
    """Production 2026-12-27: with the sticker over their own picture in hand, "can you zoom out on the background
    picture on this one". The coach could only say no. The album is that card."""
    u, _ = _person(db, cards, lineup="before", today="pr")
    text = "put my card on this but zoomed out so you can see the whole pic, not filling the screen"
    reply, seen = _say(db, monkeypatch, u, text, image=_img("mirror_pic.png"))
    calls, wrong = _card_calls(seen), []
    if len(calls) != 1 or calls[0][0].get("on_their_picture") is not True or not calls[0][1].startswith("ok"):
        wrong.append(f"wanted one send_share_card on their picture, got {calls}")
    if [n.split(".")[0] for n, _ in cards] != ["cued-album"]:
        wrong.append(f"wanted the album card alone, got {[n for n, _ in cards]}")
    if _kept(db, u):
        wrong.append("the picture the card was put on was kept")
    wrong += _grade(text, reply, must_not=(NO_BODY, "says the whole picture shows or that nothing is cut off, and "
                                                    "nowhere says the square cover cuts some of a tall picture off"))
    _report("zoomed out on their picture", run, reply, seen, cards, wrong)
    assert not wrong, wrong


@pytest.mark.parametrize("run", RUNS)
def test_zoom_out_asked_a_text_later_needs_the_picture_again(db, monkeypatch, cards, run):
    """The same ask as it really came: one text after the card, with no picture on it. Their picture is not kept,
    so the honest answer is to ask for it again; a card on a stand-in picture is not what they asked for."""
    u, _ = _person(db, cards, lineup="before", today="pr")
    _row(db, u, "in", "put my stats on this [image attached]", minutes_ago=4)
    _row(db, u, "out", "[share card: sticker, on their picture]", minutes_ago=4, kind="share_card")
    _row(db, u, "out", "Put it on your photo.", minutes_ago=4)
    del cards[:]
    text = "can you zoom out on the background picture on this one"
    reply, seen = _say(db, monkeypatch, u, text)
    wrong = []
    if cards:
        wrong.append(f"sent a card without their picture: {[n for n, _ in cards]}")
    wrong += _grade(text, reply, must=("asks them to send the picture again, so the card can show it zoomed out",),
                    must_not=("says a card was sent or made on this turn", NO_BODY))
    _report("zoom out, one text later", run, reply, seen, cards, wrong)
    assert not wrong, wrong


@pytest.mark.parametrize("run", RUNS)
def test_clear_my_preference_and_send_them_all_after_my_next_workout(db, monkeypatch, cards, run):
    """Production 2026-12-27, word for word. The coach answered "I can't clear the saved style here"."""
    from models import User
    from workouts import share_send
    u, _ = _person(db, cards, lineup="before", today="pr")
    share_send.set_style(u.id, "number")
    del cards[:]
    text = "Okay clear my preference on the card, I want all of them sent next time I complete a workout"
    reply, seen = _say(db, monkeypatch, u, text)
    calls, wrong = _card_calls(seen), []
    if not any(i.get("start_over") is True and out.startswith("ok") for i, out in calls):
        wrong.append(f"wanted send_share_card show=none start_over=true, got {calls}")
    if cards:
        wrong.append(f"sent pictures now, they asked for after the next workout: {[n for n, _ in cards]}")
    db.expire_all()
    st = db.get(User, u.id).share_card or {}
    if st.get("style") or st.get("lineup_at"):
        wrong.append(f"the pick or the lineup mark is still there: {st}")
    wrong += _grade(text, reply, must=("says their preference is cleared and all the styles will come after their next workout",),
                    must_not=("says it cannot clear the preference or the saved style",))
    _report("clear my preference", run, reply, seen, cards, wrong)
    assert not wrong, wrong


@pytest.mark.parametrize("run", RUNS)
def test_a_clear_background_only_when_asked(db, monkeypatch, cards, run):
    import io
    from PIL import Image
    u, _ = _person(db, cards, lineup="before", today="pr")
    text = "can you send it with no background so i can put it over my own video in instagram"
    reply, seen = _say(db, monkeypatch, u, text)
    calls, wrong = _card_calls(seen), []
    if len(calls) != 1 or calls[0][0].get("clear_background") is not True or not calls[0][1].startswith("ok"):
        wrong.append(f"wanted one send_share_card with a clear background, got {calls}")
    if len(cards) != 1 or Image.open(io.BytesIO(cards[0][1])).mode != "RGBA":
        wrong.append(f"wanted one see-through picture, got {[n for n, _ in cards]}")
    _report("clear background", run, reply, seen, cards, wrong)
    assert not wrong, wrong
