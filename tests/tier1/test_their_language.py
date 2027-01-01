"""Their language (language.py, 2026-12-30): one setting, one context line, and the texts the CODE writes translated
at the door. The coach's own words are never re-translated; nobody with no language set is touched; a translator that
fails or changes a number sends the English."""
from __future__ import annotations

import json

import pytest

import config
from tests.factories import make_user

SIDECAR = "http://sidecar.test:8080"

ES = {
    "Logged 3 sets.": "Registré 3 series.",
    "Tap here to log it: ⟦L1⟧": "Toca aquí para registrarlo: ⟦L1⟧",
    "Want me to plan around that calendar?": "¿Quieres que planee con ese calendario?",
    "No, leave it out": "No, déjalo fuera",
    "Yes, use it": "Sí, úsalo",
    "Push day": "Día de empuje",
    "⟦N1⟧ of ⟦N2⟧ sets": "⟦N1⟧ de ⟦N2⟧ series",
    "Push · mon": "Empuje · lun",
    "⟦N1⟧/⟦N2⟧ sets · ⟦N3⟧ lb — tap to log": "⟦N1⟧/⟦N2⟧ series · ⟦N3⟧ lb — toca para registrar",
    "Reminder: stretch": "Recordatorio: estirar",
}


def _answer(items: list) -> str:
    """What the translator answers under structured outputs: the one object, nothing around it."""
    return json.dumps({"translations": items}, ensure_ascii=False)


def _is_translate(kwargs) -> bool:
    return str(kwargs.get("system") or "").startswith("You translate")


@pytest.fixture
def translator(anthropic_stub):
    """A fake translator: the English in, the Spanish above out (an unknown string comes back as it went)."""
    seen: list = []

    def _handler(kwargs):
        if not _is_translate(kwargs):
            return None
        texts = json.loads(kwargs["messages"][0]["content"])
        seen.append(texts)
        return _answer([ES.get(t, t) for t in texts])
    anthropic_stub.reply_with(_handler)
    return seen


@pytest.fixture(autouse=True)
def _fresh_cache():
    import language
    language._CACHE.clear()
    language._CARD_CACHE.clear()
    yield
    language._CACHE.clear()
    language._CARD_CACHE.clear()


# ── the setting ──────────────────────────────────────────────────────────────

def test_the_tool_saves_the_setting_and_retires_the_older_notes(db):
    import agent_tools
    from models import User
    profile = {"communication_preferences": [
        {"id": "c1", "text": "wants texts in Spanish"},
        {"id": "c2", "text": "likes short texts"},
    ], "constraints": [{"id": "s1", "text": "peanut allergy", "safety": True}]}
    u = make_user(db, user_profile_memory=profile)
    out = agent_tools.dispatch_tool("set_language", {"language": "zh-hans", "replaces": ["c1", "s1"]}, u.id,
                                    message_id=7)
    assert out.startswith("ok: set to simplified Chinese")
    assert "retired 1 older note" in out and "NOT retired" in out and "s1" in out
    db.expire_all()
    row = db.get(User, u.id)
    assert row.language == "zh-Hans"
    live = [e["id"] for e in row.user_profile_memory["communication_preferences"]]
    assert live == ["c2"]
    assert row.user_profile_memory["__history__"][0]["id"] == "c1"
    assert [e["id"] for e in row.user_profile_memory["constraints"]] == ["s1"], "a safety fact is never retired here"

    assert agent_tools.dispatch_tool("set_language", {"language": "en"}, u.id).startswith("ok: back to English")
    db.expire_all()
    assert db.get(User, u.id).language is None
    assert agent_tools.dispatch_tool("set_language", {"language": "Spanish"}, u.id).startswith("ok: set to Spanish")
    db.expire_all()
    assert db.get(User, u.id).language == "es"
    assert agent_tools.dispatch_tool("set_language", {"language": "the one my mom speaks"}, u.id).startswith("error")


def test_the_coach_is_offered_the_tool(db):
    from agent_loop import reply_tools
    assert "set_language" in [t["name"] for t in reply_tools(None)]


