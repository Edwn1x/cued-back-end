"""Export one ordered event timeline per thread from prod, READ-ONLY.

    python -m sim.export_thread --users 88,86,89

This is the only module in sim/ that touches the database. The connection is opened
with default_transaction_read_only=on and every query runs inside one read-only
transaction that is rolled back. Output goes to the git-ignored sim/threads/.

Query shapes follow the messages-only script in belgrade/.context/analytics/; the
code is new. Known limits are recorded in every export (timeline.LIMITS).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sim import timeline as tl

SCHEMA = 2
PGURL_FILE = Path("~/.cache/cued/.pgurl").expanduser()

# Profile fields that come from the sign-up form (known from day 0) versus fields the
# setup chat fills (shown only once setup finished, to avoid leaking later answers).
FORM_FIELDS = ("name", "age", "gender", "occupation", "goal", "biggest_obstacle", "experience",
               "equipment", "diet", "restrictions", "existing_tools", "signup_source")
SETUP_FIELDS = ("height_ft", "height_in", "weight_lbs", "injuries", "activity_level", "avg_steps",
                "cooking_situation", "wake_time", "sleep_time", "workout_time", "workout_days",
                "confirmed_training_days", "current_split", "confirmed_training_split", "which_gym",
                "reported_intake", "checkin_level")
MILESTONES = (("activated_at", "activated"), ("onboarding_completed_at", "setup_finished"),
              ("imessage_opted_in_at", "imessage_opted_in"), ("card_setup_at", "card_setup_sent"),
              ("card_opened_at", "card_first_opened"), ("first_reply_at", "first_reply"))

# message_type -> (sender key, label shown on the page). Anything else is 'unknown'.
REPLY_TYPES = {"freeform", "image", "food_photo", "workout_log", "receipt_photo"}
SENDERS = {
    "admin": ("human", "typed by the Cued team"),
    "heartbeat": ("heartbeat", "heartbeat (model decided to speak)"),
    "reminder": ("reminder", "reminder (code clock, model wording)"),
    "water_reminder": ("water", "water ping (code clock)"),
    "reminder_checkin": ("reminder_checkin", "quiet check-in (code template)"),
    "onboarding": ("onboarding", "setup chat (onboarding agent)"),
    "onboarding_bigask": ("onboarding", "setup chat, big ask (onboarding agent)"),
    "onboarding_nudge": ("onboarding_nudge", "setup re-engage sweep (code clock)"),
    "onboarding_nudge_more": ("onboarding_nudge", "setup re-engage sweep (code clock)"),
    "onboarding_nudge_failed": ("onboarding_nudge", "setup re-engage sweep (code clock)"),
    "waitlist_hold": ("code", "waitlist holding line (code template)"),
    "gym_dead": ("gym_beat", "gym-quiet beat (code)"),
    "gym_line_d1": ("gym_beat", "gym line beat (code)"),
    "gym_line_d2": ("gym_beat", "gym line beat (code)"),
    "gym_optin_ask": ("gym_beat", "gym beat opt-in ask (code)"),
    "gym_summon": ("gym_beat", "gym line summon (code)"),
    "gym_reply": ("gym_beat", "gym beat reply (code)"),
    "water_offer": ("setup_step", "water offer (code template)"),
    "water_offer_reply": ("setup_step", "water offer reply (code)"),
    "connect_offer": ("setup_step", "connect offer (code template)"),
    "connect_link": ("setup_step", "connect link (code)"),
    "integration_connected": ("setup_step", "integration connected (code)"),
    "card_setup": ("setup_step", "card setup step (code)"),
    "routine_capture_offer": ("setup_step", "routine capture offer (code)"),
    "program_brief": ("setup_step", "program brief (code-built)"),
    "program_brief_reply": ("setup_step", "program brief reply (code)"),
    "workout_intro": ("card", "card intro (model wording)"),
    "workout_card": ("card", "workout card"),
    "workout_summary": ("card", "session summary (code template)"),
    "workout_review": ("card", "post-session review (model wording)"),
    "workout_set": ("card", "card set line (code)"),
    "workout_exercise": ("card", "card exercise line (code)"),
    "stat_card_macros": ("stat_card", "stat card"),
    "stat_card_rsf": ("stat_card", "stat card"),
    "stat_card_week": ("stat_card", "stat card"),
    "poll": ("poll", "poll"),
    "poll_question": ("poll", "poll question"),
    "task": ("task", "scheduled task (code clock, model wording)"),
    "reaction": ("tapback", "tapback"),
    "optout_confirm": ("code", "opt-out handler (code)"),
    "optout_pause": ("code", "opt-out handler (code)"),
    "optout_goodbye": ("code", "opt-out handler (code)"),
    "goodnight": ("code", "goodnight line (code)"),
    "outage_note": ("code", "outage note (code)"),
    "study_room_link": ("code", "study room link (tool)"),
    "pantry": ("code", "pantry line (code)"),
    "inbound_recovery": ("code", "recovery note (code)"),
}
REMINDER_SOURCE_LABEL = {
    "program": "program gym ping (code clock, model wording)",
    "rearm": "re-armed gym reminder (code)",
    "offer": "reminder from the water offer (code clock)",
    "model": "reminder the coach set in a reply (code clock, model wording)",
    "onboarding": "reminder set during setup (code clock)",
    "admin": "reminder set by the team (code clock)",
}


def _url() -> str:
    url = os.environ.get("SIM_DATABASE_URL")
    if not url and PGURL_FILE.exists():
        url = PGURL_FILE.read_text().strip()
    if not url:
        sys.exit("no database url: set SIM_DATABASE_URL or put it in ~/.cache/cued/.pgurl")
    return url


def connect():
    """A connection that cannot write: read-only at the session level and per transaction."""
    import psycopg  # imported here so nothing else in sim/ needs a database driver
    conn = psycopg.connect(_url(), connect_timeout=15,
                           options="-c default_transaction_read_only=on -c statement_timeout=30000")
    conn.read_only = True
    return conn


def _utc(dt) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)   # prod stores naive UTC
    return tl.iso(dt)


def _rows(cur, sql: str, params=()) -> list[dict]:
    cur.execute(sql, params)
    cols = [c.name for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def _user_columns(cur) -> set[str]:
    cur.execute("select column_name from information_schema.columns "
                "where table_schema='public' and table_name='users'")
    return {r[0] for r in cur.fetchall()}


def _sender(row: dict, last_inbound_at, reminders: list[dict], tz) -> tuple[str, str]:
    mtype = row["message_type"] or "freeform"
    at = row["created_at"]
    if mtype in REPLY_TYPES:
        # send_sms defaults to 'freeform', so an untyped code send looks like a reply.
        if last_inbound_at is not None and (at - last_inbound_at) <= timedelta(minutes=15):
            return "reply", "reply (model, the main loop)"
        return "unknown", f"unknown sender (type '{mtype}', no inbound in the 15 min before)"
    if mtype == "reminder":
        local = at.replace(tzinfo=timezone.utc).astimezone(tz)
        hhmm, dow = local.strftime("%H:%M"), local.strftime("%a").lower()
        hits = []
        for r in reminders:
            if r["created_at"] > at or r["every_hours"]:
                continue
            if r["cancelled_at"] and r["cancelled_at"] < at - timedelta(minutes=5):
                continue
            try:
                rh, rm = (int(x) for x in (r["local_time"] or "").split(":"))
            except ValueError:
                continue
            off = abs((local.hour * 60 + local.minute) - (rh * 60 + rm))
            days = (r["recur_days"] or "").lower()
            if off <= 3 and (not days or dow in days):
                hits.append(r)
        sources = {h["source"] or "model" for h in hits}
        if len(sources) == 1:
            src = sources.pop()
            return "reminder", REMINDER_SOURCE_LABEL.get(src, f"reminder (source {src})")
        return "reminder", f"reminder (code clock; row not identified at {hhmm})"
    if mtype in SENDERS:
        return SENDERS[mtype]
    return "unknown", f"unknown sender (type '{mtype}')"


def _program_summary(prog) -> dict | None:
    if not isinstance(prog, dict):
        return None
    keep = {k: prog.get(k) for k in ("split", "level", "goal", "equipment", "days", "day_map",
                                     "times", "cycle", "constraints") if prog.get(k) is not None}
    return keep or None


def export_user(cur, uid: int, exported_at: datetime) -> dict:
    cols = _user_columns(cur)
    want = set(FORM_FIELDS) | set(SETUP_FIELDS) | {m[0] for m in MILESTONES} | {
        "id", "created_at", "user_timezone", "onboarding_step", "preferred_channel", "opted_out",
        "calorie_target", "protein_target", "targets_source", "program", "user_profile_memory",
        "waitlist_status"}
    sel = sorted(want & cols)
    urow = _rows(cur, f"select {', '.join(sel)} from users where id = %s", (uid,))
    if not urow:
        raise SystemExit(f"user {uid} not found")
    u = urow[0]
    from zoneinfo import ZoneInfo
    tzname = u.get("user_timezone") or "America/Los_Angeles"
    try:
        tz = ZoneInfo(tzname)
    except Exception:  # noqa: BLE001
        tzname, tz = "America/Los_Angeles", ZoneInfo("America/Los_Angeles")

    ev: list[dict] = []

    def add(kind: str, at, **fields):
        if at is None:
            return
        ev.append({"kind": kind, "t": _utc(at), **{k: v for k, v in fields.items() if v is not None}})

    add("signup", u["created_at"], text="signed up")
    for col, name in MILESTONES:
        if u.get(col):
            add("milestone", u[col], text=name)

    reminders = _rows(cur, "select id, text, local_time, recur_days, source, created_at, cancelled_at, "
                           "every_hours, active, sent_count from reminders where user_id = %s "
                           "order by created_at", (uid,))
    for r in reminders:
        add("reminder_set", r["created_at"], reminder_id=r["id"], text=r["text"],
            local_time=r["local_time"], recur_days=r["recur_days"], every_hours=r["every_hours"],
            source=r["source"])
        if r["cancelled_at"]:
            add("reminder_cancelled", r["cancelled_at"], reminder_id=r["id"], text=r["text"])

    polls = _rows(cur, "select source, title, created_at from poll_attempts where user_id = %s", (uid,))

    msgs = _rows(cur, "select id, direction, body, message_type, created_at, channel, delivery_status "
                      "from messages where user_id = %s order by created_at, id", (uid,))
    last_in = None
    for m in msgs:
        if m["direction"] == "in":
            last_in = m["created_at"]
            add("inbound", m["created_at"], msg_id=m["id"], text=m["body"], channel=m["channel"])
            continue
        sender, label = _sender(m, last_in, reminders, tz)
        if sender == "poll":
            near = [p for p in polls if abs((p["created_at"] - m["created_at"]).total_seconds()) <= 90]
            if near:
                label = f"poll (sent by {near[0]['source']})"
        add("outbound", m["created_at"], msg_id=m["id"], text=m["body"], channel=m["channel"],
            sender=sender, sender_label=label, raw_type=m["message_type"],
            status=(m["delivery_status"] if m["delivery_status"] == "failed" else None))

    for m in _rows(cur, "select id, eaten_at, logged_at, description, calories, protein_g, source, "
                        "confidence, deleted_at from meals where user_id = %s", (uid,)):
        add("meal", m["logged_at"] or m["eaten_at"], meal_id=m["id"], text=m["description"],
            eaten_at=_utc(m["eaten_at"]), calories=m["calories"], protein_g=m["protein_g"],
            source=m["source"], confidence=m["confidence"], deleted_at=_utc(m["deleted_at"]))

    sessions = _rows(cur, "select id, date, template_key, status, started_at, finished_at, "
                          "total_volume_lb, pr_count, closed_via from workout_sessions "
                          "where user_id = %s", (uid,))
    sets = _rows(cur, "select l.session_id, l.exercise_label, l.exercise, l.actual_weight, "
                      "l.actual_reps, l.done_at, l.source from set_logs l join workout_sessions s "
                      "on s.id = l.session_id where s.user_id = %s and l.done and l.done_at is not null",
                 (uid,)) if sessions else []
    for s in sessions:
        done_sets = [x for x in sets if x["session_id"] == s["id"]]
        add("session_start", s["started_at"] or s["date"], session_id=s["id"], template=s["template_key"],
            text=f"card session opened: {s['template_key']}")
        if s["finished_at"]:
            add("session_end", s["finished_at"], session_id=s["id"], template=s["template_key"],
                status=s["status"], sets_done=len(done_sets), volume_lb=s["total_volume_lb"],
                pr_count=s["pr_count"], closed_via=s["closed_via"],
                text=f"card session {s['status']}: {s['template_key']}, {len(done_sets)} sets")
    for x in sets:
        add("set", x["done_at"], session_id=x["session_id"],
            text=f"{x['exercise_label'] or x['exercise']}: {x['actual_weight']} x {x['actual_reps']}",
            source=x["source"])

    for w in _rows(cur, "select id, date, workout_type, exercises, deleted_at from workouts "
                        "where user_id = %s", (uid,)):
        n = len(w["exercises"]) if isinstance(w["exercises"], (list, dict)) else None
        add("workout_logged", w["date"], workout_id=w["id"], workout_type=w["workout_type"],
            text=f"workout logged: {w['workout_type']}" + (f" ({n} exercises)" if n else ""),
            deleted_at=_utc(w["deleted_at"]))

    for w in _rows(cur, "select weighed_at, weight_lbs, notes from weight_logs where user_id = %s", (uid,)):
        add("weigh_in", w["weighed_at"], weight_lbs=w["weight_lbs"], text=f"weigh-in: {w['weight_lbs']} lb")

    for t in _rows(cur, "select id, goal, kind, run_at, status, source, created_at, result "
                        "from agent_tasks where user_id = %s", (uid,)):
        add("task_set", t["created_at"], task_id=t["id"], text=t["goal"], run_at=_utc(t["run_at"]),
            task_kind=t["kind"], source=t["source"])

    for e in _rows(cur, "select id, title, raw_text, event_type, occurred_at, source, created_at, "
                        "deleted_at, all_day from events where user_id = %s", (uid,)):
        add("event_logged", e["created_at"] or e["occurred_at"], event_id=e["id"],
            title=e["title"] or (e["raw_text"] or "")[:80], text=e["title"] or (e["raw_text"] or "")[:80],
            occurred_at=_utc(e["occurred_at"]), source=e["source"], deleted_at=_utc(e["deleted_at"]))

    for a in _rows(cur, "select at, old_target, new_target, changed, reason from target_adjustments "
                        "where user_id = %s", (uid,)):
        if a["changed"]:
            add("target_change", a["at"], old_target=a["old_target"], new_target=a["new_target"],
                text=f"calorie target {a['old_target']} -> {a['new_target']}: {a['reason']}")

    ticks = _rows(cur, "select decided_at, spoke, reason, message from heartbeat_ticks "
                       "where user_id = %s order by decided_at", (uid,))
    spoke = [t for t in ticks if t["spoke"]]
    for t in ticks:
        if not t["spoke"]:
            add("tick_silent", t["decided_at"], reason=t["reason"],
                text=f"heartbeat looked and stayed silent: {t['reason']}")

    for a in _rows(cur, "select day, signal, first_at, last_at, count from activity_days "
                        "where user_id = %s", (uid,)):
        if a["signal"] != "inbound":
            add("activity", a["first_at"], signal=a["signal"], count=a["count"], last_at=_utc(a["last_at"]),
                text=f"{a['signal']} x{a['count']}")

    mem = u.get("user_profile_memory")
    if isinstance(mem, str):
        try:
            mem = json.loads(mem)
        except ValueError:
            mem = None
    if isinstance(mem, dict):
        for cat, entries in mem.items():
            for ent in entries if isinstance(entries, list) else []:
                ts = ent.get("ts") if isinstance(ent, dict) else None
                if ts:
                    ev.append({"kind": "memory_fact", "t": tl.iso(tl.parse_t(ts)), "category": cat,
                               "text": ent.get("text") or ""})

    ev.sort(key=lambda e: (e["t"], 0 if e["kind"] == "signup" else 1))
    for i, e in enumerate(ev):
        e["id"] = f"e{i:05d}"

    # Attach the heartbeat's own reason to the message it sent, where they line up.
    for e in ev:
        if e["kind"] == "outbound" and e.get("sender") == "heartbeat":
            at = tl.parse_t(e["t"]).replace(tzinfo=None)
            near = [t for t in spoke if abs((t["decided_at"] - at).total_seconds()) <= 180]
            if near and near[0].get("reason") and near[0]["reason"] != "spoke":
                e["tick_reason"] = near[0]["reason"]

    _attach_outcomes(ev)

    form = {k: u.get(k) for k in FORM_FIELDS if u.get(k) not in (None, "")}
    setup = {k: u.get(k) for k in SETUP_FIELDS if u.get(k) not in (None, "")}
    days = (u.get("confirmed_training_days") or u.get("workout_days") or "")
    return {
        "schema": SCHEMA,
        "thread_id": f"u{uid}",
        "exported_at": tl.iso(exported_at),
        "tz": tzname,
        "user": {
            "name": u.get("name"),
            "signup_at": _utc(u["created_at"]),
            "setup_completed_at": _utc(u.get("onboarding_completed_at")),
            "onboarding_step": u.get("onboarding_step"),
            "channel": u.get("preferred_channel"),
            "opted_out": bool(u.get("opted_out")),
            "form": form,
            "setup": setup,
            "targets": {"calories": u.get("calorie_target"), "protein_g": u.get("protein_target"),
                        "source": u.get("targets_source")},
            "program": _program_summary(u.get("program")),
            "usual_gym_time": u.get("workout_time"),
            "wake_time": u.get("wake_time"),
            "training_days": [d.strip()[:3].lower() for d in days.split(",") if d.strip()],
        },
        "events": ev,
        "counts": _counts(ev),
        "limits": tl.LIMITS,
    }


def _counts(ev: list[dict]) -> dict:
    out: dict[str, int] = {}
    for e in ev:
        key = e["kind"] if e["kind"] != "outbound" else f"outbound:{e.get('sender')}"
        out[key] = out.get(key, 0) + 1
    return dict(sorted(out.items()))


def _attach_outcomes(ev: list[dict]) -> None:
    """What followed each outbound message. These are 'what happened next', not causes:
    the windows of neighbouring messages overlap."""
    times = [tl.parse_t(e["t"]) for e in ev]

    def after(i: int, kinds: tuple[str, ...], hours: float, pred=lambda e: True) -> list[dict]:
        end = times[i] + timedelta(hours=hours)
        out = []
        for j in range(i + 1, len(ev)):
            if times[j] > end:
                break
            if ev[j]["kind"] in kinds and pred(ev[j]):
                out.append(ev[j])
        return out

    for i, e in enumerate(ev):
        if e["kind"] != "outbound" or e.get("sender") == "tapback":
            continue
        nxt = next((j for j in range(i + 1, len(ev)) if ev[j]["kind"] == "inbound"), None)
        mins = round((times[nxt] - times[i]).total_seconds() / 60, 1) if nxt is not None else None
        e["followed"] = {
            "next_inbound_min": mins,
            "replied_2h": mins is not None and mins <= 120,
            "replied_24h": mins is not None and mins <= 1440,
            "session_started_24h": bool(after(i, ("session_start", "workout_logged"), 24)),
            "sets_done_24h": len(after(i, ("set",), 24)),
            "meals_logged_24h": len(after(i, ("meal",), 24)),
            "weigh_in_24h": bool(after(i, ("weigh_in",), 24)),
            "taps_or_opens_24h": sorted({x.get("signal") for x in after(i, ("activity",), 24)}),
        }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Export thread timelines from prod (read-only).")
    ap.add_argument("--users", required=True, help="comma-separated user ids, in coaching order")
    ap.add_argument("--data", default=None, help="data root (default: sim/)")
    args = ap.parse_args(argv)
    uids = [int(x) for x in args.users.replace("u", "").split(",") if x.strip()]

    out_dir = tl.threads_dir(args.data)
    now = datetime.now(timezone.utc)
    conn = connect()
    try:
        with conn.cursor() as cur:
            cur.execute("show transaction_read_only")
            if cur.fetchone()[0] != "on":
                raise SystemExit("refusing to run: the transaction is not read-only")
            for uid in uids:
                thread = export_user(cur, uid, now)
                tl.save_json(out_dir / f"u{uid}.json", thread)
                c = thread["counts"]
                print(f"u{uid}: {len(thread['events'])} events "
                      f"(in {c.get('inbound', 0)}, silent looks {c.get('tick_silent', 0)}) "
                      f"-> {out_dir / f'u{uid}.json'}")
    finally:
        conn.rollback()
        conn.close()

    index_path = out_dir / "index.json"
    index = tl.load_json(index_path, {"order": []})
    order = [f"u{u}" for u in uids] + [t for t in index.get("order", []) if t not in {f"u{u}" for u in uids}]
    tl.save_json(index_path, {"order": order, "exported_at": tl.iso(now)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
