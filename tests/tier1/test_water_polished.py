"""The polished water stickers (water_gif.py, static/water/polished/*.png — founder 2026-11-05:
60% size, fully transparent, "i like them all"). Animated PNG, iMessage only, behind
config.WATER_STICKER_SET: "sketch" (default, nothing changes) | "polished" | "both"."""
import os
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from zoneinfo import ZoneInfo

import pytest

from tests.factories import make_user
from tests.tier1.test_water_gif import (  # noqa: F401 — fixtures
    _no_model, _out, _water_row, attachment_ok, gif_on, imessage_on, mms_ok, sidecar_text_ok,
)

PNG_SIG = b"\x89PNG\r\n\x1a\n"
PTZ = ZoneInfo("America/Los_Angeles")


@pytest.fixture
def polished(monkeypatch):
    import config
    monkeypatch.setattr(config, "WATER_STICKER_SET", "polished")


def _row(count, uid=7):
    return NS(sent_count=count, user_id=uid, source="offer", text="drink water", every_hours=3)


# ─── the setting ─────────────────────────────────────────────────────────────────

def test_the_default_set_is_the_sketch_loops_so_a_deploy_changes_nothing():
    import config
    from water_gif import gif_files, pick_gif
    assert config.WATER_STICKER_SET == "sketch"
    picks = {pick_gif(_row(c), 7, channel="imessage") for c in range(60)}
    assert picks and picks <= set(gif_files())


def test_polished_set_is_the_whole_pool_for_an_imessage_user(polished):
    from water_gif import pick_gif, polished_files
    picks = [pick_gif(_row(c), 51, channel="imessage") for c in range(200)]
    assert set(picks) == set(polished_files()), "every polished file rotates in, nothing else"
    assert all(a != b for a, b in zip(picks, picks[1:])), "never the same file twice in a row"


def test_an_sms_user_keeps_the_gif_loops_whatever_the_setting(polished):
    from water_gif import gif_files, pick_gif
    for channel in ("sms", None):
        picks = {pick_gif(_row(c), 51, channel=channel) for c in range(60)}
        assert picks and picks <= set(gif_files())


def test_both_shuffles_the_two_sets_together_and_the_bed_loop_still_keeps_to_the_evening(db, monkeypatch):
    import config
    from water_gif import BED_GIF_HINT, gif_files, pick_gif, polished_files
    monkeypatch.setattr(config, "WATER_STICKER_SET", "both")
    u = make_user(db, sleep_time="23:00")
    afternoon = datetime(2026, 10, 28, 17, 5, tzinfo=PTZ).astimezone(timezone.utc).replace(tzinfo=None)
    picks = {pick_gif(_row(c, u.id), u.id, user=u, now=afternoon, channel="imessage") for c in range(400)}
    assert picks & set(gif_files()) and picks & set(polished_files())
    assert not any(BED_GIF_HINT in p for p in picks)


def test_polished_asked_for_but_missing_falls_back_to_the_gifs(polished, monkeypatch):
    import water_gif
    monkeypatch.setattr(water_gif, "polished_files", lambda: [])
    picks = {water_gif.pick_gif(_row(c), 7, channel="imessage") for c in range(20)}
    assert picks and picks <= set(water_gif.gif_files())


# ─── a real ping ─────────────────────────────────────────────────────────────────

def test_an_imessage_ping_goes_out_as_an_animated_png_with_its_own_mime(db, gif_on, imessage_on, attachment_ok,
                                                                        sidecar_text_ok, anthropic_stub, polished):
    from models import Reminder
    from reminders import fire_due
    from water_gif import MARKER, polished_files
    _no_model(anthropic_stub)
    u = make_user(db, preferred_channel="imessage")
    row = _water_row(db, u)
    for _ in range(5):
        db.expire_all()
        row = db.get(Reminder, row.id)
        assert fire_due(now=row.fire_at) == 1
    names = [c[2] for c in attachment_ok]
    assert len(names) == 5 and all(a != b for a, b in zip(names, names[1:]))
    assert set(names) <= {os.path.basename(f) for f in polished_files()}, "the bubble's file name carries no folder"
    for _, data, name, mime in attachment_ok:
        assert name.endswith(".png") and mime == "image/png" and data[:8] == PNG_SIG
    rows = [m for m in _out(db, u.id) if m.body == MARKER]
    assert len(rows) == 5 and {(m.message_type, m.channel) for m in rows} == {("water_reminder", "imessage")}