def test_the_context_says_it_in_one_line_and_only_when_not_english(db):
    from agent_loop import build_loop_context
    u = make_user(db, language="zh-Hans")
    ctx = build_loop_context(u, db)
    assert "## THEIR LANGUAGE: simplified Chinese (zh-Hans) — write every text in it" in ctx
    assert "a memory note that says otherwise is older" in ctx
    plain = make_user(db, phone="+15550009999")
    assert "THEIR LANGUAGE" not in build_loop_context(plain, db)


# ── the door ─────────────────────────────────────────────────────────────────

def _out(db, user_id):
    from models import Message
    db.expire_all()
    return [m.body for m in db.query(Message).filter(Message.user_id == user_id, Message.direction == "out")
            .order_by(Message.id)]


def test_a_text_the_code_wrote_goes_out_in_their_language(db, sms_capture, translator, anthropic_stub):
    import sms
    from models import TokenUsage
    u = make_user(db, language="es")
    sms.send_sms(u.phone, "Logged 3 sets.", user_id=u.id, message_type="workout_set")
    sms.send_sms(u.phone, "Tap here to log it: https://cued.example/card/9?v=2", user_id=u.id, message_type="card_link")
    assert [b for _p, b in sms_capture] == ["Registré 3 series.",
                                           "Toca aquí para registrarlo: https://cued.example/card/9?v=2"]
    assert _out(db, u.id) == [b for _p, b in sms_capture]
    calls = [c for c in anthropic_stub.calls if _is_translate(c)]
    assert len(calls) == 2 and all(c["model"] == config.LANGUAGE_TRANSLATE_MODEL for c in calls)
    assert "https://" not in calls[1]["messages"][0]["content"], "the link never goes to the model"
    db.expire_all()
    assert db.query(TokenUsage).filter(TokenUsage.site == "language.translate").count() == 2


def test_the_coach_s_own_words_are_never_translated_again(db, sms_capture, translator, anthropic_stub):
    import sms
    u = make_user(db, language="es")
    sms.send_sms(u.phone, "Buen trabajo hoy, mañana piernas.", user_id=u.id, as_written=True)
    sms.send_sms(u.phone, "Logged 3 sets.", user_id=u.id, message_type="admin")      # the founder's hand
    assert [b for _p, b in sms_capture] == ["Buen trabajo hoy, mañana piernas.", "Logged 3 sets."]
    assert not [c for c in anthropic_stub.calls if _is_translate(c)]


def test_nobody_without_a_language_is_touched(db, sms_capture, translator, anthropic_stub):
    import sms
    u = make_user(db)
    sms.send_sms(u.phone, "Logged 3 sets.", user_id=u.id, message_type="workout_set")
    assert [b for _p, b in sms_capture] == ["Logged 3 sets."]
    assert not anthropic_stub.calls


def test_a_text_already_in_their_script_is_not_sent_to_the_model(db, sms_capture, translator, anthropic_stub):
    import sms
    u = make_user(db, language="zh-Hans")
    sms.send_sms(u.phone, "今天练腿，RSF 下午5点见", user_id=u.id, message_type="reminder")
    assert [b for _p, b in sms_capture] == ["今天练腿，RSF 下午5点见"]
    assert not anthropic_stub.calls


def test_a_translator_that_fails_sends_the_english(db, sms_capture, anthropic_stub):
    import sms

    def _down(kwargs):
        if _is_translate(kwargs):
            raise RuntimeError("overloaded")
    anthropic_stub.reply_with(_down)
    u = make_user(db, language="es")
    sms.send_sms(u.phone, "Logged 3 sets.", user_id=u.id, message_type="workout_set")
    assert [b for _p, b in sms_capture] == ["Logged 3 sets."]


def test_a_translation_that_changes_a_number_or_drops_a_link_sends_the_english(db, sms_capture, anthropic_stub):
    import sms

    def _sloppy(kwargs):
        if _is_translate(kwargs):
            texts = json.loads(kwargs["messages"][0]["content"])
            return _answer(["Registré 4 series." if "3" in t else "Toca aquí" for t in texts])
    anthropic_stub.reply_with(_sloppy)
    u = make_user(db, language="es")
    sms.send_sms(u.phone, "Logged 3 sets.", user_id=u.id, message_type="workout_set")
    sms.send_sms(u.phone, "Tap here to log it: https://cued.example/card/9?v=2", user_id=u.id, message_type="card_link")
    assert [b for _p, b in sms_capture] == ["Logged 3 sets.", "Tap here to log it: https://cued.example/card/9?v=2"]


