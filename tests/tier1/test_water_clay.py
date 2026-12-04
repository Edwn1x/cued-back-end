"""The clay-mascot water stickers (water_gif.py, static/water/clay/ — founder 2026-11-29: "we
need to update them with how our actual final mascot design looks like"). Four loops of the
clay figure, each as an animated PNG (iMessage) and a GIF (SMS), behind
config.WATER_STICKER_SET: "clay" = these alone; "clay+polished" = these plus the polished
stickers that are not the old mascot. The sketch loops and the polished 3D ball are the old
mascot and never go out next to the new one."""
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
FOUR = ["bottle", "sip", "sleepy", "thirsty"]


@pytest.fixture
def clay(monkeypatch):
    import config
    monkeypatch.setattr(config, "WATER_STICKER_SET", "clay")


def _row(count, uid=7):
    return NS(sent_count=count, user_id=uid, source="offer", text="drink water", every_hours=3)


# ─── the setting ─────────────────────────────────────────────────────────────────

def test_clay_is_the_whole_pool_as_animated_pngs_for_an_imessage_user(clay):
    from water_gif import clay_files, pick_gif
    assert clay_files(".png") == [f"clay/water-clay-{n}.png" for n in FOUR]
    picks = [pick_gif(_row(c), 51, channel="imessage") for c in range(200)]
    assert set(picks) == set(clay_files(".png")), "all four rotate in, and nothing of the old mascot"
    assert all(a != b for a, b in zip(picks, picks[1:])), "never the same file twice in a row"


def test_clay_is_the_whole_pool_as_gifs_for_an_sms_user(clay):
    from water_gif import clay_files, pick_gif
    assert clay_files(".gif") == [f"clay/water-clay-{n}.gif" for n in FOUR]
    for channel in ("sms", None):
        picks = {pick_gif(_row(c), 51, channel=channel) for c in range(200)}
        assert picks == set(clay_files(".gif")), "the old sketch mascot is gone for SMS too"


@pytest.mark.parametrize("setting", ["clay+polished", "polished, clay", "clay+both"])
def test_clay_with_polished_keeps_the_six_that_are_not_a_mascot(monkeypatch, setting):
    import config
    from water_gif import OLD_MASCOT_POLISHED, clay_files, gif_files, pick_gif, polished_files
    monkeypatch.setattr(config, "WATER_STICKER_SET", setting)
    assert OLD_MASCOT_POLISHED in polished_files()
    picks = {pick_gif(_row(c), 51, channel="imessage") for c in range(600)}
    assert picks == set(clay_files(".png")) | (set(polished_files()) - {OLD_MASCOT_POLISHED})
    assert not picks & set(gif_files()), "the sketch loops are the old mascot — never mixed in"
    sms = {pick_gif(_row(c), 51, channel="sms") for c in range(200)}
    assert sms == set(clay_files(".gif")), "the polished set is iMessage-only, as before"


def test_the_older_settings_mean_what_they_always_did(monkeypatch):
    import config
    from water_gif import _pool, gif_files, polished_files
    for setting, imessage, sms in [
        ("sketch", gif_files(), gif_files()),
        ("polished", polished_files(), gif_files()),
        ("both", gif_files() + polished_files(), gif_files()),
        ("nonsense", gif_files(), gif_files()),
        ("", gif_files(), gif_files()),
    ]:
        monkeypatch.setattr(config, "WATER_STICKER_SET", setting)
        assert _pool("imessage") == imessage and _pool("sms") == sms and _pool(None) == sms, setting


def test_the_clay_bed_loop_keeps_to_the_evening(db, clay):
    from water_gif import BED_GIF_HINT, clay_files, pick_gif
    u = make_user(db, sleep_time="23:00")
    afternoon = datetime(2026, 11, 30, 15, 0, tzinfo=PTZ).astimezone(timezone.utc).replace(tzinfo=None)
    night = datetime(2026, 11, 30, 21, 30, tzinfo=PTZ).astimezone(timezone.utc).replace(tzinfo=None)
    day = {pick_gif(_row(c, u.id), u.id, user=u, now=afternoon, channel="imessage") for c in range(200)}
    assert day == {f for f in clay_files(".png") if BED_GIF_HINT not in f} and len(day) == 3
    late = {pick_gif(_row(c, u.id), u.id, user=u, now=night, channel="imessage") for c in range(200)}
    assert late == set(clay_files(".png")), "the yawn-and-doze loop joins the draw near bedtime"


def test_clay_asked_for_but_missing_falls_back_to_the_gif_loops(clay, monkeypatch):
    import water_gif
    monkeypatch.setattr(water_gif, "clay_files", lambda ext=".png": [])
    for channel in ("imessage", "sms"):
        picks = {water_gif.pick_gif(_row(c), 7, channel=channel) for c in range(20)}
        assert picks and picks <= set(water_gif.gif_files())


# ─── a real ping ─────────────────────────────────────────────────────────────────

