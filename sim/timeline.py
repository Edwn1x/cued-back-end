"""Shared, pure functions over an exported thread timeline.

Everything the capture page shows goes through `visible_slice` (nothing after the
decision time) and `reveal` (what Cued did next, only after a decision is recorded).
No database, no network, no imports from the app.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

SIM_DIR = Path(__file__).resolve().parent
FIXTURE = SIM_DIR / "fixtures" / "synthetic_thread.json"

LIMITS = [
    "Profile, memory and coaching summary are overwritten in place in prod, so the state "
    "shown for a past moment is approximate. The coaching summary is left out entirely "
    "because the only copy is today's.",
    "Tool calls are not stored, so Cued's non-message actions appear only as the rows they wrote.",
    "Photos are not kept, so a meal photo shows as '[image attached]'.",
]

# Kinds of event that are Cued (or the team) acting, as opposed to the user.
MESSAGE_KINDS = ("inbound", "outbound")
CUED_ROW_KINDS = ("meal", "reminder_set", "reminder_cancelled", "task_set", "event_logged",
                  "session_start", "target_change", "memory_fact", "workout_logged")


# ---------------------------------------------------------------------------- paths

def data_dir(override: str | os.PathLike | None = None) -> Path:
    """Where threads/, sessions/ and SYNTHESIS.md live. Default: sim/ (git-ignored subdirs)."""
    return Path(override or os.environ.get("SIM_DATA_DIR") or SIM_DIR)


def threads_dir(data=None) -> Path:
    return data_dir(data) / "threads"


def sessions_dir(data=None) -> Path:
    return data_dir(data) / "sessions"


# ---------------------------------------------------------------------------- time

def parse_t(s: str) -> datetime:
    """ISO UTC ('...Z' or offset) -> aware UTC datetime."""
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def tz_of(thread: dict) -> ZoneInfo:
    try:
        return ZoneInfo(thread.get("tz") or "America/Los_Angeles")
    except Exception:  # noqa: BLE001 - a bad tz name falls back, never breaks a sitting
        return ZoneInfo("America/Los_Angeles")


def to_local(thread: dict, t: str | datetime) -> datetime:
    dt = parse_t(t) if isinstance(t, str) else t
    return dt.astimezone(tz_of(thread))


def local_label(thread: dict, t: str | datetime) -> str:
    """'Sat Oct 17, 10:42 pm' in the user's timezone."""
    d = to_local(thread, t)
    hour = d.strftime("%I").lstrip("0") or "12"
    return f"{d.strftime('%a %b')} {d.day}, {hour}:{d.strftime('%M')} {d.strftime('%p').lower()}"


def from_local(thread: dict, local_naive_iso: str) -> datetime:
    """'2026-10-17T22:30' in the user's timezone -> aware UTC."""
    d = datetime.fromisoformat(local_naive_iso)
    if d.tzinfo is None:
        d = d.replace(tzinfo=tz_of(thread))
    return d.astimezone(timezone.utc)


# ---------------------------------------------------------------------------- io

def load_thread(thread_id: str, data=None) -> dict:
    path = threads_dir(data) / f"{thread_id}.json"
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_json(path: Path, default=None):
    if not path.exists():
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def events(thread: dict) -> list[dict]:
    return thread.get("events") or []


# ---------------------------------------------------------------------------- slices

def visible_slice(thread: dict, t: str) -> list[dict]:
    """Every event at or before the decision time. The ONLY way history reaches the page.

    `followed` (what happened after an outbound message) is future information, so it is
    stripped here; it is used by the synthesis only.
    """
    cut = parse_t(t)
    out = []
    for e in events(thread):
        if parse_t(e["t"]) <= cut:
            if "followed" in e:
                e = {k: v for k, v in e.items() if k != "followed"}
            out.append(e)
    return out


