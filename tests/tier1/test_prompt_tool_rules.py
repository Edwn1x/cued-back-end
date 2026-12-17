"""A tool's how-to lives on the tool (prompt_tool_rules.py): routing bullets the tools' own descriptions repeat are
left out of the voice prompt, and nothing the bullet said is lost."""
from __future__ import annotations

import os

import pytest

import config


def _src():
    import agent_loop
    with open(agent_loop._VOICE_PATH, encoding="utf-8") as f:
        return f.read()


@pytest.fixture
def fresh(monkeypatch):
    import agent_loop
    monkeypatch.setattr(agent_loop, "_identity_cache", None)
    monkeypatch.setattr(agent_loop, "_voice_cache", None)
    yield agent_loop
    agent_loop._identity_cache = None
    agent_loop._voice_cache = None


def test_every_bullet_is_found_exactly_once():
    import prompt_tool_rules
    assert prompt_tool_rules.problems(_src()) == []


def test_the_cut_takes_whole_bullets_and_leaves_their_neighbours():
    import prompt_tool_rules
    src = _src()
    out = prompt_tool_rules.without(src)
    for gone in ("A time cue with the food", "Food NOT eaten yet", "A menu / meal-plan / list of options",
                 "A scale or a body-weight number", "A menu YOU found"):
        assert gone not in out
    for kept in ("- **Food they're eating now, or that they say they already ate**",
                 "- **A caption naming food AND a photo of DIFFERENT food",
                 "- **A calendar / schedule screenshot**",
                 "- **A run / ride / swim screenshot**",
                 "**A fact you only read into your reply is NOT saved.**"):
        assert kept in out, kept
    assert 450 < len(src.split()) - len(out.split()) < 560


def test_a_lost_bullet_is_a_problem_not_a_half_cut():
    import prompt_tool_rules
    broken = _src().replace("- **Food NOT eaten yet** —", "- **Food not yet eaten** —")
    assert prompt_tool_rules.problems(broken) == ["bullet not found exactly once: Food not eaten yet"]
    with pytest.raises(ValueError):
        prompt_tool_rules.without(broken)


def test_the_campus_split_still_finds_its_passages_after_the_cut():
    import prompt_places
    import prompt_tool_rules
    assert prompt_places.problems(prompt_tool_rules.without(_src())) == []


@pytest.mark.parametrize("tool, must_say", [
    ("LOG_MEAL_TOOL", ["pass it VERBATIM as `eaten_at_hint`", "never compute the time yourself",
                       "never bake it into the description instead of the hint"]),
    ("STOCK_PANTRY_TOOL", ["INSTEAD of log_meal", "est_grams", "'ate the whole thing'", "lmk when u eat it",
                           "A reply alone saves nothing"]),
    ("SAVE_MENU_TOOL", ["one entry per dish", "NOT a meal they ate", "source_url", "confirmed=true", "week_of",
                        "Never swap what a public page shows for what THEY get without asking",
                        "the SAVED MENUS block in your context has it"]),
    ("LOG_WEIGHT_TOOL", ["TREND", "no_scale=true", "never saved with `remember`", "mostly water"]),
])
def test_the_tool_says_what_the_bullet_said(tool, must_say):
    import agent_tools
    desc = getattr(agent_tools, tool)["description"]
    for phrase in must_say:
        assert phrase in desc, f"{tool} lost: {phrase}"


def test_off_the_voice_prompt_is_as_it_was(fresh, monkeypatch):
    monkeypatch.setattr(config, "TOOL_RULES_ON_TOOLS_ENABLED", False)
    v = fresh._voice_prompt()
    assert "A time cue with the food" in v and "Food NOT eaten yet" in v


@pytest.mark.parametrize("places", [False, True])
@pytest.mark.parametrize("v2", [False, True])
def test_on_the_bullets_are_out_of_what_the_coach_reads(fresh, monkeypatch, places, v2):
    monkeypatch.setattr(config, "TOOL_RULES_ON_TOOLS_ENABLED", True)
    monkeypatch.setattr(config, "PLACE_PROMPTS_ENABLED", places)
    monkeypatch.setattr(config, "PROMPTS_V2_ENABLED", v2)
    v = fresh._voice_prompt()
    for gone in ("A time cue with the food", "Food NOT eaten yet", "A menu / meal-plan / list of options",
                 "A scale or a body-weight number"):
        assert gone not in v
    assert "A calendar / schedule screenshot" in v and v.startswith(fresh.identity_prompt())


def test_on_with_nothing_else_changed_the_rest_is_byte_for_byte(fresh, monkeypatch):
    import prompt_tool_rules
    monkeypatch.setattr(config, "PLACE_PROMPTS_ENABLED", False)
    monkeypatch.setattr(config, "PROMPTS_V2_ENABLED", False)
    monkeypatch.setattr(config, "DATA_TEXT_LAYOUT_ENABLED", False, raising=False)
    monkeypatch.setattr(config, "TOOL_RULES_ON_TOOLS_ENABLED", True)
    on = fresh._voice_prompt()
    assert on.endswith(prompt_tool_rules.without(_src()))
