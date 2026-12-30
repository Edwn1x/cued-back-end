"""The card in pounds or kilograms (workouts/units.py, CARD_UNITS_ENABLED).

Founder, 2026-12-27: "can we add some sort of way to switch between lb system and kg system". A person picks lb or
kg on their own card. Pounds stay what is stored, judged and handed to the coach; what the person is shown (the card,
its PR lines and bests, the bubble, the summary after a session, the story card) is in their unit, and a weight they
type on the card comes back as pounds.

What "done" means here:
  - 135 lb reads 61 on a kg card, and a typed 60, 62.5 or 61.25 comes back as the number that was typed
  - saving the number a row already showed changes nothing and does not mark the set as edited
  - the three card routes that take a weight take it in the person's unit
  - with the build off, or with pounds chosen, the state is what it was
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import TEMPLATE_ANCHORS, make_user

LIFTER = dict(onboarding_step=3, current_split="ppl", preferred_channel="sms", height_ft=5, height_in=6,
              weight_lbs=139, age=20, gender="male", goal="fat_loss,muscle_building", lift_anchors=TEMPLATE_ANCHORS)
STATE_KEYS = {"ok", "session", "exercises", "bodyweight", "volume_lb", "done_count", "set_count", "updated_at"}
HANG_DAY = [
    {"name": "weighted pull-up", "kind": "added", "weight": 35, "reps": 5, "sets": 2},
    {"name": "dead hang", "kind": "hold", "seconds": 10, "sets": 2, "detail": "20 mm edge", "weight": 20},
]


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _auth(tok):
    return {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}


@pytest.fixture
def units_on(monkeypatch):
    monkeypatch.setattr(config, "CARD_UNITS_ENABLED", True)


@pytest.fixture
def no_sends(monkeypatch):
    """Nothing leaves: the session is built, each text is kept here, and the card goes as texts (no iMessage)."""
    from workouts import card
    import workouts.start as start_mod
    monkeypatch.setattr(card, "refresh_card_async", lambda sid: None)
    monkeypatch.setattr(start_mod, "_resolve_channel", lambda uid: "sms")
    sent = []
    monkeypatch.setattr(start_mod, "send_sms", lambda phone, body, **kw: sent.append(body) or {"sid": f"m{len(sent)}"})
    return sent


def _push(user, when=None):
    from card_page import card_token
    from workouts.plan import build_session
    ws = build_session(user, "push", now=when or _now())
    return ws, card_token(user.id, ws.id)


def _rows(user, rows, key="pull", when=None):
    from card_page import card_token
    from workouts.plan import build_session
    from workouts.start import one_off_templates
    ws = build_session(user, key, now=when or _now(), exercises=one_off_templates(rows, user))
    return ws, card_token(user.id, ws.id)


def _state(client, tok):
    r = client.get("/card/api/session", headers=_auth(tok))
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()


def _ex(state, slug):
    return next(e for e in state["exercises"] if e["slug"] == slug)


def _post(client, tok, path, **body):
    r = client.post(path, headers=_auth(tok), json=body)
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()


def _unit(client, tok, unit):
    return _post(client, tok, "/card/api/unit", unit=unit)


def _stored(set_id):
    from models import get_session, SetLog
    s = get_session()
    try:
        row = s.get(SetLog, set_id)
        return row.planned_weight, row.actual_weight
    finally:
        s.close()


def _strip(state, *drop):
    """A state without what changes run to run, and without `drop`."""
    out = {k: v for k, v in state.items() if k not in ("updated_at", *drop)}
    out["session"] = {k: v for k, v in state["session"].items() if k not in ("started_at", "finished_at")}
    return out


# ─── the arithmetic ──────────────────────────────────────────────────────────

def test_pounds_show_as_kilograms_and_what_is_typed_comes_back_as_typed():
    from workouts import units
    # a plan made in pounds reads to the nearest half kilo
    assert [units.show(lb, "kg") for lb in (135, 185, 225, 45, 5)] == [61.0, 84.0, 102.0, 20.5, 2.5]
    # what a person types survives being stored as pounds: whole, half and quarter kilos
    for typed, lb in ((60, 132.28), (62.5, 137.79), (61.25, 135.03), (1.25, 2.76), (100, 220.46)):
        assert units.store(typed, "kg") == lb
        assert units.show(lb, "kg") == typed
    # the number the row already showed is the pounds it stood for, whichever of the row's numbers showed it
    assert units.store(61, "kg", like=135) == 135
    assert units.store(61, "kg", like=(None, 135)) == 135
    assert units.store(62.5, "kg", like=(137.79, 135)) == 137.79
    assert units.store(60, "kg", like=135) == 132.28
    # pounds are left exactly as they are, and nothing is nothing
    assert units.show(135, "lb") == 135 and units.store(140, "lb", like=135) == 140
    assert units.show(None, "kg") is None and units.store(None, "kg") is None
    # a weight that is on the row never reads as none
    assert units.show(0, "kg") == 0 and units.show(0.4, "kg") == 0.25
    assert [units.fmt(135, "kg"), units.fmt(137.79, "kg"), units.fmt(135), units.fmt(None)] == ["61", "62.5", "135", ""]
    # the total: the weight as shown, times the reps, a half going up
    assert units.moved(135, 5, "kg") == 305 and units.moved(135, 5) == 675
    assert units.show(133.38, "kg") == 60.5 and units.moved(133.38, 5, "kg") == 303


def test_only_someone_the_build_is_on_for_who_chose_kg_is_on_kg(db, monkeypatch):
    from workouts import units
    me, other = make_user(db, name="Jo", **LIFTER), make_user(db, name="Sam", **LIFTER)
    assert config.CARD_UNITS_ENABLED is False
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({me.id}))
    assert units.enabled(me) and not units.enabled(other)
    assert units.of(me) == "lb" and units.of(None) == "lb"
    assert units.save(db, me, "kg") and not units.save(db, other, "kg") and not units.save(db, me, "stone")
    db.expire_all()
    assert units.of(db.get(type(me), me.id)) == "kg" and units.of(db.get(type(me), other.id)) == "lb"
    assert db.get(type(me), me.id).features_introduced["card_unit"] == "kg"
    # the choice does nothing once the build is off for them
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset())
    assert units.of(db.get(type(me), me.id)) == "lb"


# ─── the card ────────────────────────────────────────────────────────────────

def test_the_unit_route_and_the_state_in_kilograms(db, client, units_on):
    u = make_user(db, name="Jo", **LIFTER)
    ws, tok = _push(u)
    st = _state(client, tok)
    assert st["unit"] == "lb" and st["volume"] == st["volume_lb"] == 0
    ids = [s["id"] for s in _ex(st, "bench_press")["sets"]]
    assert _ex(st, "bench_press")["sets"][0]["planned_weight"] == 135

    st = _unit(client, tok, "kg")
    assert st["ok"] and st["unit"] == "kg"
    assert [s["planned_weight"] for s in _ex(st, "bench_press")["sets"]] == [61.0] * 4
    assert _state(client, tok)["unit"] == "kg"                                   # kept, not only answered

    # ticked as planned: the pounds that were planned are what is stored, and the card shows the same 61
    st = _post(client, tok, f"/card/api/set/{ids[0]}", done=True)
    first = _ex(st, "bench_press")["sets"][0]
    assert (first["actual_weight"], first["edited"], first["done"]) == (61.0, False, True)
    assert _stored(ids[0]) == (135, 135)
    assert (st["volume"], st["volume_lb"]) == (305, 675)

    # a weight typed on the card is kilograms
    st = _post(client, tok, f"/card/api/set/{ids[1]}", done=True, actual_weight=62.5, actual_reps=5)
    second = _ex(st, "bench_press")["sets"][1]
    assert (second["actual_weight"], second["edited"]) == (62.5, True)
    assert _stored(ids[1]) == (135, 137.79)
    assert (st["volume"], st["volume_lb"]) == (305 + 313, 675 + 689)

    # saving the number the row already showed changes nothing: not edited, and still the planned pounds
    st = _post(client, tok, f"/card/api/set/{ids[2]}", actual_weight=61, actual_reps=5)
    third = _ex(st, "bench_press")["sets"][2]
    assert (third["actual_weight"], third["edited"], third["done"]) == (61.0, False, False)
    assert _stored(ids[2]) == (135, 135)
    # …and the same for a number they typed earlier
    _post(client, tok, f"/card/api/set/{ids[1]}", actual_weight=62.5, actual_reps=6)
    assert _stored(ids[1]) == (135, 137.79)

    # back to pounds: every number is what is on file
    st = _unit(client, tok, "lb")
    assert st["unit"] == "lb" and st["volume"] == st["volume_lb"]
    assert [s["actual_weight"] for s in _ex(st, "bench_press")["sets"]] == [135, 137.79, 135, None]


def test_the_unit_route_refuses_what_it_should(db, client, monkeypatch):
    from card_page import card_token
    me, other = make_user(db, name="Jo", **LIFTER), make_user(db, name="Sam", **LIFTER)
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({me.id}))
    (ws, tok), (ws2, tok2) = _push(me), _push(other)
    for bad in ({"unit": "stone"}, {"unit": ""}, {}, {"unit": 5}):
        r = client.post("/card/api/unit", headers=_auth(tok), json=bad)
        assert r.status_code == 400 and r.get_json() == {"ok": False, "error": "unit is lb or kg"}
    assert client.post("/card/api/unit", headers=_auth("x.y.z.w"), json={"unit": "kg"}).status_code == 401
    assert client.post("/card/api/unit", json={"unit": "kg"}).status_code == 401
    old = card_token(me.id, ws.id, exp=1)
    assert client.post("/card/api/unit", headers=_auth(old), json={"unit": "kg"}).status_code == 401
    # the build is off for them: there is no such thing to set, and nothing was kept
    r = client.post("/card/api/unit", headers=_auth(tok2), json={"unit": "kg"})
    assert r.status_code == 404 and "unit" not in _state(client, tok2)
    db.expire_all()
    assert "card_unit" not in (db.get(type(other), other.id).features_introduced or {})
    # a finished card still takes it: the choice is about the person
    client.post("/card/api/finish", headers=_auth(tok), json={})
    assert _unit(client, tok, "KG")["unit"] == "kg"


def test_the_forms_take_kilograms(db, client, units_on):
    from models import SetLog
    u = make_user(db, name="Jo", **LIFTER)
    ws, tok = _push(u)
    _unit(client, tok, "kg")
    st = _post(client, tok, "/card/api/exercise", name="overhead press", weight=40, reps=8, sets=2)
    ohp = _ex(st, "overhead_press")
    assert [(s["planned_weight"], s["planned_reps"]) for s in ohp["sets"]] == [(40.0, 8)] * 2
    assert {r.planned_weight for r in db.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.exercise == "overhead_press")} == {88.18}
    st = _post(client, tok, "/card/api/exercise/cable_fly/swap", name="landmine press", weight=30, reps=10)
    new = next(e for e in st["exercises"] if e["label"] == "landmine press")
    assert {s["planned_weight"] for s in new["sets"]} == {30.0}
    assert {r.planned_weight for r in db.query(SetLog).filter(SetLog.session_id == ws.id, SetLog.exercise == new["slug"])} == {66.14}
    # someone on pounds: the same forms store what was typed
    v = make_user(db, name="Sam", **LIFTER)
    ws2, tok2 = _push(v)
    st2 = _post(client, tok2, "/card/api/exercise", name="overhead press", weight=40, reps=8, sets=1)
    assert _ex(st2, "overhead_press")["sets"][0]["planned_weight"] == 40
    assert {r.planned_weight for r in db.query(SetLog).filter(SetLog.session_id == ws2.id, SetLog.exercise == "overhead_press")} == {40}


def test_a_pr_is_said_in_their_unit(db, client, units_on):
    u = make_user(db, name="Jo", **LIFTER)
    ws, tok = _push(u, when=_now() - timedelta(days=3))
    b = _ex(_state(client, tok), "bench_press")["sets"][0]["id"]
    _post(client, tok, f"/card/api/set/{b}", done=True)                          # 135 × 5 last time
    client.post("/card/api/finish", headers=_auth(tok), json={})
    ws2, tok2 = _push(u)
    _unit(client, tok2, "kg")
    b2 = _ex(_state(client, tok2), "bench_press")["sets"][0]["id"]
    d = _post(client, tok2, f"/card/api/set/{b2}", done=True, actual_weight=65, actual_reps=5)
    assert d["pr"] == "65 × 5 is a PR 🎉 last time was 61 × 5."
    assert _ex(d, "bench_press")["sets"][0]["pr"] == d["pr"]
    assert _stored(b2)[1] == 143.3
    # the same set, read in pounds
    back = _unit(client, tok2, "lb")
    assert _ex(back, "bench_press")["sets"][0]["pr"] == "143.3 × 5 is a PR 🎉 last time was 135 × 5."


def test_rows_of_other_kinds_their_bests_and_their_prs_in_kilograms(db, client, units_on, monkeypatch):
    import card_layout
    monkeypatch.setattr(config, "CARD_ROW_KINDS_ENABLED", True)
    u = make_user(db, name="Jo", onboarding_step=3, experience="none", equipment="bodyweight", goal="strength",
                  preferred_channel="imessage")
    ws, tok = _rows(u, HANG_DAY, when=_now() - timedelta(days=3))
    st = _state(client, tok)
    assert st["unit"] == "lb" and _ex(st, "weighted_pull_up")["sets"][0]["text"] == "+35 × 5"
    for slug in ("weighted_pull_up", "dead_hang"):
        _post(client, tok, f"/card/api/set/{_ex(st, slug)['sets'][0]['id']}", done=True)
    client.post("/card/api/finish", headers=_auth(tok), json={})
    assert card_layout.save(u.id, their_words="put my pull ups and hangs on the card",
                            benchmarks=["weighted pull-up", "dead hang"])["ok"]
    ws2, tok2 = _rows(u, HANG_DAY)
    # pounds: each best names the row it is on their card
    assert _state(client, tok2)["benchmarks"] == [{"slug": "weighted_pull_up", "label": "weighted pull-up", "best": "+35 × 5"},
                                                  {"slug": "dead_hang", "label": "dead hang", "best": "+20 · 10 s"}]
    st2 = _unit(client, tok2, "kg")
    assert st2["benchmarks"] == [{"slug": "weighted_pull_up", "label": "weighted pull-up", "best": "+16 × 5"},
                                 {"slug": "dead_hang", "label": "dead hang", "best": "+9 · 10 s"}]
    pull, hang = _ex(st2, "weighted_pull_up")["sets"], _ex(st2, "dead_hang")["sets"]
    assert (pull[0]["text"], pull[0]["planned_weight"]) == ("+16 × 5", 16.0)
    assert (hang[0]["text"], hang[0]["planned_weight"], hang[0]["planned_seconds"]) == ("+9 · 10 s", 9.0, 10)
    # added weight typed in kilograms; the PR line and the row say it in kilograms
    d = _post(client, tok2, f"/card/api/set/{pull[0]['id']}", done=True, actual_weight=18, actual_reps=5)
    assert d["pr"] == "+18 × 5 is a PR 🎉 last time was +16 × 5."
    assert _ex(d, "weighted_pull_up")["sets"][0]["text"] == "+18 × 5" and _stored(pull[0]["id"])[1] == 39.68
    # a hold's added weight, the same way
    d = _post(client, tok2, f"/card/api/set/{hang[0]['id']}", done=True, actual_weight=10, actual_seconds=10)
    assert _ex(d, "dead_hang")["sets"][0]["text"] == "+10 · 10 s" and _stored(hang[0]["id"])[1] == 22.05
    # nothing on a card of these rows is a lift, so there is no total in either unit
    assert (d["volume"], d["volume_lb"]) == (0, 0)


def test_the_bubble_totals_in_their_unit():
    from workouts.card import card_layout
    state = {"session": {"template_key": "push", "weekday": "sun", "status": "active"},
             "exercises": [{"slug": "bench_press", "label": "bench press"}], "done_count": 1, "set_count": 13,
             "volume_lb": 675, "bodyweight": False}
    assert card_layout(state)["subcaption"] == "1/13 sets · 675 lb — tap to log"
    assert card_layout({**state, "unit": "lb", "volume": 675})["subcaption"] == "1/13 sets · 675 lb — tap to log"
    kg = {**state, "unit": "kg", "volume": 305}
    assert card_layout(kg)["subcaption"] == "1/13 sets · 305 kg — tap to log"
    kg["session"] = {**kg["session"], "status": "done"}
    assert card_layout(kg)["subcaption"] == "done · 305 kg — tap for the log"


# ─── after the session ───────────────────────────────────────────────────────

def test_the_summary_the_picture_and_the_story_card_in_kilograms(db, client, units_on):
    from models import WorkoutSession
    from workouts import share_card, share_send
    from workouts.close import session_summary_text
    from workouts.summary import summarize, format_summary
    from workouts.summary_card import render_png, sms_text
    u = make_user(db, name="Jo", **LIFTER)
    ws0, tok0 = _push(u, when=_now() - timedelta(days=3))
    b = _ex(_state(client, tok0), "bench_press")["sets"][0]["id"]
    _post(client, tok0, f"/card/api/set/{b}", done=True)                         # 135 × 5 last time
    client.post("/card/api/finish", headers=_auth(tok0), json={})
    ws, tok = _push(u)
    _unit(client, tok, "kg")
    ids = [s["id"] for s in _ex(_state(client, tok), "bench_press")["sets"]]
    _post(client, tok, f"/card/api/set/{ids[0]}", done=True, actual_weight=61, actual_reps=5)
    state = _post(client, tok, f"/card/api/set/{ids[1]}", done=True, actual_weight=65, actual_reps=5)
    client.post("/card/api/finish", headers=_auth(tok), json={})
    db.expire_all()
    row = db.get(WorkoutSession, ws.id)
    lb, kg = summarize(db, row), summarize(db, row, unit="kg")
    # pounds: the summary there always was, with nothing added
    assert "unit" not in lb and "volume" not in lb and lb == summarize(db, row, unit="lb")
    assert lb["lines"] == ["bench press — 135×5 · 143.3×5"] and lb["volume_lb"] == 1392
    assert format_summary(lb).splitlines()[-1] == "1,392 lb total · 1 PR"
    assert lb["prs"] == ["143.3 × 5 is a PR 🎉 last time was 135 × 5."]
    # kilograms: the same session as the person reads it; the pounds on file are untouched
    assert (kg["unit"], kg["volume"], kg["volume_lb"]) == ("kg", 630, 1392) and kg["volume"] == state["volume"]
    assert kg["lines"] == ["bench press — 61×5 · 65×5"]
    assert kg["exercises"][0]["sets"] == [(61.0, 5), (65.0, 5)]
    assert kg["prs"] == ["65 × 5 is a PR 🎉 last time was 61 × 5."]
    assert kg["pr_details"] == [{"slug": "bench_press", "prev_weight": 61.0, "prev_reps": 5}]
    assert format_summary(kg).splitlines()[-1] == "630 kg total · 1 PR"
    assert sms_text(kg).split("\n\n")[-1] == "630 kg lifted · 2 sets · 1 PR" and "61×5 · 65×5" in sms_text(kg)
    assert sms_text(lb).split("\n\n")[-1] == "1,392 lb lifted · 2 sets · 1 PR"
    assert render_png(kg)[:4] == b"\x89PNG"
    # the story card: its headline, rows and total in kilograms, its comparison still picked from the pounds
    f_lb, f_kg = share_card.fields(lb, label="push day"), share_card.fields(kg, label="push day")
    assert (f_kg["volume"], f_kg["unit"], f_lb["volume"], f_lb["unit"]) == (630, "kg", 1392, "lb")
    assert (f_kg["comparison"], f_kg["comparison_key"]) == (f_lb["comparison"], f_lb["comparison_key"])
    assert f_kg["headline"]["value"] == "65 × 5" and f_kg["headline"]["sub"] == "last time was 61 × 5."
    assert f_lb["headline"]["value"] == "143.3 × 5" and f_lb["headline"]["sub"] == "last time was 135 × 5."
    assert f_kg["rows"][0]["segments"] == [("61×5", False), ("65×5", True)]
    # the album and recap styles: each lift's best set and the facts under the number, in kilograms too
    assert f_kg["ranked"][0]["top"] == "65×5" and f_kg["rows"][0]["top"] == "65×5"
    assert ("630 kg", "moved") in share_card._facts(f_kg) and ("630", "kg moved") in share_card._facts(f_kg, unit_in_label=True)
    assert ("1,392 lb", "moved") in share_card._facts(f_lb)
    plain ={**kg, "pr_count": 0, "pr_details": [], "exercises": [{**kg["exercises"][0], "pr": False}]}
    assert share_card.headline(plain)["value"] == "630 kg"
    assert share_card.headline({**plain, "unit": "lb"})["value"] == "1,392 lb"
    for style in share_card.STYLES:
        data, mime = share_card.render(style, kg, label="push day")
        assert data and mime.startswith("image/")
    # what is sent reads the person's unit by itself
    assert session_summary_text(ws.id).splitlines()[-1] == "630 kg total · 1 PR"
    assert share_send._load(session_id=ws.id).s["unit"] == "kg"
    _unit(client, tok, "lb")
    assert session_summary_text(ws.id).splitlines()[-1] == "1,392 lb total · 1 PR"
    assert "unit" not in share_send._load(session_id=ws.id).s


def test_rows_of_other_kinds_in_the_kilogram_summary(db, client, units_on, monkeypatch):
    from models import WorkoutSession
    from workouts.summary import summarize
    monkeypatch.setattr(config, "CARD_ROW_KINDS_ENABLED", True)
    u = make_user(db, name="Jo", onboarding_step=3, experience="none", equipment="bodyweight", goal="strength",
                  preferred_channel="imessage")
    ws, tok = _rows(u, HANG_DAY)
    st = _state(client, tok)
    for slug in ("weighted_pull_up", "dead_hang"):
        _post(client, tok, f"/card/api/set/{_ex(st, slug)['sets'][0]['id']}", done=True)
    client.post("/card/api/finish", headers=_auth(tok), json={})
    db.expire_all()
    row = db.get(WorkoutSession, ws.id)
    lb, kg = summarize(db, row), summarize(db, row, unit="kg")
    assert [e["texts"] for e in lb["exercises"]] == [["+35×5"], ["+20 · 10 s"]]
    assert [e["texts"] for e in kg["exercises"]] == [["+16×5"], ["+9 · 10 s"]]
    assert kg["lines"] == ["weighted pull-up — +16×5", "dead hang (20 mm edge) — +9 · 10 s"]
    assert (kg["volume"], kg["volume_lb"]) == (0, 0)


# ─── the coach's numbers stay pounds ─────────────────────────────────────────

def test_what_the_coach_is_handed_about_a_kilogram_card_is_in_pounds(db, client, units_on, no_sends):
    """Starting a session hands the coach the card's numbers in its tool result and writes the lines that go out in
    its voice. Its tools, and everything on file, are pounds: so are these, whatever the person's card reads."""
    from card_page import build_state, card_token
    from models import WorkoutSession
    from workouts import start, units
    u = make_user(db, name="Jo", **LIFTER)
    assert units.save(db, u, "kg")
    r = start.start_workout_session(u.id, "push")
    assert r["card"][0] == "bench press 135×5"
    tok = card_token(u.id, r["session_id"])
    assert _ex(_state(client, tok), "bench_press")["sets"][0]["planned_weight"] == 61.0      # their card: kilograms
    db.expire_all()
    ws = db.get(WorkoutSession, r["session_id"])
    in_pounds = build_state(db, ws, pounds=True)
    assert set(in_pounds) == STATE_KEYS - {"ok"} and _ex(in_pounds, "bench_press")["sets"][0]["planned_weight"] == 135
    assert build_state(db, ws)["unit"] == "kg"
    # the summary the coach's facts are built from is pounds too (workouts/review.py reads summarize() as it is)
    from workouts.summary import summarize
    assert "unit" not in summarize(db, ws)


