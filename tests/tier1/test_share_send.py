"""The share card, sent (workouts/share_send.py): when it goes after a workout, the lineup and the pick, their own
picture, and the coach's tool. The picture itself is checked in test_share_card.py.

Founder 2026-12-27: all five styles "as images that they can then just download straight from imessage", once; then
a card only after a PR, in the style they hearted; never more than one a day that nobody asked for.
"""
from __future__ import annotations

import base64
import io
import json
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image

import config
from models import Message, SetLog, User, WorkoutSession
from tests.factories import make_user
from tests.tier1.test_reactions_and_replies import SECRET, imessage_on, sidecar  # noqa: F401
from workouts import share_card, share_send

BENCH, FLY = ("bench_press", "Bench press"), ("cable_fly", "Cable fly")


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture
def card_on(monkeypatch, imessage_on, sidecar):
    """The switch on for everyone, iMessage on, and the sidecar's doors recorded: (route, json) per call. Its
    several-pictures door answers as the real one does: the message's id, and one id per picture."""
    import requests
    monkeypatch.setattr(config, "SHARE_CARD_ENABLED", True)
    recorded = requests.post

    def post(url, json=None, headers=None, timeout=None):
        r = recorded(url, json=json, headers=headers, timeout=timeout)
        if url.endswith("/send-attachments"):
            pid = r.json()["provider_message_id"]
            r._p = {"ok": True, "provider_message_id": pid, "item_ids": [f"p:{i}/{pid}" for i in range(len(json["items"]))]}
        return r
    monkeypatch.setattr(requests, "post", post)
    return sidecar


def _person(db, **kw):
    return make_user(db, preferred_channel=kw.pop("channel", "imessage"), onboarding_step=3, **kw)


def _session(db, user, sets, *, key="push", days_ago=0, status="done"):
    """A session with these done sets: [(lift, weight, reps)]."""
    t = _now() - timedelta(days=days_ago, minutes=5)
    ws = WorkoutSession(user_id=user.id, status=status, template_key=key, date=t, started_at=t - timedelta(minutes=48),
                        finished_at=t if status == "done" else None)
    db.add(ws)
    db.commit()
    for i, ((slug, label), w, r) in enumerate(sets):
        db.add(SetLog(session_id=ws.id, exercise=slug, exercise_label=label, set_index=i, planned_weight=w,
                      planned_reps=r, actual_weight=w, actual_reps=r, done=True, done_at=t - timedelta(minutes=40 - i)))
    db.commit()
    return ws.id


def _first_day(db, user, days_ago=3):
    return _session(db, user, [(BENCH, 185, 3), (BENCH, 185, 3), (FLY, 30, 12)], days_ago=days_ago)


def _pr_day(db, user, days_ago=0, top=190):
    """Heavier on the bench than anything before it, when `top` is: a PR once there is a session to compare with."""
    return _session(db, user, [(BENCH, 185, 5), (BENCH, top, 4), (FLY, 30, 12)], days_ago=days_ago)


def _out(db, user):
    db.expire_all()
    return db.query(Message).filter(Message.user_id == user.id, Message.direction == "out").order_by(Message.id).all()


def _state(db, user):
    db.expire_all()
    return db.get(User, user.id).share_card or {}


def _pictures(calls):
    """Every picture that left, in order, by whichever door: {phone, name, mime_type, data_base64}."""
    out = []
    for route, j in calls:
        if route == "send-attachment":
            out.append(j)
        elif route == "send-attachments":
            out.extend({"phone": j["phone"], **item} for item in j["items"])
    return out


def _messages(calls):
    """The picture messages that left: five styles sent together are one."""
    return [route for route, _ in calls if route in ("send-attachment", "send-attachments")]


def _days_back(db, user, days):
    """Move what is kept about cards nobody asked for back by `days`, as if the last one went then."""
    def change(st):
        st["unasked_on"] = (datetime.fromisoformat(st["unasked_on"]) - timedelta(days=days)).date().isoformat()
    share_send._update(user.id, change)


