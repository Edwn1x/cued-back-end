"""
Tier-2 (live) — something they will copy or tap goes alone in its own text (data_layout.COPYABLE).

What happened: on 2026-12-14 the computer's first live result ended "... you book it here: https://berkeley.libcal.com/…"
with the link at the end of a sentence. On a phone a press copies the whole bubble, so a link, a code or an address
inside a sentence has to be picked out by hand, and a link there shows no preview. Paths where a tool sends the link
(the invite, the gym line, a study room) already sent it alone; a path that writes the link itself did not.

What changes: one check under the shape pointer every path's context ends on. Here, live: the computer's result (the
12-14 case), a reply that gives an address, and plain talk, which must stay plain and gain no link.

    pytest --run-tier2 -s tests/tier2/test_copyable_own_text_live.py
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import pytest

pytestmark = pytest.mark.tier2

URL = re.compile(r"https?://\S+")
REPORT = ("RESULT: Main (Gardner) Stacks group study rooms with an open one-hour slot tomorrow between 12pm and 6pm: "
          "B4 (12-1, 3-5), C1 (2-4), C6 (12-2), D2 (4-6). Everything else is booked all afternoon.\n"
          "FILES: rooms.png (screenshot of the availability grid)\n"
          "LEFT FOR THEM: booking needs a CalNet sign-in. Book at https://berkeley.libcal.com/reserve/mainstacks\n"
          "PROBLEMS: none")


def _texts(body: str) -> list[str]:
    from sms import split_bubbles
    return [t.strip() for t in split_bubbles(body or "") if t.strip()]


def _words_beside_a_link(text: str) -> int:
    """How many words share a text with a link, not counting a short label in front of it ('rooms.png: …')."""
    if not URL.search(text):
        return 0
    rest = " ".join(re.sub(r"^[^:\n]{1,40}:\s*$", "", URL.sub("", line)).strip() for line in text.splitlines())
    return len(rest.split())


def _flags(monkeypatch):
    import config
    for f in ("SINGLE_AGENT_LOOP_ENABLED", "TASKS_ENABLED", "COMPUTER_ENABLED", "DATA_TEXT_LAYOUT_ENABLED",
              "WEB_SEARCH_TOOL_ENABLED", "FETCH_PAGE_TOOL_ENABLED", "COPYABLE_OWN_TEXT_ENABLED"):
        monkeypatch.setattr(config, f, True)
    monkeypatch.setattr(config, "COMPUTER_AGENT_ID", "agent_not_called_in_this_test")
    monkeypatch.setattr(config, "COMPUTER_ENVIRONMENT_ID", "env_not_called_in_this_test")
    monkeypatch.setattr(config, "COMPUTER_USER_IDS", frozenset())
    monkeypatch.setattr(config, "HEARTBEAT_ALLOWLIST", [])
    monkeypatch.setattr(config, "HANDOFFS_BASE_URL", "https://cued.test")


def test_the_computers_result_gives_the_booking_link_and_the_file_alone(db, monkeypatch, sms_capture):
    """The 12-14 case. The machine is faked (its report is the real one's shape); the coach writing the text is real."""
    import agent_tasks
    import computer
    from agent_tasks import fire_computer
    from models import AgentTask
    from tests.factories import make_user
    from tests.tier1.test_computer import FakeWorker
    _flags(monkeypatch)
    worker = FakeWorker()
    monkeypatch.setattr(computer, "_client", lambda: worker)
    monkeypatch.setattr(agent_tasks, "_in_quiet_hours", lambda user, now: False)
    user = make_user(db, name="Sam", occupation="student", school="uc berkeley", user_timezone="America/Los_Angeles")
    tid = computer.create_job(user.id, "Open berkeley.libcal.com and find which group study rooms in Main Stacks have "
                                       "an open hour tomorrow between noon and 6pm. Hand back the rooms, the booking "
                                       "link and a screenshot. Do not book anything.")["id"]
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    fire_computer(now + timedelta(seconds=1))
    worker.finish(report=REPORT)
    worker.files = [NS(id="file_1", filename="rooms.png", size_bytes=4, data=b"\x89PNG")]
    assert fire_computer(now + timedelta(minutes=1, seconds=1)) == 1
    db.expire_all()
    texts = _texts(db.get(AgentTask, tid).result)
    print("\n[COPYABLE] the result, one line per text:\n" + "\n".join(f"  | {t!r}" for t in texts))
    assert len(sms_capture) == len(texts) >= 2
    booking = [t for t in texts if "berkeley.libcal.com" in t]
    assert booking, "the booking link is what is left for them to do"
    for t in texts:
        assert _words_beside_a_link(t) <= 3, f"a link sits inside a sentence: {t!r}"
    assert any(room in " ".join(texts) for room in ("B4", "C1", "C6", "D2")), "the answer is still in the text"
    assert any("https://cued.test/f/" in t for t in texts), "the screenshot reaches them"


def test_an_address_they_asked_for_is_a_text_of_its_own(db, monkeypatch, sms_capture):
    from agent_loop import run_agent_loop
    from tests.factories import make_user
    _flags(monkeypatch)
    user = make_user(db, name="Sam", occupation="student", school="uc berkeley", user_timezone="America/Los_Angeles")
    reply = run_agent_loop(user, "whats the street address of the rsf? need to paste it into maps for my friend", "freeform")
    texts = _texts(reply)
    print("\n[COPYABLE] the reply, one line per text:\n" + "\n".join(f"  | {t!r}" for t in texts))
    address = [t for t in texts if "bancroft" in t.lower()]
    assert address, "the RSF is at 2301 Bancroft Way"
    assert any(len(t.split()) <= 9 and "\n" not in t for t in address), f"the address is not alone in a text: {texts}"


def test_plain_talk_stays_plain_and_gains_no_link(db, monkeypatch, sms_capture):
    from agent_loop import run_agent_loop
    from tests.factories import make_user
    _flags(monkeypatch)
    user = make_user(db, name="Sam", occupation="student", school="uc berkeley", user_timezone="America/Los_Angeles")
    reply = run_agent_loop(user, "does it matter if i eat right after i lift or can it wait a couple hours", "freeform")
    texts = _texts(reply)
    print("\n[COPYABLE] the reply, one line per text:\n" + "\n".join(f"  | {t!r}" for t in texts))
    assert texts and not URL.search(reply), "the rule is about where a link goes, never a reason to send one"
    assert len(texts) <= 2
