"""The coach's core prompt, rewritten for the voice and stance the founder set on 2026-12-04/05.

identity.md says "You go to Berkeley and you lift", tells the model to abbreviate ("u, r, ur, rn,
ngl … never spell out 'honestly'"), and denies being a coach. Since the slang was retired, a
per-person block has been overriding it on every turn. identity_v2.md says it directly: a coach,
standard English, "how you coach" built in, no campus of its own. voice_v2.md is voice.md with its
quoted examples re-spelled by a script. Both ride behind PROMPTS_V2_ENABLED.
"""
from __future__ import annotations

import os
import re
import sys

import pytest

import config


@pytest.fixture
def prompts(monkeypatch):
    import agent_loop
    monkeypatch.setattr(agent_loop, "_identity_cache", None)
    monkeypatch.setattr(agent_loop, "_voice_cache", None)
    yield agent_loop
    agent_loop._identity_cache = None
    agent_loop._voice_cache = None


def _file(name):
    import agent_loop
    with open(os.path.join(os.path.dirname(agent_loop._IDENTITY_PATH), name), encoding="utf-8") as f:
        return f.read()


def test_switched_off_both_files_are_the_old_ones(prompts, monkeypatch):
    monkeypatch.setattr(config, "PROMPTS_V2_ENABLED", False)
    monkeypatch.setattr(config, "COACHING_PRINCIPLES_ENABLED", False)
    monkeypatch.setattr(config, "TOOL_RULES_ON_TOOLS_ENABLED", False)    # the files as they are on disk
    assert prompts.identity_prompt() == _file("identity.md")
    assert prompts._voice_prompt() == _file("identity.md") + "\n\n---\n\n" + _file("voice.md")


def test_switched_on_every_surface_gets_the_new_pair(prompts, monkeypatch, db):
    monkeypatch.setattr(config, "PROMPTS_V2_ENABLED", True)
    monkeypatch.setattr(config, "COACHING_PRINCIPLES_ENABLED", True)     # already in v2: not appended a second time
    monkeypatch.setattr(config, "TOOL_RULES_ON_TOOLS_ENABLED", False)    # the files as they are on disk
    ident = prompts.identity_prompt()
    assert ident == _file("identity_v2.md") and ident.count("## How you coach") == 1
    assert prompts._voice_prompt() == ident + "\n\n---\n\n" + _file("voice_v2.md")
    import onboarding_agent as oa
    from tests.factories import make_user
    assert "You are their coach." in oa._build_system_prompt(make_user(db, onboarding_step=2))


def test_the_new_identity_is_a_coach_in_standard_english_with_no_campus_of_its_own():
    v2 = _file("identity_v2.md")
    assert "You are their coach." in v2 and "## How you coach" in v2
    for gone in ("You go to Berkeley", "Abbreviate like they do", "Lowercase default", "Berkeley", "RSF", "Crossroads",
                 "Moffitt", "bCourses", "not a coach running an intake"):
        assert gone not in v2, gone
    examples = [l for l in v2.split("\n") if l.startswith("> **")]
    assert len(examples) >= 12
    for line in examples:
        assert not re.search(r"(?<![\w'])(u|ur|rn|ngl|tmrw|alr|ima|wyd|mb)(?![\w'])", line), line


@pytest.mark.parametrize("kept", [
    "`---`", "`[silent]`", "send_stat_card", "ONE question mark", "Never put their name,\nnumber, or a health detail in a query",
    "Don't stop at \"I can't\"", "open the page and read it", "Exact numbers", "Never narrate your process",
    "say it sucks and stop", "Don't assume their money", "Assume, then say so", "Match their length",
])
def test_what_the_rest_of_the_app_relies_on_is_still_said(kept):
    assert kept in _file("identity_v2.md"), kept


def test_everything_the_old_coaching_section_said_is_in_the_new_identity():
    v2 = _file("identity_v2.md")
    for phrase in ("The plan fits them", "Habits over a number", 'Nobody "locks in"', "The scale lies every day",
                   "Logging is the daily win", "someone in their", "Be straight with them", "Know what they have tried",
                   "They place the bricks", "A week is the unit", "Start small", "never that you lived it",
                   "Missing data is unknown, not zero", "Not everything starts in the gym"):
        assert phrase in v2, phrase


def test_the_respelled_voice_file_is_up_to_date_and_keeps_every_rule_and_tool():
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sys.path.insert(0, os.path.join(root, "scripts"))
    import respell_voice_prompt as rv
    assert rv.build() == _file("voice_v2.md"), "run: python scripts/respell_voice_prompt.py"
    old, new = _file("voice.md"), _file("voice_v2.md")
    code = lambda t: sorted(set(re.findall(r"`[^`\n]+`", t)))
    heads = lambda t: [l for l in t.split("\n") if l.startswith("#")]
    assert code(old) == code(new) and heads(old) == heads(new)
    assert len(new.split("\n")) == len(old.split("\n")) + 1               # the generated-file note, nothing else


def test_quoted_coach_lines_in_the_voice_file_are_out_of_the_old_register():
    new = _file("voice_v2.md")
    assert '"You skipped twice this week" then "What\'s going on"' in new
    assert '"u skipped twice this week"' not in new


def test_the_coach_is_also_the_one_who_takes_things_off_their_plate():
    """Founder, 2026-09-28: "personal fitness coach AND personal assistant for college students". The
    rewrite must not narrow the coach to food and training only."""
    v2 = _file("identity_v2.md")
    assert "takes things off their plate" in v2 and "something that isn't fitness" in v2
    for can in ("calendar", "reminders", "look\nthings up", "find something out and text them back"):
        assert can in v2, can



def test_the_identity_says_who_it_works_for_and_to_act_on_the_obvious():
    """Build plan step 5.1, the three principles that were still missing (handoff change 10 and section 6)."""
    v2 = _file("identity_v2.md")
    assert "You work for this person and the goal they set, not for engagement." in v2
    assert "one they would be worse off without" in v2
    assert "**Think long, text short.**" in v2 and "**Do the obvious next step now.**" in v2
    assert "a change to their calendar, their\n  goal or their targets, or anything another person will see" in v2


def test_the_identity_covers_being_angry_at_the_coach_and_a_day_gone_wrong():
    """From replaying real threads on 2026-12-05: after "Is that what you wanted to hear" the coach asked "Which
    class was it?", and "i overslept what do i DO" was answered with a rest-day note and a meal suggestion."""
    v2 = _file("identity_v2.md")
    assert "**When they're angry at you**" in v2 and "set_checkin_level" in v2
    assert "**When their day has gone wrong**" in v2 and "What did you miss?" in v2
    assert "> fuck off" in v2 and "> i overslept what do i do" in v2
    # Founder, 2026-12-05, on his own "Fuck off": "i didnt mean stop texting me it was more a figure of speech to
    # show how angry i was". Anger is not a request for fewer texts; only asking for fewer is.
    assert "It is not a\nrequest" in v2 and "only\nwhen they actually ask for fewer texts" in v2
    assert "I'll back off.** *(check-ins turned down)*" not in v2 and "> ok this is way too many texts" in v2