def reveal(thread: dict, point: dict) -> dict:
    """What Cued actually did in the window after a decision point.

    Called only once a decision for the point is on file. Outcomes ('followed') stay out:
    they describe a later time than the next decision point may be at.
    """
    start, end = parse_t(point["t"]), parse_t(point["reveal_until"])
    sent, team, ticks, rows = [], [], [], []
    for e in events(thread):
        t = parse_t(e["t"])
        if not (start < t <= end):
            continue
        slim = {k: v for k, v in e.items() if k != "followed"}
        if e["kind"] == "outbound":
            (team if e.get("sender") == "human" else sent).append(slim)
        elif e["kind"] == "tick_silent":
            ticks.append(slim)
        elif e["kind"] in CUED_ROW_KINDS:
            rows.append(slim)
    words = [e for e in sent if e.get("sender") != "tapback"]
    if words:
        action = "sent"
    elif sent:
        action = "tapback_only"
    else:
        action = "silent"
    return {
        "action": action,
        "window_end": point["reveal_until"],
        "sent": sent,
        "team_sent": team,
        "silent_looks": _collapse_ticks(ticks),
        "silent_look_count": len(ticks),
        "rows_written": rows,
    }


def _collapse_ticks(ticks: list[dict], cap: int = 8) -> list[dict]:
    """Consecutive identical reasons collapse to one line with a count."""
    out: list[dict] = []
    for tk in ticks:
        reason = (tk.get("reason") or "").strip()
        if out and out[-1]["reason"] == reason:
            out[-1]["count"] += 1
            out[-1]["last_t"] = tk["t"]
        else:
            out.append({"t": tk["t"], "last_t": tk["t"], "reason": reason, "count": 1})
    return out[:cap]


# ---------------------------------------------------------------------------- state

def _local_day_bounds(thread: dict, t: datetime) -> tuple[datetime, datetime]:
    loc = t.astimezone(tz_of(thread))
    start = loc.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc), (start + timedelta(days=1)).astimezone(timezone.utc)


