""""Show in English" on the admin person page (admin_translate.py).

Some people switch the coach to another language; the founder reads their threads in the admin console and needs
them in English. A click translates the texts that have none yet, once each; ?en=1 shows the English with a
"translated" tag and the original one tap away. Without ?en=1 the bubbles are as sent.
"""
from __future__ import annotations

import base64
import json

import pytest

import config
from tests.factories import make_user

ZH_IN = "我今天练了腿，现在很累"
ZH_IN_EN = "I trained legs today and I am really tired now"
EN_OUT = "Nice work. Eat some protein and sleep early tonight."
ZH_OUT = "明天休息一天吧"
ZH_OUT_EN = "Take a rest day tomorrow"
TABLE = {ZH_IN: ZH_IN_EN, ZH_OUT: ZH_OUT_EN, "早上好": "Good morning"}


@pytest.fixture(autouse=True)
def _open_admin(monkeypatch):
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "", raising=False)


def _items(kw) -> list:
    prompt = kw["messages"][0]["content"]
    start = prompt.index("Messages:\n") + len("Messages:\n")
    return json.loads(prompt[start:prompt.index("\n\nAnswer with one")])


def _model(anthropic_stub):
    """The cheap model: English for the texts in TABLE, already_english for the rest. Records what it was asked."""
    asked = []

    def reply(kw):
        items = _items(kw)
        asked.append({"model": kw["model"], "items": items, "output_config": kw.get("output_config")})
        out = []
        for it in items:
            if it["text"] in TABLE:
                out.append({"id": it["id"], "english": TABLE[it["text"]], "already_english": False})
            else:
                out.append({"id": it["id"], "english": "", "already_english": True})
        return json.dumps({"items": out}, ensure_ascii=False)              # the structured-outputs shape
    anthropic_stub.reply_with(reply)
    return asked


def _msg(db, u, direction, body, mtype="freeform"):
    from models import Message
    m = Message(user_id=u.id, direction=direction, body=body, message_type=mtype)
    db.add(m)
    db.commit()
    return m


def _thread(db):
    u = make_user(db, name="Tester")
    a = _msg(db, u, "in", ZH_IN)
    b = _msg(db, u, "out", EN_OUT)
    c = _msg(db, u, "in", "[image attached]")
    d = _msg(db, u, "out", ZH_OUT)
    return u, a, b, c, d


def _rows(db):
    from models import MessageTranslation
    db.expire_all()
    return {r.message_id: r for r in db.query(MessageTranslation).all()}


def test_a_click_translates_the_thread_and_the_page_shows_it_tagged(db, client, anthropic_stub):
    from models import TokenUsage
    asked = _model(anthropic_stub)
    u, a, b, c, d = _thread(db)

    r = client.post(f"/admin/user/{u.id}/translate")
    assert r.status_code == 302
    assert r.headers["Location"].endswith(f"/admin/user/{u.id}?en=1#conversation")

    # One call to the cheap model, both directions, the placeholder left out, newest first.
    assert len(asked) == 1 and asked[0]["model"] == config.ADMIN_TRANSLATE_MODEL == "claude-haiku-5-5"
    # The answer's shape is enforced by the API (structured outputs), at low effort.
    oc = asked[0]["output_config"]
    assert oc["effort"] == "low" and oc["format"]["type"] == "json_schema"
    item = oc["format"]["schema"]["properties"]["items"]["items"]
    assert item["required"] == ["id", "english", "already_english"] and item["additionalProperties"] is False
    assert [it["id"] for it in asked[0]["items"]] == [d.id, b.id, a.id]
    rows = _rows(db)
    assert set(rows) == {a.id, b.id, d.id}
    assert rows[a.id].english == ZH_IN_EN and rows[a.id].is_english is False
    assert rows[d.id].english == ZH_OUT_EN
    assert rows[b.id].is_english is True and rows[b.id].english is None

    # Its own site, on no person: never counted as the coach's spend on them.
    usage = db.query(TokenUsage).filter(TokenUsage.site == "admin.translate").all()
    assert len(usage) == 1 and usage[0].user_id is None

    html = client.get(f"/admin/user/{u.id}?en=1").get_data(as_text=True)
    assert ZH_IN_EN in html and ZH_OUT_EN in html
    assert html.count('<span class="tr">translated</span>') == 2
    assert f'{ZH_IN_EN}<details class="orig"><summary>original</summary>{ZH_IN}</details>' in html
    assert f'<div class="bubble out">{EN_OUT}</div>' in html            # English as sent, no tag
    assert "2 texts translated" in html and "not yet" not in html
    assert "Show as sent" in html


