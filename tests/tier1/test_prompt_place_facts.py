"""Place facts out of the shared prompt (build plan step 1.4).

voice.md is one prompt for everyone and it names one campus: "the RSF closes at 11 tonight", "what's
at crossroads", bCourses, Moffitt, CalNet, plus whole rules for tools that only have data at Berkeley
(dining hall menus, the gym line, study rooms). A student at NYU or someone with a job reads all of it
on every turn. The code already refuses those tools away from Berkeley; the prompt still teaches them.

Behind PLACE_PROMPTS_ENABLED:
  - everyone shares one prompt with no campus in it (one cached prefix, as today)
  - someone whose place is Berkeley also gets the Berkeley rules, word for word, as their own block
  - voice.md itself is not edited: prompt_places.py names the campus-specific passages, and every one
    of them has to be found exactly once, so an edit to voice.md that loses one fails here
Off: every surface gets exactly the files it gets today.
"""
from __future__ import annotations

import inspect
import os
import re

import pytest

import config
from tests.factories import make_user

CAMPUS = re.compile(r"berkeley|\brsf\b|crossroads|bcourses|moffitt|calnet|calcentral|foothill|cafe 3|clark kerr", re.I)
BERKELEY_TOOLS = ("get_dining_menu", "match_dining_item", "find_study_space", "send_study_room_link", "send_gym_line_link")


@pytest.fixture
def prompts(monkeypatch):
    import agent_loop
    import prompt_places
    for mod, name in ((agent_loop, "_identity_cache"), (agent_loop, "_voice_cache")):
        monkeypatch.setattr(mod, name, None)
    monkeypatch.setattr(agent_loop, "_place_doc_cache", {})
    prompt_places.reset()
    monkeypatch.setattr(config, "PROMPTS_V2_ENABLED", True)
    monkeypatch.setattr(config, "PLACE_PROMPTS_ENABLED", True)
    yield agent_loop
    agent_loop._identity_cache = None
    agent_loop._voice_cache = None
    prompt_places.reset()


def _file(name):
    import agent_loop
    with open(os.path.join(os.path.dirname(agent_loop._IDENTITY_PATH), name), encoding="utf-8") as f:
        return f.read()


def _student(db, **over):
    kw = dict(onboarding_step=3, name="Sam", occupation_kind="student", school="uc berkeley", place_id="berkeley")
    kw.update(over)
    return make_user(db, **kw)


def test_every_campus_passage_is_found_exactly_once_in_the_prompt():
    import prompt_places
    src = _file("voice.md")
    assert prompt_places.problems(src) == []
    assert len(prompt_places.SWAPS) >= 8 and len(prompt_places.MOVES) >= 4


def test_the_shared_prompt_names_no_campus(prompts):
    shared = prompts._voice_prompt()
    assert CAMPUS.findall(shared) == []
    for tool in BERKELEY_TOOLS:                                  # their rules moved; the tools refuse in code elsewhere
        assert tool not in shared.split("\n\n---\n\n", 1)[1] or tool == "match_dining_item", tool
    assert "## Looking things up" in shared and "log_meal" in shared and "set_reminder" in shared    # the rest is all there


def test_someone_at_berkeley_gets_the_berkeley_rules_as_their_own_block(prompts, db):
    blocks = prompts.place_blocks(_student(db))
    assert len(blocks) == 1 and blocks[0]["type"] == "text" and "cache_control" in blocks[0]
    doc = blocks[0]["text"]
    assert doc.startswith("## Their campus: UC Berkeley")
    for needed in ("get_dining_menu", "send_gym_line_link", "find_study_space", "send_study_room_link", "match_dining_item",
                   "Moffitt", "CalNet", "RSF", "rsf", "bCourses"):
        assert needed in doc, needed