# ── what the card is told ─────────────────────────────────────────────────────────────────────────────────────────

def test_the_day_in_words():
    assert [share_send.day_words(k) for k in ("push", "legs", "full_body", "chest_biceps", None)] == [
        "push day", "leg day", "full body day", "chest + biceps", "workout"]


def test_the_summary_carries_the_previous_best_behind_a_pr(db):
    from workouts.summary import summarize
    u = _person(db)
    _first_day(db, u)
    s = summarize(db, db.get(WorkoutSession, _pr_day(db, u)))
    assert s["pr_details"] == [{"slug": "bench_press", "prev_weight": 185.0, "prev_reps": 3}]
    h = share_card.headline(s, "push day")
    assert (h["value"], h["sub"]) == ("190 × 4", "last time was 185 × 3.")


def test_the_marker_names_the_style_and_is_read_back():
    assert share_send.marker("sticker") == "[share card: sticker]"
    assert share_send.style_of("[share card: photo, on their picture]") == "photo"
    assert share_send.style_of("[share card: poster]") is None and share_send.style_of("made you one") is None


def test_the_lines_the_code_sends_are_written_in_standard_english():
    """What the code writes is standard English where it is written, and nothing respells it at the door (the
    2026-12-27 evening ship). The handoff's lines were in the retired lowercase voice."""
    from plain_voice import plainify
    for line in (share_send.ONE_LINE, share_send.LINEUP_LINE, share_send.SWAP_LINE):
        assert plainify(line) == line and line[0].isupper(), line
    assert '("Made you one for your story.")' in share_send.SEND_SHARE_CARD_TOOL["description"]


# ── after a finished workout ──────────────────────────────────────────────────────────────────────────────────────

N = len(share_card.STYLES)


def test_the_first_finished_session_gets_every_style_then_one_line_and_the_swap_line(db, card_on):
    u = _person(db)
    assert share_send.after_session(_first_day(db, u, days_ago=0)) == "lineup"
    sent = _pictures(card_on)
    assert [p["name"] for p in sent] == ["cued-receipt.png", "cued-number.png", "cued-photo.jpg", "cued-pass.png",
                                         "cued-sticker.jpg", "cued-album.jpg", "cued-recap.png"]
    for p in sent:
        im = Image.open(io.BytesIO(base64.b64decode(p["data_base64"])))
        assert im.size == (1080, 1920) and p["phone"] == u.phone
    assert _messages(card_on) == ["send-attachments"], "they go as one message: one stack to swipe through"
    rows = _out(db, u)
    assert [r.body for r in rows] == [*(f"[share card: {s}]" for s in share_card.STYLES), share_send.LINEUP_LINE,
                                      share_send.SWAP_LINE]
    assert all(r.message_type == "share_card" and r.provider_sid and r.channel == "imessage" for r in rows)
    ids = [r.provider_sid for r in rows[:N]]
    assert [i.split("/")[0] for i in ids] == [f"p:{n}" for n in range(N)] and len({i.split("/")[1] for i in ids}) == 1, \
        "each picture's row is under that picture's own id inside the one message, so a heart on it is a pick"
    assert not any("?" in r.body for r in rows), "no question goes with a card"
    st = _state(db, u)
    assert st["lineup_at"] and st["unasked_on"] and len(st["recent"]) == 1 and "style" not in st


def test_after_the_lineup_only_a_pr_gets_a_card_and_only_one_a_day(db, card_on):
    u = _person(db)
    _first_day(db, u)
    assert share_send.after_session(_first_day(db, u, days_ago=2)) == "lineup"
    del card_on[:]
    assert share_send.after_session(_pr_day(db, u)) is None, "the lineup went today"
    _days_back(db, u, 1)
    assert share_send.after_session(_session(db, u, [(FLY, 30, 12)])) is None, "no PR, no card"
    assert not card_on
    assert share_send.after_session(_pr_day(db, u, top=200)) == "number", "a PR and no pick: the number, in blue"
    assert [p["name"] for p in _pictures(card_on)] == ["cued-number.png"]
    assert [r.body for r in _out(db, u)][-2:] == ["[share card: number]", share_send.ONE_LINE]


