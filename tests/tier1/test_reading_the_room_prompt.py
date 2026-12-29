"""voice.md and voice_v2.md carry "Reading the room" (founder 2026-12-28: play along like a socially sharp person,
"without giving away confidential info", not "locked to a specific situation"). Live: tests/tier2/test_reading_the_room_live.py."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_both_voice_prompts_carry_it_once():
    for name in ("voice.md", "voice_v2.md"):
        s = (ROOT / "prompts" / name).read_text()
        assert s.count("## Reading the room") == 1, name
        sec = s.split("## Reading the room", 1)[1].split("\n## ", 1)[0]
        for must in ("demoing you", "what-if", "isn't a fact about their life", "opening the hood"):
            assert must in sec, (name, must)