def test_english_texts_are_marked_once_and_never_sent_again(db, client, anthropic_stub):
    asked = _model(anthropic_stub)
    u, a, b, c, d = _thread(db)
    client.post(f"/admin/user/{u.id}/translate")
    assert len(asked) == 1

    # Nothing new: no call at all.
    client.post(f"/admin/user/{u.id}/translate")
    assert len(asked) == 1

    # A new text: only it goes.
    e = _msg(db, u, "in", "早上好")
    html = client.get(f"/admin/user/{u.id}?en=1").get_data(as_text=True)
    assert "1 not yet" in html and "Translate the rest" in html
    client.post(f"/admin/user/{u.id}/translate")
    assert len(asked) == 2 and [it["id"] for it in asked[1]["items"]] == [e.id]
    assert _rows(db)[e.id].english == "Good morning"


def test_a_text_edited_after_its_translation_is_translated_again(db, client, anthropic_stub):
    from models import Message
    asked = _model(anthropic_stub)
    u, a, b, c, d = _thread(db)
    client.post(f"/admin/user/{u.id}/translate")
    m = db.get(Message, d.id)
    m.body = "早上好"
    db.commit()
    html = client.get(f"/admin/user/{u.id}?en=1").get_data(as_text=True)
    assert ZH_OUT_EN not in html and "1 not yet" in html                # the old English is not shown for the new words
    client.post(f"/admin/user/{u.id}/translate")
    assert [it["id"] for it in asked[1]["items"]] == [d.id]
    assert _rows(db)[d.id].english == "Good morning"


def test_without_en_the_bubbles_are_as_sent(db, client, anthropic_stub):
    _model(anthropic_stub)
    u, a, b, c, d = _thread(db)
    client.post(f"/admin/user/{u.id}/translate")
    assert len(_rows(db)) == 3

    html = client.get(f"/admin/user/{u.id}").get_data(as_text=True)
    assert f'<div class="bubble in">{ZH_IN}</div>' in html
    assert f'<div class="bubble out">{ZH_OUT}</div>' in html
    assert ZH_IN_EN not in html and ZH_OUT_EN not in html
    assert '<span class="tr">' not in html and '<details class="orig">' not in html
    assert "Show in English" in html


def test_a_batch_is_split_and_a_failed_call_never_breaks_the_page(db, client, anthropic_stub, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_TRANSLATE_BATCH", 10)
    u, a, b, c, d = _thread(db)
    calls = []

    def broken(kw):
        calls.append(len(_items(kw)))
        if len(calls) == 1:
            return "sorry, here is the translation: {not json"
        raise RuntimeError("model down")
    anthropic_stub.reply_with(broken)

    r = client.post(f"/admin/user/{u.id}/translate")
    assert r.status_code == 302
    assert calls == [3, 1, 2]                                             # the whole batch, then its two halves
    assert _rows(db) == {}
    html = client.get(f"/admin/user/{u.id}?en=1").get_data(as_text=True)
    assert "0 texts translated, 3 not yet" in html and f'<div class="bubble in">{ZH_IN}</div>' in html


def test_the_route_sits_behind_the_admin_password(db, client, anthropic_stub, monkeypatch):
    asked = _model(anthropic_stub)
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "s3cret")
    u, *_ = _thread(db)
    assert client.post(f"/admin/user/{u.id}/translate").status_code == 401
    assert asked == [] and _rows(db) == {}
    hdr = {"Authorization": "Basic " + base64.b64encode(b"admin:s3cret").decode()}
    assert client.post(f"/admin/user/{u.id}/translate", headers=hdr).status_code == 302
    assert len(asked) == 1 and len(_rows(db)) == 3


def test_translations_go_with_their_message_and_their_person(db, client, anthropic_stub, monkeypatch):
    import photon
    from models import Message
    monkeypatch.setattr(photon, "deprovision_user", lambda pid: True)
    _model(anthropic_stub)
    u, a, b, c, d = _thread(db)
    client.post(f"/admin/user/{u.id}/translate")
    assert set(_rows(db)) == {a.id, b.id, d.id}

    db.query(Message).filter(Message.id == a.id).delete(synchronize_session=False)
    db.commit()
    assert set(_rows(db)) == {b.id, d.id}

    r = client.post(f"/admin/user/{u.id}/delete-forever", json={"confirm": "DELETE"})
    assert r.status_code == 200
    assert _rows(db) == {}


def test_placeholders_and_wordless_texts_are_not_sent_but_polls_are():
    import admin_translate as t
    assert not t.translatable("[image attached]") and not t.translatable("[week card]")
    assert not t.translatable("") and not t.translatable("185") and not t.translatable("👍")
    assert t.translatable('[poll "今天练什么": 腿 / 胸]')
    assert t.translatable("[image attached] 这是午饭")