def test_an_imessage_ping_is_a_clay_png_and_carries_no_sticker_drop_line(db, gif_on, imessage_on, attachment_ok,
                                                                        sidecar_text_ok, anthropic_stub, clay):
    from models import Reminder
    from reminders import fire_due, is_water_ack
    from water_gif import MARKER, clay_files
    _no_model(anthropic_stub)
    u = make_user(db, preferred_channel="imessage")
    row = _water_row(db, u)
    for _ in range(4):
        db.expire_all()
        row = db.get(Reminder, row.id)
        assert fire_due(now=row.fire_at) == 1
    names = [c[2] for c in attachment_ok]
    assert len(names) == 4 and all(a != b for a, b in zip(names, names[1:]))
    assert set(names) <= {os.path.basename(f) for f in clay_files(".png")}
    for _, data, name, mime in attachment_ok:
        assert name.startswith("water-clay-") and mime == "image/png" and data[:8] == PNG_SIG
    rows = _out(db, u.id)
    assert [(m.message_type, m.body, m.channel) for m in rows] == [("water_reminder", MARKER, "imessage")] * 4
    assert sidecar_text_ok == [], "the 'new sticker drop!' line belongs to the polished set's first sticker only"
    assert is_water_ack(u.id, "👍") is True


def test_an_sms_ping_is_the_clay_gif_over_mms(db, gif_on, mms_ok, anthropic_stub, clay):
    from reminders import fire_due
    _no_model(anthropic_stub)
    u = make_user(db)
    row = _water_row(db, u)
    assert fire_due(now=row.fire_at) == 1
    assert len(mms_ok) == 1
    url = mms_ok[0][1]
    assert "/static/water/clay/water-clay-" in url and url.endswith(".gif")


# ─── admin preview ───────────────────────────────────────────────────────────────

def test_admin_preview_sends_the_clay_set_in_the_users_format_or_one_by_name(db, client, imessage_on, attachment_ok,
                                                                            mms_ok, monkeypatch):
    import time
    from water_gif import clay_files
    monkeypatch.setattr(time, "sleep", lambda s: None)
    u = make_user(db, preferred_channel="imessage")
    r = client.post("/admin/water-gif/send", data={"user_id": str(u.id), "name": "clay"})
    assert r.status_code == 200 and r.get_json()["sent"] == clay_files(".png")
    assert [c[3] for c in attachment_ok] == ["image/png"] * 4
    one = clay_files(".png")[1]
    r = client.post("/admin/water-gif/send", data={"user_id": str(u.id), "name": one})
    assert r.status_code == 200 and r.get_json()["sent"] == [one]
    assert {m.message_type for m in _out(db, u.id)} == {"admin"}
    s = make_user(db)
    r = client.post("/admin/water-gif/send", data={"user_id": str(s.id), "name": "clay"})
    assert r.status_code == 200 and r.get_json()["sent"] == clay_files(".gif")
    assert [c[1].rsplit("/", 1)[1] for c in mms_ok] == [os.path.basename(f) for f in clay_files(".gif")]


# ─── the files ───────────────────────────────────────────────────────────────────

def test_the_four_pngs_are_animated_transparent_and_laid_out_like_the_polished_set(client):
    from PIL import Image
    from water_gif import GIF_DIR, clay_files
    for name in clay_files(".png"):
        path = os.path.join(GIF_DIR, name)
        assert os.path.getsize(path) < 2_000_000, name
        im = Image.open(path)
        assert getattr(im, "is_animated", False) and im.n_frames >= 30, name
        assert im.size == (640, 384), "art 384 wide on a 640 canvas = 60% of the bubble width"
        assert im.info.get("loop") == 0, "loops forever"
        for i in range(0, im.n_frames, max(1, im.n_frames // 8)):
            im.seek(i)
            alpha = im.convert("RGBA").getchannel("A")
            for corner in [(0, 0), (639, 0), (0, 383), (639, 383), (383, 0)]:
                assert alpha.getpixel(corner) == 0, f"{name}: no card — the figure is cut off its backdrop"
            box = alpha.getbbox()
            assert box and box[2] <= 384, f"{name}: the figure is there and stays in the left 60%"
            solid = sum(alpha.histogram()[201:])
            assert solid > 12_000, f"{name} frame {i}: the figure is solid, not a ghost"
        r = client.get(f"/static/water/{name}")
        assert r.status_code == 200 and r.mimetype == "image/png" and r.data[:8] == PNG_SIG


def test_the_four_gifs_are_animated_and_mms_sized(client):
    from PIL import Image
    from water_gif import GIF_DIR, clay_files
    for name in clay_files(".gif"):
        path = os.path.join(GIF_DIR, name)
        assert os.path.getsize(path) < 1_000_000, f"{name}: MMS-friendly"
        im = Image.open(path)
        assert getattr(im, "is_animated", False) and im.n_frames >= 20, name
        assert im.size[0] == im.size[1], "a square card"
        r = client.get(f"/static/water/{name}")
        assert r.status_code == 200 and r.mimetype == "image/gif" and r.data[:4] == b"GIF8"