def _ago(delta: timedelta) -> str:
    mins = int(delta.total_seconds() // 60)
    if mins < 60:
        return f"{mins} min"
    if mins < 48 * 60:
        return f"{mins // 60} h {mins % 60} min"
    return f"{mins // (60 * 24)} days"


def state_at(thread: dict, t: str, commitments: list[dict] | None = None) -> dict:
    """The state Cued had at a moment, rebuilt from timestamped rows. Approximate (see LIMITS)."""
    cut = parse_t(t)
    past = [e for e in events(thread) if parse_t(e["t"]) <= cut]
    user = thread.get("user") or {}
    setup_at = user.get("setup_completed_at")
    setup_done = bool(setup_at) and parse_t(setup_at) <= cut

    profile = dict(user.get("form") or {})
    if setup_done:
        profile.update(user.get("setup") or {})

    # Targets: last change on file before now, else the profile's (only once setup is done).
    targets = None
    for e in past:
        if e["kind"] == "target_change":
            targets = {"calories": e.get("new_target"), "protein_g": e.get("new_protein"),
                       "from": "target change " + local_label(thread, e["t"])}
    if targets is None and setup_done and (user.get("targets") or {}).get("calories"):
        targets = dict(user["targets"], **{"from": "profile (today's value)"})

    day_start, day_end = _local_day_bounds(thread, cut)
    week_start = cut - timedelta(days=7)

    def live(m):  # a meal counted now: logged, and not deleted before now
        d = m.get("deleted_at")
        return not (d and parse_t(d) <= cut)

    meals = [e for e in past if e["kind"] == "meal" and live(e)]
    today = [m for m in meals if day_start <= parse_t(m.get("eaten_at") or m["t"]) < day_end]
    wk_meals = [m for m in meals if parse_t(m.get("eaten_at") or m["t"]) >= week_start]
    by_day: dict[str, int] = {}
    for m in wk_meals:
        d = to_local(thread, m.get("eaten_at") or m["t"]).date().isoformat()
        by_day[d] = by_day.get(d, 0) + (m.get("calories") or 0)

    sessions = [e for e in past if e["kind"] in ("session_end", "workout_logged")
                and (e["kind"] == "workout_logged" or e.get("status") == "done")]
    # A card session and the legacy workout row can both record one session: count days.
    train_days = sorted({to_local(thread, s["t"]).date() for s in sessions})
    week_days = [d for d in train_days if d >= to_local(thread, week_start).date()]
    weighs = [e for e in past if e["kind"] == "weigh_in"]

    cancelled = {e.get("reminder_id") for e in past if e["kind"] == "reminder_cancelled"}
    reminders = [{"text": e.get("text"), "local_time": e.get("local_time"), "days": e.get("recur_days"),
                  "every_hours": e.get("every_hours"), "source": e.get("source")}
                 for e in past if e["kind"] == "reminder_set" and e.get("reminder_id") not in cancelled]

    upcoming = []
    for e in past:
        if e["kind"] != "event_logged" or not e.get("occurred_at"):
            continue
        when = parse_t(e["occurred_at"])
        gone = e.get("deleted_at") and parse_t(e["deleted_at"]) <= cut
        if cut <= when <= cut + timedelta(days=7) and not gone:
            upcoming.append({"title": e.get("title"), "when": local_label(thread, e["occurred_at"]),
                             "source": e.get("source")})

    memory: dict[str, list[str]] = {}
    for e in past:
        if e["kind"] == "memory_fact":
            memory.setdefault(e.get("category") or "other", []).append(e.get("text") or "")

    last_in = next((e for e in reversed(past) if e["kind"] == "inbound"), None)
    last_out = next((e for e in reversed(past) if e["kind"] == "outbound"), None)
    since_in: dict[str, int] = {}
    if last_in:
        for e in past:
            if e["kind"] == "outbound" and parse_t(e["t"]) > parse_t(last_in["t"]):
                lab = e.get("sender_label") or e.get("sender") or "unknown"
                since_in[lab] = since_in.get(lab, 0) + 1

    said = []
    for c in commitments or []:
        if c.get("state") == "confirmed" and parse_t(c["said_at"]) <= cut:
            due = c.get("due_local")
            if due and from_local(thread, due) < cut - timedelta(hours=24):
                continue
            said.append({"quote": c.get("quote"), "said": local_label(thread, c["said_at"]),
                         "due": local_label(thread, from_local(thread, due)) if due else None})

    return {
        "approximate": True,
        "setup_finished": setup_done,
        "profile": profile,
        "program": (user.get("program") if setup_done else None),
        "targets": targets,
        "today": {"meals": [{"text": m.get("text"), "calories": m.get("calories"),
                             "protein_g": m.get("protein_g")} for m in today],
                  "calories": sum(m.get("calories") or 0 for m in today),
                  "protein_g": sum(m.get("protein_g") or 0 for m in today)},
        "last_7_days": {"sessions_done": len(week_days),
                        "days_with_food_logged": len(by_day),
                        "avg_calories_on_logged_days": (round(sum(by_day.values()) / len(by_day))
                                                        if by_day else None)},
        "sessions_total": len(train_days),
        "last_session": ({"when": local_label(thread, sessions[-1]["t"]),
                          "what": sessions[-1].get("template") or sessions[-1].get("workout_type")}
                         if sessions else None),
        "weigh_ins": {"count": len(weighs),
                      "last": ({"lbs": weighs[-1].get("weight_lbs"),
                                "when": local_label(thread, weighs[-1]["t"])} if weighs else None)},
        "reminders_active": reminders,
        "upcoming_events": upcoming[:12],
        "memory": memory,
        "since_their_last_text": (_ago(cut - parse_t(last_in["t"])) if last_in else None),
        "since_last_outbound": (_ago(cut - parse_t(last_out["t"])) if last_out else None),
        "sent_since_their_last_text": since_in,
        "they_said_they_would": said,
    }
