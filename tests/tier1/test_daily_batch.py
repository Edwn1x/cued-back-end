"""
The daily batch (scripts/daily_batch.py, .github/workflows/daily-batch.yml; founder 2026-12-17).

Prompt text, tool text, the model, reply effort and other reply settings ship once a day, at the quietest time
(founder 2026-12-21). Reminders inside agent sessions did not hold (the first day's never ran),
so a scheduled GitHub Action does it: green pull requests labelled `daily-batch`, merged at 4:50am Pacific,
each with one `Changelog:` line the founder reads. These are the rules it decides by.
"""
from __future__ import annotations

import importlib.util
import pathlib
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("daily_batch", ROOT / "scripts" / "daily_batch.py")
db_ = importlib.util.module_from_spec(spec)
spec.loader.exec_module(db_)

UTC = ZoneInfo("UTC")
PT = ZoneInfo("America/Los_Angeles")
OK = [{"name": "tier1", "status": "COMPLETED", "conclusion": "SUCCESS"}, {"name": "sidecar", "status": "COMPLETED", "conclusion": "SUCCESS"}]


def _pr(**over):
    pr = {"number": 520, "title": "Tool rules on tools", "isDraft": False, "baseRefName": "main", "mergeable": "MERGEABLE",
          "statusCheckRollup": OK, "body": "What changed...\n\nChangelog: four food rules now sit on the tools they belong to\n"}
    pr.update(over)
    return pr


# ── when it runs ─────────────────────────────────────────────────────────────

def test_it_ships_at_ten_to_five_in_the_morning_the_quietest_half_hour():
    assert (db_.OPEN_AT, db_.SHIP_AT, db_.GIVE_UP_AT) == ((4, 0), (4, 50), (5, 20))
    assert db_.clock(db_.SHIP_AT) == "4:50am" and db_.clock((15, 50)) == "3:50pm" and db_.clock((0, 5)) == "12:05am"


def test_winter_a_run_in_the_window_waits_for_ten_to_five_and_an_earlier_one_does_nothing():
    assert db_.gate(datetime(2026, 12, 18, 12, 35, tzinfo=UTC), scheduled=True) == ("wait", 15 * 60)
    assert db_.gate(datetime(2026, 12, 18, 11, 35, tzinfo=UTC), scheduled=True)[0] == "skip"
    assert db_.gate(datetime(2026, 12, 18, 15, 35, tzinfo=PT), scheduled=True)[0] == "skip"     # the old afternoon slot


def test_summer_it_is_the_other_way_round():
    assert db_.gate(datetime(2027, 7, 1, 11, 35, tzinfo=UTC), scheduled=True) == ("wait", 15 * 60)
    assert db_.gate(datetime(2027, 7, 1, 12, 15, tzinfo=UTC), scheduled=True)[0] == "go"
    assert db_.gate(datetime(2027, 7, 1, 10, 35, tzinfo=UTC), scheduled=True)[0] == "skip"


def test_a_schedule_github_started_late_still_ships_until_twenty_past_five():
    assert db_.gate(datetime(2026, 12, 18, 4, 56, tzinfo=PT), scheduled=True) == ("go", 0.0)
    assert db_.gate(datetime(2026, 12, 18, 5, 20, tzinfo=PT), scheduled=True) == ("go", 0.0)
    assert db_.gate(datetime(2026, 12, 18, 5, 21, tzinfo=PT), scheduled=True)[0] == "skip"


def test_a_run_started_by_hand_goes_at_once():
    assert db_.gate(datetime(2026, 12, 18, 9, 0, tzinfo=PT), scheduled=False) == ("go", 0.0)


# ── what ships ───────────────────────────────────────────────────────────────

def test_a_green_clean_pull_request_with_its_line_ships():
    assert db_.verdict(_pr()) == (True, "")


@pytest.mark.parametrize("over, why", [
    ({"isDraft": True}, "draft"),
    ({"baseRefName": "some-branch"}, "not main"),
    ({"body": "no line for the founder here"}, "Changelog"),
    ({"body": "Changelog:   "}, "Changelog"),
    ({"statusCheckRollup": []}, "no checks"),
    ({"statusCheckRollup": [OK[0], {"name": "sidecar", "status": "IN_PROGRESS", "conclusion": ""}]}, "still running: sidecar"),
    ({"statusCheckRollup": [{"name": "tier1", "status": "COMPLETED", "conclusion": "FAILURE"}, OK[1]]}, "failing checks: tier1"),
    ({"statusCheckRollup": [{"context": "athletic-heart - web", "state": "PENDING"}]}, "still running"),
    ({"mergeable": "CONFLICTING"}, "conflicts"),
    ({"mergeable": "UNKNOWN"}, "could not say"),
])
def test_anything_else_is_left_out_with_the_reason(over, why):
    ok, reason = db_.verdict(_pr(**over))
    assert ok is False and why in reason