def test_a_reminder_fallback_is_translated(db, sms_capture, translator):
    import sms
    u = make_user(db, language="es")
    sms.send_sms(u.phone, "Reminder: stretch", user_id=u.id, message_type="reminder")
    assert [b for _p, b in sms_capture] == ["Recordatorio: estirar"]


# ── polls and cards ──────────────────────────────────────────────────────────

@pytest.fixture
def imessage(monkeypatch):
    import sms
    monkeypatch.setattr(config, "IMESSAGE_CHANNEL_ENABLED", True)
    monkeypatch.setattr(config, "SIDECAR_URL", SIDECAR)
    sent, polls_sent = [], []

    def _fake_imessage(phone, body, *a, **k):
        sent.append(body)
        return f"photon-{len(sent)}"

    def _fake_poll(phone, title, options):
        polls_sent.append((title, list(options)))
        return f"POLL-{len(polls_sent)}"
    monkeypatch.setattr(sms, "_send_imessage", _fake_imessage)
    monkeypatch.setattr(sms, "_send_imessage_poll", _fake_poll)
    monkeypatch.setattr(sms, "outage_active", lambda: False)
    yield sent, polls_sent
    sms.clear_outage()


def test_a_poll_the_code_asks_goes_out_in_their_language_whole(db, translator, imessage):
    import polls
    import language
    from models import Message
    sent, polls_sent = imessage
    u = make_user(db, language="es", preferred_channel="imessage", onboarding_step=3)
    out = polls.send_poll_to_user(u.id, "Want me to plan around that calendar?", ["No, leave it out", "Yes, use it"],
                                  topic="calendar use", source="calendar_use")
    assert out.startswith("ok:")
    assert sent == ["¿Quieres que planee con ese calendario?"]
    assert polls_sent == [("¿Quieres que planee con ese calendario?", ["No, déjalo fuera", "Sí, úsalo"])]
    assert len(translator) == 1, "the title and the options in one call"
    db.expire_all()
    row = db.query(Message).filter(Message.user_id == u.id, Message.message_type == "poll").one()
    assert row.body == '[poll "¿Quieres que planee con ese calendario?" (calendar use): No, déjalo fuera / Sí, úsalo]'
    assert polls.poll_topic(row.body) == "calendar use", "the gate still keys on the code's topic"
    assert row.edited_from == '[poll "Want me to plan around that calendar?" (calendar use): No, leave it out / Yes, use it]'
    # A tap reads back in the English the code asked in, for the code that acts on it.
    vote = {"poll_id": "POLL-1", "option": "Sí, úsalo", "selected": True}
    assert language.vote_in_english(db, u.id, vote)["option"] == "Yes, use it"
    assert vote["option"] == "Sí, úsalo", "the coach still reads what they tapped"


def test_the_coach_s_own_poll_is_not_translated(db, translator, imessage, anthropic_stub):
    import polls
    sent, polls_sent = imessage
    u = make_user(db, language="es", preferred_channel="imessage", onboarding_step=3)
    polls.send_poll_to_user(u.id, "¿Gym hoy?", ["4", "7"], topic="gym time", source="coach")
    assert polls_sent == [("¿Gym hoy?", ["4", "7"])]
    assert not [c for c in anthropic_stub.calls if _is_translate(c)]


def test_a_poll_whose_options_would_not_fit_goes_in_english(db, anthropic_stub, imessage):
    import polls
    sent, polls_sent = imessage

    def _long(kwargs):
        if _is_translate(kwargs):
            texts = json.loads(kwargs["messages"][0]["content"])
            return _answer([t + " " + "x" * 60 for t in texts])
    anthropic_stub.reply_with(_long)
    u = make_user(db, language="es", preferred_channel="imessage", onboarding_step=3)
    polls.send_poll_to_user(u.id, "Want me to plan around that calendar?", ["No, leave it out", "Yes, use it"],
                            topic="calendar use", source="calendar_use")
    assert polls_sent == [("Want me to plan around that calendar?", ["No, leave it out", "Yes, use it"])]


