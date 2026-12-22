"""The daily batch: merge the green pull requests labelled `daily-batch`, once a day, at 4:50am Pacific.

Run by .github/workflows/daily-batch.yml (and by hand with `python scripts/daily_batch.py --dry-run`).

Why it exists (founder, 2026-12-17): a change to prompt text, tool text, the model, reply effort or another
reply setting makes every cached copy of the coach's prompt be stored again, so those changes ship together,
once a day. Reminders inside agent sessions turned out not to be reliable enough to do it.

When (founder, 2026-12-21: "can we have batches ship sometime tonight during a time of least activity"): 4:50am
Pacific. In the four weeks to 12-21, 4:30 to 5:00am had 3 texts in from people, the fewest of any half hour (3pm to
4pm had 108). The night's memory tidy (4:00) and person pages (4:20 to about 4:35) are done by then, and the next
jobs (dining menus, school dates, targets) start at 5:30. It was 3:50pm before, to land just ahead of the prompt
cache's own reset at 00:00 UTC; that saved one re-store of a few cached prompts on batch days, which is less than a
deploy in the middle of the afternoon's busiest hour costs the people texting.

What it does, in order:
  1. GitHub starts it many times a night, often hours late. The first run that is really going between
     4:00 and 5:20am Pacific waits until 4:50am and ships; the others do nothing. One that comes after 5:20
     on a day when something was waiting and nothing ran says so (no silent missed day).
  2. Takes every open, non-draft pull request into `main` that carries the label, oldest first.
  3. Ships one only if: its checks are all green and none is still running, it merges cleanly, and its
     description has a line starting `Changelog:` (the one line the founder reads).
  4. After the merges, adds those lines to COACH_CHANGELOG.md in one commit.
  5. Tells the founder what shipped and what was left out, and why: a comment on the issue titled
     "Daily batch log" (created the first time), and the run's summary page.

A pull request it leaves out keeps its label and is looked at again tomorrow.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")
LABEL = "daily-batch"
LOG_ISSUE_TITLE = "Daily batch log"
CHANGELOG = "COACH_CHANGELOG.md"
OPEN_AT = (4, 0)            # a scheduled run that starts before this does nothing
SHIP_AT = (4, 50)           # 4:50am Pacific: the quietest half hour, after the nightly jobs
GIVE_UP_AT = (5, 20)        # a schedule GitHub started this late does not ship (jobs start at 5:30)
LATE_AFTER = 8              # minutes after SHIP_AT that the report calls late
GREEN = {"SUCCESS", "NEUTRAL", "SKIPPED"}


# ── the decisions (pure, tested in tests/tier1/test_daily_batch.py) ──────────

def clock(hm: tuple[int, int]) -> str:
    """(4, 50) -> '4:50am'."""
    h, m = hm
    return f"{h % 12 or 12}:{m:02d}{'am' if h < 12 else 'pm'}"


def _at(local: datetime, hm: tuple[int, int]) -> datetime:
    return local.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)


def gate(now: datetime, *, scheduled: bool) -> tuple[str, float]:
    """('wait', seconds) | ('go', 0) | ('skip', 0) for a run that starts at `now` (any timezone).
    A run started by hand always goes. A scheduled run acts only between OPEN_AT and GIVE_UP_AT Pacific."""
    if not scheduled:
        return ("go", 0.0)
    local = now.astimezone(PACIFIC)
    ship = _at(local, SHIP_AT)
    if not (_at(local, OPEN_AT) <= local <= _at(local, GIVE_UP_AT)):
        return ("skip", 0.0)
    if local < ship:
        return ("wait", (ship - local).total_seconds())
    return ("go", 0.0)


def missed(now: datetime, waiting_since: list[datetime], reported: bool) -> bool:
    """Whether today's batch was missed: the window is over, nothing was reported for today, and at least one
    pull request had its label before today's ship time (one labelled after it is simply tomorrow's)."""
    local = now.astimezone(PACIFIC)
    if reported or (local.hour, local.minute) <= GIVE_UP_AT:
        return False
    ship = _at(local, SHIP_AT)
    return any(t.astimezone(PACIFIC) < ship for t in waiting_since)


def missed_report(day: str, prs: list[dict]) -> str:
    return "\n".join([heading(day), f"Nothing shipped: GitHub did not start a run between {clock(OPEN_AT)} and "
                                     f"{clock(GIVE_UP_AT)} Pacific today.", "",
                      f"Still waiting (they go at the next {clock(SHIP_AT)}):"]
                     + [f"- #{p['number']} {p.get('title', '')}" for p in prs]
                     + ["", "To ship them now instead: `gh workflow run daily-batch.yml -f dry_run=false`."])


def heading(day: str) -> str:
    """The first line of a day's comment. Also how a later run sees that the day is done."""
    return f"**Daily batch, {day}**"