def test_a_commit_status_counts_as_a_check_too():
    assert db_.checks_state([{"context": "athletic-heart - web", "state": "SUCCESS"}]) == (True, "")


@pytest.mark.parametrize("body, line", [
    ("Changelog: reply effort is medium for everyone", "reply effort is medium for everyone"),
    ("intro\n- changelog: the check-in reads who it is texting\nmore", "the check-in reads who it is texting"),
    ("**Changelog:** tool rules moved onto their tools", "tool rules moved onto their tools"),
    ("## Changelog\nnot on the same line", None),
    (None, None),
])
def test_the_founders_line_is_read_from_the_description(body, line):
    assert db_.changelog_line(body) == line


# ── what the founder is told, and the file ───────────────────────────────────

def test_the_report_names_what_shipped_and_what_was_left_out_and_why():
    text = db_.report("2026-12-18", [_pr()], [(_pr(number=514, title="The check-in reads who it is texting"), "failing checks: tier1")])
    assert "Shipped:" in text and "#520 four food rules now sit on the tools they belong to" in text
    assert "Left out" in text and "#514 The check-in reads who it is texting: failing checks: tier1" in text


def test_a_dry_run_says_so():
    assert "nothing was merged" in db_.report("2026-12-18", [_pr()], [], dry=True)


def test_the_changelog_gets_the_lines_newest_first_under_its_marker():
    marker = "<!-- newest first; the daily batch adds lines below this one -->"
    before = f"# Coach changelog\n\nintro\n\n{marker}\n- 2026-12-17 · older line (#512)\n"
    after = db_.add_to_changelog(before, [db_.changelog_entry("2026-12-18", _pr())])
    assert after.index("#520") < after.index("#512") and after.count(marker) == 1
    assert "- 2026-12-18 · four food rules now sit on the tools they belong to (#520)" in after


def _starts():
    """Every scheduled start in the workflow, as minutes after 00:00 UTC."""
    import re
    wf = (ROOT / ".github" / "workflows" / "daily-batch.yml").read_text()
    out = []
    for mins, hours in re.findall(r'cron: "([\d,]+) ([\d\-]+) \* \* \*"', wf):
        lo, _, hi = hours.partition("-")
        for h in range(int(lo), int(hi or lo) + 1):
            out += [h * 60 + int(m) for m in mins.split(",")]
    return sorted(out)


@pytest.mark.parametrize("day,utc_offset", [(datetime(2026, 12, 21), 8), (datetime(2027, 7, 1), 7)])
def test_some_run_lands_in_the_window_however_late_github_is(day, utc_offset):
    """2026-12-18 to 20: two schedules, both started about three hours late, nothing shipped. Any lateness up to
    four hours, summer or winter, has to leave at least one run inside the window."""
    from datetime import timedelta
    for late in range(0, 241, 5):
        local = [(day + timedelta(minutes=s + late - utc_offset * 60)).replace(tzinfo=PT) for s in _starts()]
        assert any(db_.gate(t, scheduled=True)[0] != "skip" for t in local), f"{late} minutes late: no run in the window"


def test_a_missed_day_is_said_once_and_only_when_something_was_waiting():
    evening = datetime(2026, 12, 20, 7, 10, tzinfo=PT)                     # after the window
    morning, just_now = datetime(2026, 12, 20, 1, 0, tzinfo=PT), datetime(2026, 12, 20, 6, 30, tzinfo=PT)
    assert db_.missed(evening, [morning], reported=False)
    assert not db_.missed(evening, [morning], reported=True)
    assert not db_.missed(evening, [], reported=False)
    assert not db_.missed(evening, [just_now], reported=False)            # labelled after the window: tomorrow's
    assert not db_.missed(datetime(2026, 12, 20, 4, 30, tzinfo=PT), [morning], reported=False)   # too early to say
    text = db_.missed_report("2026-12-20", [_pr()])
    assert text.startswith(db_.heading("2026-12-20")) and "#520" in text and "gh workflow run" in text


def test_a_second_run_in_the_window_sees_that_the_day_is_done(monkeypatch):
    import json
    body = db_.report("2026-12-20", [_pr()], [])
    monkeypatch.setattr(db_, "log_issue", lambda: 7)
    monkeypatch.setattr(db_, "gh", lambda *a, **k: json.dumps({"comments": [{"body": body}]}))
    assert db_.reported_today("2026-12-20") and not db_.reported_today("2026-12-21")


def test_the_workflow_runs_the_script_on_a_schedule_and_by_hand():
    wf = (ROOT / ".github" / "workflows" / "daily-batch.yml").read_text()
    assert "workflow_dispatch" in wf
    assert "scripts/daily_batch.py" in wf and "contents: write" in wf and "pull-requests: write" in wf