def test_a_heart_on_one_of_the_pictures_is_the_pick_and_the_next_pr_comes_in_it(db, client, card_on):
    u = _person(db)
    _first_day(db, u)
    share_send.after_session(_first_day(db, u, days_ago=2))
    sticker = next(r for r in _out(db, u) if r.body == "[share card: sticker]")

    def tap(target, emoji, n):
        r = client.post("/internal/inbound", headers={"X-Internal-Secret": SECRET}, content_type="application/json",
                        data=json.dumps({"phone": u.phone, "text": "", "provider_message_id": f"{target}:reaction:{n}",
                                         "reaction": {"emoji": emoji, "target_id": target}}))
        assert r.status_code == 200

    tap(next(r for r in _out(db, u) if r.body == "[share card: pass]").provider_sid, "😂", 1)
    assert "style" not in _state(db, u), "a laugh is not a pick"
    tap(next(r for r in _out(db, u) if r.body == share_send.LINEUP_LINE).provider_sid, "❤️", 2)
    assert "style" not in _state(db, u), "the line is not a picture"
    n_in = db.query(Message).filter(Message.user_id == u.id, Message.direction == "in").count()
    tap(sticker.provider_sid, "❤️", 3)
    assert _state(db, u)["style"] == "sticker"
    db.expire_all()
    assert db.get(Message, sticker.id).tapback == "❤️"
    assert db.query(Message).filter(Message.user_id == u.id, Message.direction == "in").count() == n_in, "no turn"
    _days_back(db, u, 1)
    del card_on[:]
    assert share_send.after_session(_pr_day(db, u)) == "sticker"
    assert [p["name"] for p in _pictures(card_on)] == ["cued-sticker.jpg"]


def test_nothing_goes_over_sms_to_an_open_session_or_to_someone_it_is_off_for(db, card_on, monkeypatch):
    green = _person(db, channel="sms")
    assert share_send.after_session(_first_day(db, green, days_ago=0)) is None
    blue = _person(db)
    assert share_send.after_session(_session(db, blue, [(BENCH, 185, 5)], status="active")) is None
    monkeypatch.setattr(config, "SHARE_CARD_ENABLED", False)
    assert share_send.after_session(_first_day(db, blue, days_ago=0)) is None
    assert not card_on and not _out(db, green) and not _out(db, blue)
    assert _state(db, green) == {} and _state(db, blue) == {}


def test_a_picture_that_does_not_go_leaves_no_line_and_the_day_is_not_spent(db, card_on, monkeypatch):
    import sms
    u = _person(db)

    def down(*a, **k):
        raise RuntimeError("sidecar /send-attachment 502")
    monkeypatch.setattr(sms, "_send_imessage_attachments", down)
    monkeypatch.setattr(sms, "_send_imessage_attachment", down)
    assert share_send.after_session(_first_day(db, u, days_ago=0)) is None
    assert not _out(db, u) and "unasked_on" not in _state(db, u) and "lineup_at" not in _state(db, u)


def test_when_the_one_message_is_refused_they_go_one_by_one(db, card_on, monkeypatch):
    import sms
    u = _person(db)

    def refused(*a, **k):
        raise RuntimeError("sidecar /send-attachments 502: groups are not supported here")
    monkeypatch.setattr(sms, "_send_imessage_attachments", refused)
    assert share_send.after_session(_first_day(db, u, days_ago=0)) == "lineup"
    assert _messages(card_on) == ["send-attachment"] * N
    rows = _out(db, u)
    assert [r.body for r in rows[:N]] == [f"[share card: {s}]" for s in share_card.STYLES]
    assert all(r.provider_sid for r in rows[:N]) and rows[-1].body == share_send.SWAP_LINE