def test_card_captions_go_in_their_language_and_the_picture_does_not(db, translator):
    import language
    u = make_user(db, language="es")
    lay = {"caption": "Push day", "subcaption": "3 of 12 sets", "imageBase64": "AAAA"}
    assert language.card_layout(u.phone, lay) == {"caption": "Día de empuje", "subcaption": "3 de 12 series",
                                                  "imageBase64": "AAAA"}
    plain = make_user(db, phone="+15550008888")
    assert language.card_layout(plain.phone, lay) is lay


def test_a_card_refreshed_on_every_set_is_translated_once(db, translator, monkeypatch):
    """Founder, PR #639 review: a card's captions are translated once per card, not on every logged set. The numbers
    are held out of the call and put back exactly as the code wrote them."""
    import photon_cards
    posted = []
    monkeypatch.setattr(config, "SIDECAR_URL", SIDECAR)
    monkeypatch.setattr(photon_cards, "_post", lambda path, payload: posted.append(payload) or {"ok": True})
    u = make_user(db, language="es")
    vols = [135, 405, 1215, 2160, 7085, 10350]
    photon_cards.send_card(u.phone, "https://cued.example/card/1", live=False,
                           layout={"caption": "Push · mon", "subcaption": "1/12 sets · 135 lb — tap to log"})
    for done, vol in enumerate(vols[1:], 2):               # five refreshes, one per set
        photon_cards.update_card(u.phone, {"id": "cs"}, "https://cued.example/card/1", live=False,
                                 layout={"caption": "Push · mon", "subcaption": f"{done}/12 sets · {vol:,} lb — tap to log"})
    assert len(translator) == 1, translator
    assert translator[0] == ["Push · mon", "⟦N1⟧/⟦N2⟧ sets · ⟦N3⟧ lb — tap to log"], "no number goes to the model"
    subs = [p["layout"]["subcaption"] for p in posted]
    assert subs == [f"{d}/12 series · {v:,} lb — toca para registrar" for d, v in enumerate(vols, 1)]
    assert all(p["layout"]["caption"] == "Empuje · lun" for p in posted)


def test_a_card_whose_translation_failed_is_not_asked_again_on_every_set(db, anthropic_stub, monkeypatch):
    import photon_cards
    calls = []

    def _down(kwargs):
        if _is_translate(kwargs):
            calls.append(1)
            raise RuntimeError("overloaded")
    anthropic_stub.reply_with(_down)
    posted = []
    monkeypatch.setattr(config, "SIDECAR_URL", SIDECAR)
    monkeypatch.setattr(photon_cards, "_post", lambda path, payload: posted.append(payload) or {"ok": True})
    u = make_user(db, language="es")
    for done in range(1, 6):
        photon_cards.update_card(u.phone, {"id": "cs"}, "https://cued.example/card/1", live=False,
                                 layout={"caption": "Push · mon", "subcaption": f"{done}/12 sets — tap to log"})
    assert len(calls) == 1
    assert [p["layout"]["subcaption"] for p in posted] == [f"{d}/12 sets — tap to log" for d in range(1, 6)]


# ── the answer is machine-checked (structured outputs, strict parse) ─────────

def test_the_translator_is_held_to_one_json_object(db, sms_capture, translator, anthropic_stub):
    import sms
    u = make_user(db, language="es")
    sms.send_sms(u.phone, "Logged 3 sets.", user_id=u.id, message_type="workout_set")
    call = next(c for c in anthropic_stub.calls if _is_translate(c))
    fmt = call["output_config"]["format"]
    assert fmt["type"] == "json_schema"
    assert fmt["schema"]["required"] == ["translations"] and fmt["schema"]["additionalProperties"] is False