def changelog_line(body: str | None) -> str | None:
    """The pull request's one line for the founder: the first line of its description that starts with
    `Changelog:` (any case, a leading `-` or `*` or `**` allowed). None when there is none or it is empty."""
    for raw in (body or "").splitlines():
        m = re.match(r"^\s*(?:[-*]\s*)?\**\s*changelog\s*\**\s*:\s*\**\s*(.+?)\s*$", raw, flags=re.I)
        if m and m.group(1).strip(" *_"):
            return m.group(1).strip()
    return None


def checks_state(rollup: list | None) -> tuple[bool, str]:
    """(green, why not). Green = at least one check, none running, none failed."""
    items = rollup or []
    if not items:
        return (False, "no checks have run on it")
    running, failed = [], []
    for c in items:
        name = c.get("name") or c.get("context") or "check"
        status = (c.get("status") or "").upper()            # check runs: QUEUED | IN_PROGRESS | COMPLETED
        result = (c.get("conclusion") or c.get("state") or "").upper()   # statuses carry `state`
        if status and status != "COMPLETED":
            running.append(name)
        elif result in ("PENDING", "EXPECTED", ""):
            running.append(name)
        elif result not in GREEN:
            failed.append(name)
    if failed:
        return (False, "failing checks: " + ", ".join(sorted(set(failed))))
    if running:
        return (False, "checks still running: " + ", ".join(sorted(set(running))))
    return (True, "")


def verdict(pr: dict) -> tuple[bool, str]:
    """(ship it, why not) for one labelled pull request as `gh pr view --json ...` returns it."""
    if pr.get("isDraft"):
        return (False, "it is a draft")
    if (pr.get("baseRefName") or "main") != "main":
        return (False, f"it targets {pr.get('baseRefName')}, not main")
    if not changelog_line(pr.get("body")):
        return (False, "its description has no `Changelog:` line")
    green, why = checks_state(pr.get("statusCheckRollup"))
    if not green:
        return (False, why)
    if (pr.get("mergeable") or "").upper() != "MERGEABLE":
        return (False, "it does not merge cleanly (conflicts with main)" if (pr.get("mergeable") or "").upper() == "CONFLICTING"
                else "GitHub could not say whether it merges cleanly")
    return (True, "")


def changelog_entry(day: str, pr: dict) -> str:
    return f"- {day} · {changelog_line(pr.get('body'))} (#{pr['number']})"


def add_to_changelog(text: str, entries: list[str]) -> str:
    """`entries` go in right under the marker line, newest first; a file without the marker gets them at the end."""
    marker = "<!-- newest first; the daily batch adds lines below this one -->"
    block = "\n".join(entries)
    if marker in text:
        return text.replace(marker, marker + "\n" + block, 1)
    return text.rstrip("\n") + "\n" + block + "\n"


def report(day: str, shipped: list[dict], left: list[tuple[dict, str]], *, late: bool = False, dry: bool = False) -> str:
    lines = [heading(day) + (" (dry run: nothing was merged)" if dry else "")]
    if late:
        lines.append(f"GitHub started this run late, so it shipped after {clock(SHIP_AT)} Pacific.")
    if shipped:
        lines.append("")
        lines.append("Shipped:" if not dry else "Would ship:")
        lines += [f"- #{p['number']} {changelog_line(p.get('body'))}" for p in shipped]
    if left:
        lines.append("")
        lines.append("Left out (still labelled, looked at again tomorrow):")
        lines += [f"- #{p['number']} {p.get('title', '')}: {why}" for p, why in left]
    if not shipped and not left:
        lines.append("Nothing carried the `daily-batch` label.")
    return "\n".join(lines)


# ── talking to GitHub (the `gh` CLI the runner already has) ──────────────────

FIELDS = "number,title,body,isDraft,baseRefName,mergeable,statusCheckRollup,url"


def gh(*args: str, check: bool = True) -> str:
    out = subprocess.run(["gh", *args], capture_output=True, text=True)
    if check and out.returncode != 0:
        raise RuntimeError(f"gh {' '.join(args[:3])} failed: {out.stderr.strip()[:400]}")
    return out.stdout


def labelled() -> list[dict]:
    nums = json.loads(gh("pr", "list", "--state", "open", "--label", LABEL, "--base", "main", "--limit", "50", "--json", "number"))
    return [view(n["number"]) for n in sorted(nums, key=lambda n: n["number"])]


def view(number: int) -> dict:
    """One pull request, asked again while GitHub is still working out whether it merges (it does that lazily,
    and again after every merge into main)."""
    pr: dict = {}
    for _ in range(10):
        pr = json.loads(gh("pr", "view", str(number), "--json", FIELDS))
        if (pr.get("mergeable") or "").upper() != "UNKNOWN":
            break
        time.sleep(4)
    return pr