def test_an_sms_ping_is_still_the_gif_over_mms(db, gif_on, mms_ok, anthropic_stub, polished):
    from reminders import fire_due
    _no_model(anthropic_stub)
    u = make_user(db)
    row = _water_row(db, u)
    assert fire_due(now=row.fire_at) == 1
    assert len(mms_ok) == 1 and mms_ok[0][1].endswith(".gif") and "/polished/" not in mms_ok[0][1]


# ─── admin preview ───────────────────────────────────────────────────────────────

def test_admin_preview_sends_the_polished_set_in_order_or_one_by_name(db, client, imessage_on, attachment_ok, monkeypatch):
    import time
    from water_gif import polished_files
    monkeypatch.setattr(time, "sleep", lambda s: None)
    u = make_user(db, preferred_channel="imessage")
    r = client.post("/admin/water-gif/send", data={"user_id": str(u.id), "name": "polished"})
    assert r.status_code == 200 and r.get_json()["sent"] == polished_files()
    assert [c[3] for c in attachment_ok] == ["image/png"] * len(polished_files())
    one = polished_files()[0]
    r = client.post("/admin/water-gif/send", data={"user_id": str(u.id), "name": one})
    assert r.status_code == 200 and r.get_json()["sent"] == [one]
    assert {m.message_type for m in _out(db, u.id)} == {"admin"}


def test_admin_preview_all_is_still_only_the_gifs_and_unknown_lists_both_sets(db, client, mms_ok, monkeypatch):
    import time
    from water_gif import clay_files, gif_files, polished_files
    monkeypatch.setattr(time, "sleep", lambda s: None)
    u = make_user(db)
    assert client.post("/admin/water-gif/send", data={"user_id": str(u.id), "name": "all"}).get_json()["sent"] == gif_files()
    r = client.post("/admin/water-gif/send", data={"user_id": str(u.id), "name": "polished/nope.png"})
    assert r.status_code == 404
    assert r.get_json()["available"] == gif_files() + polished_files() + clay_files(".png") + clay_files(".gif")


# ─── the files ───────────────────────────────────────────────────────────────────

def test_the_seven_are_there_animated_transparent_and_sized_to_land_at_sixty_percent(client):
    from PIL import Image
    from water_gif import GIF_DIR, polished_files
    names = polished_files()
    assert [os.path.basename(n) for n in names] == [
        "water-glass.png", "water-logo-drip.png", "water-mascot.png", "water-porthole.png",
        "water-ring.png", "water-ripple.png", "water-type.png"]
    for name in names:
        path = os.path.join(GIF_DIR, name)
        assert os.path.getsize(path) < 1_000_000
        im = Image.open(path)
        assert getattr(im, "is_animated", False) and im.n_frames >= 10, name
        assert im.size == (640, 384), "art 384 wide on a 640 canvas = 60% of the bubble width"
        seen = 0
        for i in range(0, im.n_frames, max(1, im.n_frames // 6)):
            im.seek(i)
            alpha = im.convert("RGBA").getchannel("A")
            assert alpha.getpixel((0, 0)) == 0 and alpha.getpixel((639, 0)) == 0, "no card: the corners are clear"
            box = alpha.getbbox()
            if box:
                seen += 1
                assert box[2] <= 384, f"{name}: art stays in the left 60%"
        assert seen, f"{name}: something is drawn"
        r = client.get(f"/static/water/{name}")
        assert r.status_code == 200 and r.mimetype == "image/png" and r.data[:8] == PNG_SIG


def test_a_polished_sticker_goes_out_alone(db, gif_on, imessage_on, attachment_ok, sidecar_text_ok, anthropic_stub,
                                          polished):
    """The one-time "new sticker drop!" line is gone (founder 2026-12-13): it was for people moving
    off the old stickers, and it kept going out to a plain-voice user whose copy was capitalised."""
    from models import Reminder
    from reminders import fire_due, is_water_ack
    from water_gif import MARKER
    _no_model(anthropic_stub)
    u = make_user(db, preferred_channel="imessage")
    row = _water_row(db, u)
    for _ in range(3):
        db.expire_all()
        row = db.get(Reminder, row.id)
        assert fire_due(now=row.fire_at) == 1
    assert sidecar_text_ok == []
    assert [(m.message_type, m.body) for m in _out(db, u.id)] == [("water_reminder", MARKER)] * 3
    assert is_water_ack(u.id, "👍") is True