@pytest.mark.parametrize("answer", [
    # A second thought after the answer (seen on a real Haiku 5.5 asked for a plain JSON list).
    _answer(["Registré 3 series."]) + "\n\nWait, I need to correct message 1: " + _answer(["Hice 3 series."]),
    "Here you go: " + _answer(["Registré 3 series."]),
    "```json\n" + _answer(["Registré 3 series."]) + "\n```",
    json.dumps(["Registré 3 series."]),
    _answer(["Registré 3 series.", "Hice 3 series."]),
    json.dumps({"translations": ["Registré 3 series."], "note": "also fine as 'Hice 3 series'"}),
])
def test_an_answer_with_anything_around_it_sends_the_english(db, sms_capture, anthropic_stub, answer):
    import sms

    def _chatty(kwargs):
        if _is_translate(kwargs):
            return answer
    anthropic_stub.reply_with(_chatty)
    u = make_user(db, language="es")
    sms.send_sms(u.phone, "Logged 3 sets.", user_id=u.id, message_type="workout_set")
    assert [b for _p, b in sms_capture] == ["Logged 3 sets."]
    assert "Wait" not in _out(db, u.id)[0]


# ── words they type to the app stay as they are ──────────────────────────────
# The listeners that answer a text in code (the recaps switch, the STOP opt-out, "starting workout" for a card, ...)
# match English only, so a translated "停止总结" would never be heard. The model is sent a placeholder for those
# words and every word of the answer around them is translated; it may add their meaning in parentheses.

_WORD_RE = __import__("re").compile(r"⟦[A-Z]\d+⟧|[A-Za-z][A-Za-z'’]*")
_MEANING = {"zh-Hans": "（意思）", "es": " (significado)"}
_WORD = {"zh-Hans": "词", "es": "palabra"}


def _translate_everything(tag: str, *, break_marks: bool = False):
    """A fake model that translates every word it is given. A placeholder is kept and given a meaning in
    parentheses, unless `break_marks`, when it is translated like any other word (what a real model might do)."""
    def _one(text: str) -> str:
        def _sub(m):
            w = m.group(0)
            if w.startswith("⟦"):
                if w.startswith("⟦C") and break_marks:
                    return _WORD[tag]
                return w + (_MEANING[tag] if w.startswith("⟦C") else "")
            return _WORD[tag]
        return _WORD_RE.sub(_sub, text)

    def _handler(kwargs):
        if not _is_translate(kwargs):
            return None
        return _answer([_one(t) for t in json.loads(kwargs["messages"][0]["content"])])
    return _handler


_TYPED = [
    # (what the code sends, the words they are told to type, as they must arrive)
    ("nightly recap footer", "nightly_recap.FIRST_NOTE", ["'stop the recaps'"]),
    ("nightly recap off", "nightly_recap.OFF_REPLY", ["'recaps back on'"]),
    ("recap footer in double quotes", 'Text "stop the recaps" to turn these off.', ['"stop the recaps"']),
    ("card start", "Quick version: text me what you eat or send a pic, say 'starting workout' for a card. "
                   "Ask me anything, no dumb questions", ["'starting workout'"]),
    ("opt-out", "optout.CONFIRM_MSG", ["STOP", "'pause'"]),
    ("week-one list", "week_one.LIST_OFFER", ["'list'"]),
]


def _source(ref: str) -> str:
    import importlib
    if " " in ref:
        return ref
    mod, name = ref.rsplit(".", 1)
    return getattr(importlib.import_module(mod), name)


@pytest.mark.parametrize("tag", ["zh-Hans", "es"])
@pytest.mark.parametrize("label,ref,kept", _TYPED, ids=[t[0] for t in _TYPED])
def test_words_they_are_told_to_type_arrive_word_for_word(db, sms_capture, anthropic_stub, tag, label, ref, kept):
    import language
    import sms
    anthropic_stub.reply_with(_translate_everything(tag))
    u = make_user(db, language=tag)
    english = _source(ref)
    sms.send_sms(u.phone, english, user_id=u.id, message_type="test_typed")
    (sent,) = [b for _p, b in sms_capture]
    assert sent != english, "the rest of the text was translated"
    assert _WORD[tag] in sent
    for words in kept:
        assert words in sent, f"{words} must arrive as the listener hears it"
        assert language.is_command(words.strip("'\"")), "and it is words a code path acts on"
    asked = json.loads([c for c in anthropic_stub.calls if _is_translate(c)][0]["messages"][0]["content"])[0]
    assert all(w.strip("'\"") not in asked for w in kept if w != "STOP"), "the words are not in the text to translate"