def log_issue() -> int | None:
    found = json.loads(gh("issue", "list", "--state", "open", "--search", f'"{LOG_ISSUE_TITLE}" in:title', "--json", "number,title"))
    return next((i["number"] for i in found if i["title"] == LOG_ISSUE_TITLE), None)


def reported_today(day: str) -> bool:
    """Whether a run already wrote today's comment (shipped, left out, or missed)."""
    number = log_issue()
    if number is None:
        return False
    comments = json.loads(gh("issue", "view", str(number), "--json", "comments")).get("comments") or []
    return any((c.get("body") or "").startswith(heading(day)) for c in comments[-20:])


def labelled_at(number: int) -> datetime:
    """When the pull request last got the label."""
    repo = os.environ.get("GITHUB_REPOSITORY") or gh("repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner").strip()
    events = json.loads(gh("api", f"repos/{repo}/issues/{number}/events?per_page=100"))
    times = [e["created_at"] for e in events if e.get("event") == "labeled" and (e.get("label") or {}).get("name") == LABEL]
    return datetime.fromisoformat((times or ["1970-01-01T00:00:00Z"])[-1].replace("Z", "+00:00"))


def tell_the_founder(text: str) -> None:
    number = log_issue()
    if number is None:
        url = gh("issue", "create", "--title", LOG_ISSUE_TITLE, "--body",
                 "One comment per day from the daily batch (`scripts/daily_batch.py`): what shipped, what was left out and why.").strip()
        number = int(url.rsplit("/", 1)[-1])
    owner = os.environ.get("GITHUB_REPOSITORY_OWNER")
    gh("issue", "comment", str(number), "--body", text + (f"\n\n@{owner}" if owner else ""))


def write_changelog(entries: list[str]) -> None:
    subprocess.run(["git", "pull", "--quiet", "origin", "main"], check=True)
    old = open(CHANGELOG).read() if os.path.exists(CHANGELOG) else "# Coach changelog\n"
    open(CHANGELOG, "w").write(add_to_changelog(old, entries))
    subprocess.run(["git", "config", "user.name", "github-actions[bot]"], check=True)
    subprocess.run(["git", "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com"], check=True)
    subprocess.run(["git", "add", CHANGELOG], check=True)
    subprocess.run(["git", "commit", "--quiet", "-m", f"Coach changelog: {len(entries)} line(s) from the daily batch"], check=True)
    subprocess.run(["git", "push", "--quiet", "origin", "HEAD:main"], check=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="say what would ship; merge nothing, comment nowhere")
    ap.add_argument("--scheduled", action="store_true", help="apply the 4:50am Pacific gate (the workflow's schedule passes this)")
    args = ap.parse_args()

    now = datetime.now(tz=PACIFIC)
    what, wait_s = gate(now, scheduled=args.scheduled)
    if what == "skip" and not args.dry_run:
        waiting = labelled()
        today = now.strftime("%Y-%m-%d")
        if waiting and missed(now, [labelled_at(p["number"]) for p in waiting], reported_today(today)):
            text = missed_report(today, waiting)
            print(text)
            tell_the_founder(text)
            return 0
    if what == "skip":
        print(f"Not the batch hour in Pacific time ({now:%H:%M}); nothing to do.")
        return 0
    if what == "wait":
        print(f"Waiting {wait_s / 60:.1f} min for {clock(SHIP_AT)} Pacific.")
        time.sleep(wait_s)
    if args.scheduled and reported_today(datetime.now(tz=PACIFIC).strftime("%Y-%m-%d")):
        print("Today's batch already ran; nothing to do.")
        return 0
    started = datetime.now(tz=PACIFIC)
    late = args.scheduled and started > _at(started, SHIP_AT) + timedelta(minutes=LATE_AFTER)
    day = started.strftime("%Y-%m-%d")

    shipped: list[dict] = []
    left: list[tuple[dict, str]] = []
    for pr in labelled():
        if shipped:
            pr = view(pr["number"])                     # main has moved: ask again whether it still merges
        ok, why = verdict(pr)
        if not ok:
            left.append((pr, why))
            continue
        if not args.dry_run:
            try:
                gh("pr", "merge", str(pr["number"]), "--merge")
            except RuntimeError as e:
                left.append((pr, f"the merge was refused ({e})"))
                continue
        shipped.append(pr)

    text = report(day, shipped, left, late=late, dry=args.dry_run)
    print(text)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        open(summary, "a").write(text + "\n")
    if args.dry_run:
        return 0
    if shipped:
        try:
            write_changelog([changelog_entry(day, p) for p in shipped])
        except Exception as e:  # noqa: BLE001 — the merges are done; say that the file was not updated
            text += f"\n\nThe changelog file could not be updated ({e}); the lines above are the record."
    if shipped or left:
        tell_the_founder(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