def test_a_send_that_may_have_landed_is_not_sent_twice(db, card_on, monkeypatch):
    """Photon's "dispatch may have completed": the pictures usually arrived. They are not sent again one by one;
    the rows are kept without ids, and the lines follow."""
    import sms
    u = _person(db)

    def unsure(*a, **k):
        raise RuntimeError("sidecar /send-attachments 502: Dispatch may have completed")
    monkeypatch.setattr(sms, "_send_imessage_attachments", unsure)
    assert share_send.after_session(_first_day(db, u, days_ago=0)) == "lineup"
    assert _messages(card_on) == []
    rows = _out(db, u)
    assert [r.body for r in rows] == [*(f"[share card: {s}]" for s in share_card.STYLES), share_send.LINEUP_LINE,
                                      share_send.SWAP_LINE]
    assert not any(r.provider_sid for r in rows[:N])


def test_the_several_pictures_door_returns_one_id_per_picture_and_none_where_the_sidecar_gave_none(monkeypatch, imessage_on):
    import requests
    import sms

    class R:
        status_code, text = 200, "ok"

        def __init__(self, payload):
            self._p = payload

        def json(self):
            return self._p
    seen = {}

    def post(url, json=None, headers=None, timeout=None):
        seen.update(url=url, json=json, timeout=timeout)
        return R(seen["answer"])
    monkeypatch.setattr(requests, "post", post)
    files = [(b"one", "a.png", "image/png"), (b"two", "b.jpg", "image/jpeg"), (b"three", "c.png", "image/png")]
    seen["answer"] = {"ok": True, "provider_message_id": "G", "item_ids": ["p:0/G", None, "p:2/G"]}
    assert sms._send_imessage_attachments("+15550001111", files) == ("G", ["p:0/G", None, "p:2/G"])
    assert seen["url"].endswith("/send-attachments") and seen["timeout"] >= 60
    assert [(i["name"], i["mime_type"], base64.b64decode(i["data_base64"])) for i in seen["json"]["items"]] == [
        ("a.png", "image/png", b"one"), ("b.jpg", "image/jpeg", b"two"), ("c.png", "image/png", b"three")]
    seen["answer"] = {"ok": True, "provider_message_id": "G"}           # an older sidecar reply: no ids, never a guess
    assert sms._send_imessage_attachments("+15550001111", files) == ("G", [None, None, None])
    seen["answer"] = {"ok": False, "error": "nope"}
    with pytest.raises(RuntimeError):
        sms._send_imessage_attachments("+15550001111", files)


def test_the_same_session_says_the_same_thing_in_every_style_and_the_next_session_says_another(db, card_on):
    u = _person(db)
    lifts = [(BENCH, 200, 5)] * 8                                   # 8,000 lb: two cars, three giraffes, five cows
    first = _session(db, u, lifts, days_ago=1)
    share_send.after_session(first)
    said = _state(db, u)["recent"]
    again = share_send._load(session_id=first)
    assert again.key == said[0], "drawn again, the same session keeps its line"
    nxt = share_send._load(session_id=_session(db, u, lifts))
    assert nxt.key and nxt.key not in said, "a new session with the same total says something else"


# ── finishing a session, end to end ───────────────────────────────────────────────────────────────────────────────

@pytest.fixture
def close_inline(monkeypatch):
    """close_session's follow-up runs on a thread; here it runs in place, with the review's model call left out."""
    import threading
    from workouts import review
    monkeypatch.setattr(threading, "Thread", lambda target=None, args=(), kwargs=None, daemon=None:
                        type("T", (), {"start": lambda self: target(*args, **(kwargs or {}))})())
    monkeypatch.setattr(review, "post_session_review", lambda session_id: None)
    monkeypatch.setattr(config, "WORKOUT_SUMMARY_CARD_ENABLED", False)


