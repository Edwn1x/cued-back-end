"""What a photo showed stays in the thread (photo_notes.py).

Production 2026-12-26, 11:29 pm (user 51). He sent a photo of a whole piece of chicken and said "Half of what I just
sent". Three minutes later he asked "Is that including what I just sent rn", meaning the piece in that photo. The
coach is shown a picture only on the turn it arrives; after that the thread said "[image attached]" and nothing
else. It could not look, guessed there was a newer photo, and asked him to resend.

  - after a turn that read a photo, one line saying what was in it is saved on their message
  - a later turn reads "[image attached: …]" where it read "[image attached]"
  - the note is written after the reply, by one small-model call, and a failure changes nothing
  - a photo without a note, and everything with the switch off, reads exactly as before
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import config
from tests.factories import make_user

IMG = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "QQ=="}}
NOTE = "One whole cooked chicken breast on a white plate, about the size of a palm; nothing else on the plate"


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(config, "PHOTO_NOTES_ENABLED", True)
    monkeypatch.setattr(config, "PHOTO_NOTE_WINDOW_MINUTES", 10)


class _Client:
    """Stands in for the small model: records what it was sent, answers with `text` (or raises)."""

    def __init__(self, text=NOTE, fail=False):
        self.text, self.fail, self.calls = text, fail, []
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        if self.fail:
            raise RuntimeError("down")

        class _Block:
            type = "text"
        b = _Block()
        b.text = self.text

        class _Resp:
            content = [b]
            usage = None
        return _Resp()


def _in(db, user, body, *, ago=timedelta(seconds=30), note=None):
    from models import Message
    m = Message(user_id=user.id, direction="in", body=body, message_type="freeform", channel="imessage",
                created_at=_utcnow() - ago, image_note=note)
    db.add(m)
    db.commit()
    return m.id


def _note(db, mid):
    from models import Message
    db.expire_all()
    return db.get(Message, mid).image_note


def test_the_note_is_written_on_their_photo_message_after_the_turn(db):
    import photo_notes
    user = make_user(db)
    older = _in(db, user, "[image attached]", ago=timedelta(minutes=9), note="A bowl of red spicy puffs")
    mid = _in(db, user, "[image attached]")
    _in(db, user, "Half of what I just sent", ago=timedelta(seconds=5))
    client = _Client()
    turn = {"photo_blocks": [IMG]}
    assert photo_notes.flush(user.id, turn, client=client) == NOTE
    assert _note(db, mid) == NOTE and _note(db, older) == "A bowl of red spicy puffs"
    assert "photo_blocks" not in turn, "the picture does not stay on the turn"
    sent = client.calls[0]["messages"][0]["content"]
    assert sent[0] == IMG and "cannot see it" in sent[-1]["text"]
    assert client.calls[0]["model"] == config.PHOTO_NOTE_MODEL
    assert photo_notes.flush(user.id, turn, client=client) is None and len(client.calls) == 1


def test_a_later_turn_reads_what_the_photo_showed(db):
    from agent_loop import build_loop_context
    from models import get_session, User
    user = make_user(db, onboarding_step=3)
    _in(db, user, "[image attached]", note=NOTE)
    _in(db, user, "Is that including what I just sent rn", ago=timedelta(seconds=2))
    s = get_session()
    try:
        ctx = build_loop_context(s.get(User, user.id), s)
    finally:
        s.close()
    assert f"[image attached: {NOTE}]" in ctx
    assert "[image attached]" not in ctx.split("## RECENT CONVERSATION", 1)[1]


def test_a_photo_with_no_note_and_a_caption_read_as_they_did(db):
    import photo_notes
    assert photo_notes.shown("[image attached]", None) == "[image attached]"
    assert photo_notes.shown("is this ok [image attached]", "A protein bar, Barebells salty peanut, 55 g") == \
        "is this ok [image attached: A protein bar, Barebells salty peanut, 55 g]"


def test_several_photos_get_one_note_that_says_which_is_which(db):
    import photo_notes
    user = make_user(db)
    mid = _in(db, user, "[image attached]")
    client = _Client("photo 1: front of a Chobani vanilla yogurt cup, 150 g; photo 2: its nutrition label")
    assert photo_notes.flush(user.id, {"photo_blocks": [IMG, IMG]}, client=client)
    assert _note(db, mid).startswith("photo 1:")
    assert "photo 1: …; photo 2: …" in client.calls[0]["messages"][0]["content"][-1]["text"]
    assert client.calls[0]["messages"][0]["content"][:2] == [IMG, IMG]


def test_square_brackets_in_the_note_cannot_close_the_marker(db):
    import photo_notes
    note = photo_notes.describe([IMG], client=_Client("A label that reads [new] Fairlife 42g.\n"))
    assert note == "A label that reads (new) Fairlife 42g"
    assert photo_notes.shown("[image attached]", note) == "[image attached: A label that reads (new) Fairlife 42g]"


def test_a_failed_read_changes_nothing(db):
    import photo_notes
    user = make_user(db)
    mid = _in(db, user, "[image attached]")
    assert photo_notes.flush(user.id, {"photo_blocks": [IMG]}, client=_Client(fail=True)) is None
    assert photo_notes.flush(user.id, {"photo_blocks": [IMG]}, client=_Client("   ")) is None
    assert _note(db, mid) is None


def test_no_photo_message_in_the_window_means_no_call(db):
    import photo_notes
    user = make_user(db)
    _in(db, user, "[image attached]", ago=timedelta(minutes=25))
    _in(db, user, "just words")
    client = _Client()
    assert photo_notes.flush(user.id, {"photo_blocks": [IMG]}, client=client) is None and client.calls == []
    assert photo_notes.flush(user.id, {}, client=client) is None and client.calls == []


def test_the_photos_are_held_on_the_turn_only_when_switched_on(db, monkeypatch):
    import photo_notes
    from agent_tools import begin_turn, pop_turn_state
    user = make_user(db)
    begin_turn(user.id)
    photo_notes.hold(user.id, [IMG])
    assert pop_turn_state(user.id).get("photo_blocks") == [IMG]
    monkeypatch.setattr(config, "PHOTO_NOTES_ENABLED", False)
    begin_turn(user.id)
    photo_notes.hold(user.id, [IMG])
    assert "photo_blocks" not in pop_turn_state(user.id)


def test_switched_off_the_thread_reads_as_before(db, monkeypatch):
    import photo_notes
    monkeypatch.setattr(config, "PHOTO_NOTES_ENABLED", False)
    user = make_user(db)
    mid = _in(db, user, "[image attached]")
    client = _Client()
    assert photo_notes.flush(user.id, {"photo_blocks": [IMG]}, client=client) is None and client.calls == []
    assert _note(db, mid) is None
    assert photo_notes.shown("[image attached]", NOTE) == "[image attached]"


def test_the_column_is_added_by_the_migration():
    import migrate
    src = open(migrate.__file__).read()
    assert "ALTER TABLE messages ADD COLUMN IF NOT EXISTS image_note TEXT" in src