def test_the_migration_makes_the_table_with_its_cascade(db):
    from sqlalchemy import inspect, text
    import migrate
    import models
    db.close()
    with models.engine.begin() as conn:
        conn.execute(text("DROP TABLE message_translations"))
    migrate.run_migrations()
    migrate.run_migrations()                                              # twice: idempotent
    cols = {c["name"] for c in inspect(models.engine).get_columns("message_translations")}
    assert {"message_id", "english", "is_english", "source_hash", "model", "created_at"} <= cols
    with models.engine.connect() as conn:
        rule = conn.execute(text(
            "SELECT rc.delete_rule FROM information_schema.referential_constraints rc "
            "JOIN information_schema.table_constraints tc ON tc.constraint_name = rc.constraint_name "
            "WHERE tc.table_name = 'message_translations'")).scalar()
    assert rule == "CASCADE"


def _two_versions(kw, first: dict, second: dict | None, tail: str = "") -> str:
    """What Haiku 5.5 once wrote without structured outputs: an answer, a note, and a corrected second answer."""
    items = _items(kw)
    one = [{"id": it["id"], "english": first.get(it["text"], ""), "already_english": it["text"] not in first}
           for it in items]
    out = json.dumps(one, ensure_ascii=False) + "\n\nWait, I need to correct message 2: the poll title and option must be translated.\n\n"
    if second is not None:
        two = [{"id": it["id"], "english": second.get(it["text"], ""), "already_english": it["text"] not in second}
               for it in items]
        out += json.dumps(two, ensure_ascii=False)
    return out + tail


PICKED = '[picked "不，谢谢" on the poll "要连接日历吗？"]'
PICKED_EN = '[picked "No thanks" on the poll "Connect your calendar?"]'
PHOTO = "晚饭，我的是最右边 [image attached]"
PHOTO_EN = "Dinner, mine is the one on the far right [image attached]"


def test_a_note_and_a_second_answer_after_the_first_the_last_one_wins(db, client, anthropic_stub):
    u = make_user(db, name="Tester")
    a = _msg(db, u, "in", ZH_IN)
    p = _msg(db, u, "in", PICKED)
    first = {ZH_IN: ZH_IN_EN, PICKED: PICKED}                             # the poll left in Chinese...
    second = {ZH_IN: ZH_IN_EN, PICKED: PICKED_EN}                         # ...then corrected
    anthropic_stub.reply_with(lambda kw: _two_versions(kw, first, second))
    assert client.post(f"/admin/user/{u.id}/translate").status_code == 302
    rows = _rows(db)
    assert rows[a.id].english == ZH_IN_EN and rows[p.id].english == PICKED_EN


def test_a_note_after_the_answer_with_no_second_one_keeps_the_answer(db, client, anthropic_stub):
    u = make_user(db, name="Tester")
    a = _msg(db, u, "in", ZH_IN)
    anthropic_stub.reply_with(lambda kw: _two_versions(kw, {ZH_IN: ZH_IN_EN}, None, tail='[{"id": 1, "engl'))
    client.post(f"/admin/user/{u.id}/translate")
    assert _rows(db)[a.id].english == ZH_IN_EN


def test_poll_markers_and_photo_captions_are_sent_whole_and_shown_translated(db, client, anthropic_stub):
    TABLE_EXTRA = {PICKED: PICKED_EN, PHOTO: PHOTO_EN}
    seen = []

    def reply(kw):
        items = _items(kw)
        seen.append(kw)
        return json.dumps({"items": [{"id": it["id"], "english": TABLE_EXTRA[it["text"]], "already_english": False}
                                     for it in items]}, ensure_ascii=False)
    anthropic_stub.reply_with(reply)
    u = make_user(db, name="Tester")
    p = _msg(db, u, "in", PICKED)
    ph = _msg(db, u, "in", PHOTO)
    client.post(f"/admin/user/{u.id}/translate")

    assert {it["text"] for it in _items(seen[0])} == {PICKED, PHOTO}       # neither is taken for a bare placeholder
    prompt = seen[0]["messages"][0]["content"]
    assert 'becomes [picked "No thanks" on the poll "Connect your calendar?"]' in prompt
    assert "[image attached], stay exactly as they are" in prompt
    rows = _rows(db)
    assert rows[p.id].english == PICKED_EN and rows[ph.id].english == PHOTO_EN

    html = client.get(f"/admin/user/{u.id}?en=1").get_data(as_text=True)
    assert "[picked &#34;No thanks&#34; on the poll &#34;Connect your calendar?&#34;]" in html
    assert "far right [image attached]" in html
