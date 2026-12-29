"""The check-in's person-first paragraph says a short good morning to someone answering is reason enough (founder
2026-12-28: "it can atleast tell them good morning, give them a weather update, remind them of the goal for the day").
Live: tests/tier2/test_morning_brief_when_answering_live.py."""
import checkin_person


def test_the_morning_line_is_in_and_silence_still_decides():
    assert "short good morning on most days when MORNING OPEN is below" in checkin_person.PERSON_FIRST
    assert "reason enough on its own" in checkin_person.PERSON_FIRST
    assert "It is not for someone in a stretch of silence" in checkin_person.PERSON_FIRST
    out = checkin_person.prompt(checkin_person.RATION)
    assert "short good morning" in out and checkin_person.RATION not in out