# ─── nobody else's card changes ──────────────────────────────────────────────

def test_with_the_build_off_or_pounds_chosen_the_state_is_what_it_was(db, client, monkeypatch):
    """The same card read three ways: by the code with the build off (what the parent branch answers), with the
    build on and nothing chosen, and with the build on and pounds chosen. The last two add `unit` and `volume` and
    change nothing else."""
    assert config.CARD_UNITS_ENABLED is False
    u = make_user(db, name="Jo", **LIFTER)
    ws, tok = _push(u)
    ids = [s["id"] for s in _ex(_state(client, tok), "bench_press")["sets"]]
    _post(client, tok, f"/card/api/set/{ids[0]}", done=True)
    _post(client, tok, f"/card/api/set/{ids[1]}", done=True, actual_weight=137.5, actual_reps=4)
    off = _state(client, tok)
    assert set(off) == STATE_KEYS and off["volume_lb"] == 675 + 550
    assert client.post("/card/api/unit", headers=_auth(tok), json={"unit": "kg"}).status_code == 404
    monkeypatch.setattr(config, "CARD_UNITS_ENABLED", True)
    on = _state(client, tok)
    assert set(on) == STATE_KEYS | {"unit", "volume"} and (on["unit"], on["volume"]) == ("lb", on["volume_lb"])
    assert _strip(on, "unit", "volume") == _strip(off)
    chosen = _unit(client, tok, "lb")
    assert _strip(chosen, "unit", "volume") == _strip(off)
    # a weight sent by someone on pounds is stored as it was sent
    _post(client, tok, f"/card/api/set/{ids[2]}", done=True, actual_weight=61, actual_reps=5)
    assert _stored(ids[2]) == (135, 61)
    # kilograms were chosen and then the build went off for them: pounds again, key for key
    _unit(client, tok, "kg")
    assert _state(client, tok)["unit"] == "kg"
    monkeypatch.setattr(config, "CARD_UNITS_ENABLED", False)
    again = _state(client, tok)
    assert set(again) == STATE_KEYS and _ex(again, "bench_press")["sets"][0]["planned_weight"] == 135


def test_row_kinds_on_and_units_off_adds_only_the_slug_of_each_best(db, client, monkeypatch):
    import card_layout
    monkeypatch.setattr(config, "CARD_ROW_KINDS_ENABLED", True)
    u = make_user(db, name="Jo", onboarding_step=3, experience="none", equipment="bodyweight", goal="strength",
                  preferred_channel="imessage")
    ws, tok = _rows(u, HANG_DAY, when=_now() - timedelta(days=2))
    st = _state(client, tok)
    _post(client, tok, f"/card/api/set/{_ex(st, 'weighted_pull_up')['sets'][0]['id']}", done=True)
    client.post("/card/api/finish", headers=_auth(tok), json={})
    card_layout.save(u.id, their_words="put my pull ups on the card", benchmarks=["weighted pull-up"])
    ws2, tok2 = _rows(u, HANG_DAY)
    st2 = _state(client, tok2)
    assert "unit" not in st2 and "volume" not in st2
    assert st2["benchmarks"] == [{"slug": "weighted_pull_up", "label": "weighted pull-up", "best": "+35 × 5"}]