def test_closing_a_session_sends_the_summary_first_and_the_cards_last(db, card_on, close_inline):
    from workouts.session_ops import close_session
    u = _person(db)
    sid = _session(db, u, [(BENCH, 185, 5), (FLY, 30, 12)], status="active")
    close_session(sid, via="card")
    kinds = [r.message_type for r in _out(db, u)]
    assert kinds[0] == "workout_summary" and kinds[-7:] == ["share_card"] * 7
    assert db.query(__import__("models").Workout).filter_by(user_id=u.id).count() == 1, "the session is still mirrored"


def test_a_card_that_breaks_never_costs_the_summary_or_the_mirror(db, card_on, close_inline, monkeypatch):
    from models import Workout
    from workouts.session_ops import close_session

    def boom(session_id, **k):
        raise RuntimeError("no card today")
    monkeypatch.setattr(share_send, "after_session", boom)
    u = _person(db)
    close_session(_session(db, u, [(BENCH, 185, 5)], status="active"), via="card")
    assert [r.message_type for r in _out(db, u)][0] == "workout_summary"
    assert db.query(Workout).filter_by(user_id=u.id).count() == 1


def test_switched_off_a_finished_session_sends_what_it_always_sent(db, imessage_on, sidecar, close_inline, monkeypatch):
    from workouts.session_ops import close_session
    monkeypatch.setattr(config, "SHARE_CARD_ENABLED", False)
    u = _person(db)
    close_session(_session(db, u, [(BENCH, 185, 5)], status="active"), via="card")
    assert not _pictures(sidecar)
    assert {r.message_type for r in _out(db, u)} <= {"workout_summary"}
    assert _state(db, u) == {}


# ── the coach's tool ──────────────────────────────────────────────────────────────────────────────────────────────

def _tool(user, **args):
    from agent_tools import begin_turn, dispatch_tool
    begin_turn(user.id)
    return dispatch_tool("send_share_card", args, user.id)


