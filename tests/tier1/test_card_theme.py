"""Card pictures in the phone's own light or dark (card_theme.py, founder first: CARD_THEME_ENABLED).

A page of ours that opens on their phone says which appearance it sees: the workout card on the site in an
X-Color-Scheme header, a tapped stat card page in one POST. The stat, plan and progress pictures are then drawn to match.
Off the trial list nothing is kept and every picture stays the dark one it always was.
"""
from __future__ import annotations

import hashlib
import io

import pytest
from PIL import Image

import config
import trial
from tests.factories import make_user

WEEK = {"kind": "week", "label": "next 5 days", "week": [
    {"dow": "tue", "today": True, "items": [{"text": "bio", "tone": "exam"}, {"text": "pull", "tone": "lift"}], "more": 0},
    {"dow": "wed", "items": [], "more": 0}]}


@pytest.fixture
def pair(db, monkeypatch):
    monkeypatch.setattr(config, "CARD_THEME_ENABLED", False)
    me = make_user(db, name="ed", onboarding_step=3)
    other = make_user(db, name="sam", onboarding_step=3)
    monkeypatch.setattr(config, "PERSON_FIRST_TRIAL_USER_IDS", frozenset({me.id}))
    return me, other


def _corner(png: bytes):
    return Image.open(io.BytesIO(png)).convert("RGB").getpixel((2, 2))


def test_the_picture_is_dark_by_default_and_light_when_asked():
    from stat_card_image import render_png, render_jpeg, DARK, LIGHT
    assert _corner(render_png(WEEK)) == DARK.BG
    assert render_png(WEEK) == render_png(WEEK, theme="dark")
    assert _corner(render_png(WEEK, theme="light")) == LIGHT.BG
    assert render_jpeg(WEEK, theme="light")[:2] == b"\xff\xd8"
    assert render_png(WEEK, theme="sepia") == render_png(WEEK)          # an unknown name is the dark one


def test_a_light_render_does_not_leak_into_the_next_dark_one():
    from stat_card_image import render_png
    before = hashlib.sha256(render_png(WEEK)).hexdigest()
    render_png(WEEK, theme="light")
    assert hashlib.sha256(render_png(WEEK)).hexdigest() == before


def test_on_the_list_the_phone_seen_is_kept_and_used(pair):
    import card_theme
    me, _ = pair
    assert card_theme.theme_for(me.id) == "dark"                       # nothing seen yet
    assert card_theme.note_scheme(me.id, "light", via="test")
    assert card_theme.theme_for(me.id) == "light"
    assert not card_theme.note_scheme(me.id, "light")                   # unchanged: no write
    assert not card_theme.note_scheme(me.id, "purple")
    assert card_theme.note_scheme(me.id, "DARK ")
    assert card_theme.theme_for(me.id) == "dark"


def test_off_the_list_nothing_is_kept_and_it_stays_dark(pair, db):
    import card_theme
    from models import User
    _, other = pair
    assert not card_theme.note_scheme(other.id, "light")
    db.expire_all()
    assert db.get(User, other.id).card_theme is None
    other_row = db.get(User, other.id)
    other_row.card_theme = "light"                                      # even if one were there
    db.commit()
    assert card_theme.theme_for(other.id) == "dark"


def test_the_send_draws_in_their_theme(pair, monkeypatch):
    import card_theme, stat_cards, stat_card_image
    me, other = pair
    card_theme.note_scheme(me.id, "light")
    seen = []
    monkeypatch.setattr(stat_card_image, "render_jpeg", lambda state, theme=None: seen.append(theme) or b"\xff\xd8x")
    stat_cards._card_args("image", WEEK, theme=stat_cards._theme(me.id))
    stat_cards._card_args("image", WEEK, theme=stat_cards._theme(other.id))
    assert seen == ["light", "dark"]


def test_the_workout_card_header_is_read(pair, db, client):
    import card_page
    from datetime import datetime, timezone
    from models import User, WorkoutSession
    me, other = pair
    for u in (me, other):
        ws = WorkoutSession(user_id=u.id, date=datetime.now(timezone.utc).replace(tzinfo=None), template_key="push",
                            status="planned")
        db.add(ws)
        db.commit()
        tok = card_page.card_token(u.id, ws.id)
        r = client.get("/card/api/session", headers={"Authorization": f"Bearer {tok}", "X-Color-Scheme": "light"})
        assert r.status_code == 200
    db.expire_all()
    assert db.get(User, me.id).card_theme == "light"
    assert db.get(User, other.id).card_theme is None


def test_the_stat_page_asks_the_phone_only_on_the_list(pair, client, monkeypatch):
    import stat_cards
    from models import User
    me, other = pair
    monkeypatch.setattr(stat_cards, "build_state", lambda kind, uid, **kw: {**WEEK, "caption": "x", "subcaption": "y",
                                                                           "available": True})
    mine = client.get(f"/card/stat/week?t={stat_cards.stat_token('week', me.id)}").get_data(as_text=True)
    theirs = client.get(f"/card/stat/week?t={stat_cards.stat_token('week', other.id)}").get_data(as_text=True)
    assert "prefers-color-scheme: dark)\").matches" in mine and "/card/stat/week/scheme?t=" in mine
    assert "/scheme?t=" not in theirs
    r = client.post(f"/card/stat/week/scheme?t={stat_cards.stat_token('week', me.id)}", json={"scheme": "light"})
    assert r.status_code == 204
    assert client.post("/card/stat/week/scheme?t=bad", json={"scheme": "light"}).status_code == 401
    from models import get_session
    s = get_session()
    try:
        assert s.get(User, me.id).card_theme == "light"
    finally:
        s.close()


def test_the_switch_is_founder_first():
    assert "CARD_THEME_ENABLED" in trial.SWITCHES and "CARD_THEME_ENABLED" not in trial.ON_FOR_EVERYONE