def test_nothing_is_lost_between_the_two(prompts):
    """Every line of the old prompt is in the shared prompt or the Berkeley block, apart from the swapped phrases."""
    import prompt_places
    old = _file("voice.md")
    shared, doc = prompt_places.shared(old), prompt_places.place_doc(old, "berkeley")
    swapped = "\n".join(a for a, _b in prompt_places.SWAPS)
    missing = [ln for ln in old.split("\n") if ln.strip() and ln not in shared and ln not in doc
               and not any(part.strip() and part.strip() in ln for part in swapped.split("\n"))]
    assert missing == []


@pytest.mark.parametrize("over", [
    dict(school="nyu", place_id="other"),
    dict(occupation_kind="working", school=None, place_id="none", job="nurse"),
])
def test_someone_elsewhere_gets_no_campus_block(prompts, db, over):
    assert prompts.place_blocks(_student(db, **over)) == []


def test_the_standard_voice_is_applied_to_both_halves(prompts):
    import plain_voice
    import prompt_places
    src = _file("voice.md")
    assert prompts._place_doc_text("berkeley") == plain_voice.respell_prompt(prompt_places.place_doc(src, "berkeley"))
    import prompt_tool_rules
    body = prompt_tool_rules.without(src) if prompt_tool_rules.enabled() else src     # the routing bullets go first
    assert prompts._voice_prompt().endswith(plain_voice.respell_prompt(prompt_places.shared(body)))
    assert "what's at crossroads" not in prompts._place_doc_text("berkeley")       # re-spelled: "What's at Crossroads"


def test_switched_off_nothing_changes(prompts, monkeypatch, db):
    monkeypatch.setattr(config, "PLACE_PROMPTS_ENABLED", False)
    monkeypatch.setattr(config, "TOOL_RULES_ON_TOOLS_ENABLED", False)    # the files as they are on disk
    prompts._voice_cache = None
    assert prompts._voice_prompt() == prompts.identity_prompt() + "\n\n---\n\n" + _file("voice_v2.md")
    assert prompts.place_blocks(_student(db)) == []
    monkeypatch.setattr(config, "PROMPTS_V2_ENABLED", False)
    prompts._voice_cache = prompts._identity_cache = None
    assert prompts._voice_prompt().endswith(_file("voice.md"))


def test_the_surfaces_that_use_those_tools_add_the_block():
    import agent_loop
    import agent_tasks
    assert "place_blocks(" in inspect.getsource(agent_loop.run_agent_loop)
    assert "place_blocks(" in inspect.getsource(agent_tasks)


def test_the_respell_script_and_the_app_share_one_respeller():
    import plain_voice
    assert plain_voice.respell_prompt(_file("voice.md")) == _file("voice_v2.md").split("\n", 1)[1]


@pytest.mark.parametrize("school,berkeley", [("nyu", False), ("UCSD", False), ("harvey mudd college", False),
                                             ("uc berkeley", True), ("", True), (None, True)])
def test_someone_with_nothing_declared_is_placed_by_the_school_on_file(prompts, db, school, berkeley):
    """Production 2026-12-05: four sign-ups at other schools had a school on file and no declared place. "Nothing
    declared" read as Berkeley, so the split handed them the Berkeley block. No school on file still reads as before."""
    import place_profiles
    u = make_user(db, onboarding_step=3, occupation_kind=None, place_id=None, school=school,
                  occupation=f"student at {school}" if school else None)
    assert place_profiles.uses_berkeley(u) is berkeley
    assert bool(prompts.place_blocks(u)) is berkeley


def test_and_their_place_profile_is_not_berkeleys(db):
    """So an NYU student with nothing declared is not given Berkeley's term dates or its gym."""
    import goal_horizon
    import place_profiles
    u = make_user(db, onboarding_step=3, occupation_kind=None, place_id=None, school="nyu", occupation="student at nyu")
    prof = place_profiles.place_for(u)
    assert prof["id"] == "blank" and prof["name"] == "nyu" and not prof.get("academic_calendar")
    assert goal_horizon._calendar(u) is None
    here = make_user(db, onboarding_step=3, occupation_kind=None, place_id=None, school="uc berkeley", phone="+15550009002")
    assert place_profiles.place_for(here)["id"] == "berkeley"