def _their_picture(user, color=(240, 240, 240)):
    """Put a picture on the turn the way agent_loop does when one comes in."""
    from agent_tools import set_turn_note
    buf = io.BytesIO()
    Image.new("RGB", (900, 1200), color).save(buf, "JPEG")
    set_turn_note(user.id, "share_photo", {"type": "image", "source": {
        "type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode()}})


def test_asked_for_a_card_it_goes_in_their_style_and_the_result_says_what_it_shows(db, card_on):
    u = _person(db)
    _first_day(db, u)
    _pr_day(db, u)
    out = _tool(u, show="one")
    assert out.startswith("ok: sent the number card") and "190 × 4" in out and "push day" in out
    assert [p["name"] for p in _pictures(card_on)] == ["cued-number.png"]
    assert [r.body for r in _out(db, u)] == ["[share card: number]"], "the coach writes the line, code sends none"
    st = _state(db, u)
    assert "unasked_on" not in st and "style" not in st, "asked for: it is not the day's unasked card, and no pick"
    assert _tool(u, show="one", style="pass").startswith("ok: sent the pass card")
    assert _state(db, u)["style"] == "pass", "a style they named is theirs from then on"
    assert "sent the pass card" in _tool(u, show="one")


def test_all_of_them_again_the_next_style_and_just_saying_which(db, card_on):
    u = _person(db)
    _pr_day(db, u)
    out = _tool(u, show="all")
    assert out.startswith(f"ok: sent {N} of the {N} styles") and "stand-in picture" in out
    assert len(_pictures(card_on)) == N and _state(db, u)["lineup_at"]
    assert _tool(u, show="next").startswith("ok: sent the receipt card"), "after the last style comes the first again"
    assert _state(db, u)["style"] == "receipt"
    assert _tool(u, show="next").startswith("ok: sent the number card") and _state(db, u)["style"] == "number"
    del card_on[:]
    out = _tool(u, show="none", style="sticker")
    assert out.startswith("ok: sticker is their style") and not card_on and _state(db, u)["style"] == "sticker"
    assert _tool(u, show="none").startswith("error:") and _tool(u, show="poster").startswith("error:")


def test_their_picture_comes_back_on_the_picture_styles_and_is_kept_nowhere(db, card_on):
    from agent_tools import begin_turn, dispatch_tool, pop_turn_state
    u = _person(db)
    _pr_day(db, u)
    begin_turn(u.id)
    _their_picture(u)
    out = dispatch_tool("send_share_card", {"show": "one", "on_their_picture": True}, u.id)
    assert out.startswith("ok: sent the photo, sticker and album cards over their picture")
    assert "Nothing about how they look." in out
    sent = _pictures(card_on)
    assert [p["name"] for p in sent] == ["cued-photo.jpg", "cued-sticker.jpg", "cued-album.jpg"]
    assert _messages(card_on) == ["send-attachments"], "they go as one message"
    for p in sent:
        im = Image.open(io.BytesIO(base64.b64decode(p["data_base64"]))).convert("RGB")
        at = (540, 60) if p["name"] != "cued-album.jpg" else (540, 420)       # the album's cover sits lower
        assert im.getpixel(at)[0] > 150, "their picture is on it, not the dark stand-in"
    assert [r.body for r in _out(db, u)] == ["[share card: photo, on their picture]",
                                             "[share card: sticker, on their picture]",
                                             "[share card: album, on their picture]"]
    again = dispatch_tool("send_share_card", {"show": "one", "on_their_picture": True}, u.id)
    assert again.startswith("error: a card already went out on this turn")
    pop_turn_state(u.id)                                             # the turn ends, and the picture with it
    db.expire_all()
    stored = json.dumps([db.get(User, u.id).share_card, [r.body for r in _out(db, u)]])
    assert "base64" not in stored and len(stored) < 600
    assert _tool(u, show="one", on_their_picture=True).startswith("error: there is no picture on this turn")


def test_the_picture_a_card_was_put_on_is_not_handed_to_the_build_that_keeps_photos(db, card_on, monkeypatch,
                                                                                   anthropic_stub):
    """photo_keep.py keeps a texted photo a few hours so a meal correction can look at it again. A picture that went
    back as a story card was theirs to post: it is used for the card and kept nowhere."""
    from agent_loop import run_agent_loop
    from models import KeptPhoto
    from tests._fake_anthropic import ToolUse
    for name in ("READ_IMAGE_ENABLED", "MEAL_PHOTO_KEPT_ENABLED"):
        monkeypatch.setattr(config, name, True)
    u = _person(db)
    _pr_day(db, u)
    buf = io.BytesIO()
    Image.new("RGB", (900, 1200), (240, 240, 240)).save(buf, "JPEG")
    mine = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                        "data": base64.b64encode(buf.getvalue()).decode()}}
    plate = {"type": "image", "source": {**mine["source"], "data": base64.b64encode(buf.getvalue() + b" ").decode()}}
    anthropic_stub.push(ToolUse("send_share_card", {"show": "one", "on_their_picture": True}), "put it on your pic.")
    assert run_agent_loop(db.get(User, u.id), "", "freeform", image_data=mine, image_data_list=[mine, plate])
    assert [p["name"] for p in _pictures(card_on)] == ["cued-photo.jpg", "cued-sticker.jpg", "cued-album.jpg"]
    db.expire_all()
    kept = db.query(KeptPhoto).filter(KeptPhoto.user_id == u.id).all()
    assert len(kept) == 1, "the other picture of the turn is kept as before; the one on the card is not"
    assert bytes(kept[0].data) != buf.getvalue()
    # a turn whose picture no card used keeps it, as that build does for every photo
    anthropic_stub.push("logged it.")
    run_agent_loop(db.get(User, u.id), "lunch", "freeform", image_data=mine)
    db.expire_all()
    assert db.query(KeptPhoto).filter(KeptPhoto.user_id == u.id).count() == 2


def test_with_a_photo_style_picked_their_picture_comes_back_in_that_one(db, card_on):
    from agent_tools import begin_turn, dispatch_tool
    u = _person(db)
    _pr_day(db, u)
    share_send.set_style(u.id, "sticker")
    begin_turn(u.id)
    _their_picture(u)
    assert dispatch_tool("send_share_card", {"show": "one", "on_their_picture": True}, u.id).startswith(
        "ok: sent the sticker card over their picture")
    assert [p["name"] for p in _pictures(card_on)] == ["cued-sticker.jpg"]


def test_start_over_clears_the_pick_and_the_next_finished_workout_gets_every_style_again(db, card_on):
    """Production 2026-12-27: "clear my preference on the card, I want all of them sent next time I complete a
    workout". The coach had no way to: "I can't clear the saved style here". Now it has."""
    u = _person(db)
    assert share_send.after_session(_first_day(db, u, days_ago=3)) == "lineup"
    share_send.set_style(u.id, "number")
    assert share_send.after_session(_session(db, u, [(BENCH, 185, 5)], days_ago=1)) is None, "no PR, lineup seen: nothing"
    del card_on[:]
    out = _tool(u, show="none", start_over=True)
    assert out.startswith("ok: their picked style is cleared") and not card_on
    st = _state(db, u)
    assert "style" not in st and "lineup_at" not in st and st["recent"], "only the pick and the lineup mark go"
    assert share_send.after_session(_session(db, u, [(BENCH, 185, 5)], days_ago=0)) == "lineup"
    assert len(_pictures(card_on)) == N and _state(db, u)["lineup_at"]
    assert _tool(u, show="none").startswith("error: nothing to do")
    assert "start_over" in share_send.SEND_SHARE_CARD_TOOL["input_schema"]["properties"]


def test_the_album_is_asked_for_by_name_goes_on_their_picture_alone_and_has_no_clear_version(db, card_on):
    """The two styles added on 2026-12-27. Named, each goes alone and is theirs from then on. With the album picked,
    a picture of theirs comes back as the album only, and a clear background (the album has none: its picture is
    the card) comes as the sticker."""
    from agent_tools import begin_turn, dispatch_tool, pop_turn_state
    u = _person(db)
    _pr_day(db, u)
    assert _tool(u, show="one", style="recap").startswith("ok: sent the recap card")
    assert _state(db, u)["style"] == "recap" and [p["name"] for p in _pictures(card_on)] == ["cued-recap.png"]
    del card_on[:]
    begin_turn(u.id)
    _their_picture(u)
    out = dispatch_tool("send_share_card", {"show": "one", "style": "album", "on_their_picture": True}, u.id)
    assert out.startswith("ok: sent the album card over their picture") and _state(db, u)["style"] == "album"
    assert "a square cut from the middle of their picture" in out, "so the coach does not say the whole picture shows"
    assert [r.body for r in _out(db, u)][-1] == "[share card: album, on their picture]"
    pop_turn_state(u.id)
    del card_on[:]
    begin_turn(u.id)
    _their_picture(u)
    assert dispatch_tool("send_share_card", {"show": "one", "on_their_picture": True}, u.id).startswith(
        "ok: sent the album card over their picture"), "their style is one their picture goes on: that one alone"
    pop_turn_state(u.id)
    del card_on[:]
    assert _tool(u, show="one", clear_background=True).startswith("ok: sent the sticker card with a clear background")
    assert _tool(u, show="one", style="album", clear_background=True).startswith(
        "ok: sent the sticker card with a clear background")
    assert [p["name"] for p in _pictures(card_on)] == ["cued-sticker.png", "cued-sticker.png"]
    assert _state(db, u)["style"] == "album", "asking for a clear one does not change the style they picked"
    tool = share_send.SEND_SHARE_CARD_TOOL
    assert "Seven styles" in tool["description"] and "album (" in tool["description"] and "recap (" in tool["description"]


def test_a_picture_style_with_no_picture_of_theirs_says_what_is_on_it_instead(db, card_on):
    """Founder 2026-12-28, on "the coach is told only that the card was sent. It is not told the cover is Cued's
    own, so it won't necessarily say send me a pic and I'll put it on the cover": "add this also". The result
    names what is on the card in place of their picture, that a picture of theirs can go there, and asks for a line
    telling them (with the fact alone the coach said only "Sent the album one."). Once a card of theirs has gone
    on their own picture they know, and the line is not asked for again."""
    from agent_tools import begin_turn, dispatch_tool, pop_turn_state
    u = _person(db)
    _pr_day(db, u)
    out = _tool(u, show="one", style="album")
    assert out.startswith("ok: sent the album card, above your reply")
    assert "No picture of theirs came with this text, so the album's cover is Cued's own" in out
    assert "a mirror pic or a pump pic from them becomes the cover" in out
    assert "One or two short lines from you, one of them telling them that, none of the card's numbers" in out
    assert [r.body for r in _out(db, u)][-1] == "[share card: album]"
    for style in ("photo", "sticker"):
        out = _tool(u, show="one", style=style)
        assert f"so the {style} card is on a stand-in picture: a mirror pic or a pump pic from them replaces it" in out
    # Not said when there is nothing to say it about: a style with no picture in it, their own picture, a clear one.
    for kw in ({"style": "receipt"}, {"style": "recap"}, {"style": "sticker", "clear_background": True}):
        out = _tool(u, show="one", **kw)
        assert out.startswith("ok: sent") and "No picture of theirs" not in out and "One short line from you" in out, kw
    begin_turn(u.id)
    _their_picture(u)
    out = dispatch_tool("send_share_card", {"show": "one", "style": "album", "on_their_picture": True}, u.id)
    pop_turn_state(u.id)
    assert out.startswith("ok: sent the album card over their picture") and "No picture of theirs" not in out
    assert "Cued's own" not in out and "One short line from you" in out
    # They have now had a card on their own picture: the fact is still there, the line about it is not asked for.
    out = _tool(u, show="one", style="album")
    assert "the album's cover is Cued's own" in out and "They have had a card on their own picture before" in out
    assert "One short line from you, none of the card's numbers" in out and "telling them that" not in out


def test_a_clear_background_is_a_png_with_nothing_behind_it(db, card_on):
    u = _person(db)
    _pr_day(db, u)
    assert _tool(u, show="one", clear_background=True).startswith("ok: sent the sticker card with a clear background")
    (p,) = _pictures(card_on)
    im = Image.open(io.BytesIO(base64.b64decode(p["data_base64"])))
    assert p["name"] == "cued-sticker.png" and im.mode == "RGBA" and im.getpixel((540, 100))[3] == 0
    assert _out(db, u)[-1].body == "[share card: sticker, clear background]"


def test_the_tool_says_plainly_when_nothing_can_go(db, card_on, monkeypatch):
    u = _person(db)
    assert "no finished workout" in _tool(u, show="one")
    green = _person(db, channel="sms")
    _pr_day(db, green)
    assert "only go over iMessage" in _tool(green, show="one")
    monkeypatch.setattr(config, "SHARE_CARD_ENABLED", False)
    _pr_day(db, u)
    assert _tool(u, show="one") == "error: not available"
    assert not card_on and not _out(db, u) and not _out(db, green)


def test_the_tool_is_offered_and_the_turns_picture_kept_only_where_it_is_on(db, monkeypatch):
    import agent_loop
    u = _person(db)
    monkeypatch.setattr(config, "SHARE_CARD_ENABLED", False)
    assert "send_share_card" not in [t.get("name") for t in agent_loop.reply_tools(u)]
    assert "send_share_card" not in [t.get("name") for t in agent_loop.reply_tools(None)]
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({u.id}))
    assert "send_share_card" in [t.get("name") for t in agent_loop.reply_tools(u)]
    assert "send_share_card" not in [t.get("name") for t in agent_loop.reply_tools(None)], "never on the shared list"
    tool = share_send.SEND_SHARE_CARD_TOOL
    assert "say nothing about their body" in tool["description"] and "ask one question" in tool["description"]
    assert tool["input_schema"]["properties"]["style"]["enum"] == list(share_card.STYLES)