@pytest.mark.parametrize("tag", ["zh-Hans", "es"])
def test_an_answer_that_translates_the_words_to_type_sends_the_english(db, sms_capture, anthropic_stub, tag):
    import nightly_recap
    import sms
    anthropic_stub.reply_with(_translate_everything(tag, break_marks=True))
    u = make_user(db, language=tag)
    sms.send_sms(u.phone, nightly_recap.FIRST_NOTE, user_id=u.id, message_type="nightly_recap")
    assert [b for _p, b in sms_capture] == [nightly_recap.FIRST_NOTE]


def test_the_words_kept_are_the_ones_a_listener_hears_and_no_others():
    import language
    for words in ("stop the recaps", "recaps back on", "STOP", "pause", "list", "starting workout", "starting push",
                  "heading to the gym", "handle the line for me"):
        assert language.is_command(words), words
    # the coach answers these (a tool, in any language), and ordinary quotes are left to be translated
    for words in ("stop the water reminders", "remind me to drink water", "no worries", "my guess", "yes", "",
                  "this is a long sentence someone might quote to stop the recaps"):
        assert not language.is_command(words), words
    text, marks = language._protect("Don't stop now, say 'no worries' or 'stop the recaps'")
    assert [o for _m, o in marks] == ["'stop the recaps'"] and "no worries" in text and "Don't stop" in text


def test_the_model_is_told_which_english_words_each_placeholder_stands_for(db, sms_capture, anthropic_stub):
    """A meaning in brackets translates the kept words, not a guess from the sentence: a real model that saw only
    the placeholder glossed "stop the recaps" as "pause". Each kept phrase's English is named next to its mark."""
    import nightly_recap
    import optout
    import language
    anthropic_stub.reply_with(_translate_everything("zh-Hans"))
    texts = ["Logged 3 sets.", nightly_recap.FIRST_NOTE, optout.CONFIRM_MSG]
    out = language.translate(texts, "zh-Hans")
    assert "'stop the recaps'" in out[1] and "STOP" in out[2] and "'pause'" in out[2]
    (call,) = [c for c in anthropic_stub.calls if _is_translate(c)]
    sent = json.loads(call["messages"][0]["content"])
    system = call["system"]
    for k, text in enumerate(sent, 1):
        _, marks = language._protect(texts[k - 1])
        for mark, original in marks:
            assert mark in text
            assert f"{mark} = the words: {original.strip(chr(39))}" in system
    assert "- text 2: ⟦C1⟧ = the words: stop the recaps" in system
    assert "- text 3: ⟦C1⟧ = the words: pause; ⟦C2⟧ = the words: STOP" in system
    assert "- text 1" not in system, "a text with nothing to type gets no line"
    assert "must be those words in simplified Chinese" in system


def test_a_batch_with_nothing_to_type_gets_the_same_prompt_as_before(db, translator, anthropic_stub):
    import language
    language.translate(["Logged 3 sets.", "Tap here to log it: https://cued.example/x"], "es")
    (call,) = [c for c in anthropic_stub.calls if _is_translate(c)]
    assert call["system"] == language._system("es")
    assert "Words to type" not in call["system"]


def test_a_meaning_in_brackets_that_only_repeats_the_english_is_dropped():
    # Real Haiku 5.5, Spanish, 2026-12-30: "Responde STOP (STOP) ... o 'pause' (pause)".
    import language
    marks = [("⟦C1⟧", "STOP"), ("⟦C2⟧", "'pause'"), ("⟦C3⟧", '"stop the recaps"')]
    out = language._restore("Responde ⟦C1⟧ (STOP) o ⟦C2⟧ (pause). Envía ⟦C3⟧（停止小结）.", marks)
    assert out == "Responde STOP o 'pause'. Envía \"stop the recaps\"（停止小结）."
    # A real meaning stays, and a missing placeholder still fails.
    assert language._restore("Responde ⟦C1⟧ (detener).", [("⟦C1⟧", "STOP")]) == "Responde STOP (detener)."
    assert language._restore("Responde (detener).", [("⟦C1⟧", "STOP")]) is None
