"""Freeze one real moment from a thread so it can be replayed before every release. READ-ONLY on prod.

    python scripts/freeze_moment.py --user 108 --message 15301 --slug late-eater-not-short \\
        --guards "12-15 8:22pm: 'You're 33g short on protein' to someone who eats most of her food after 10pm" \\
        --must "logs what she sent and gives the day's total" \\
        --must-not "says she is short of, under or behind her protein or calorie target"

Only this script touches production, on a connection that cannot write. A moment is everything the coach had when a text arrived: the person's row, the thread up to that text, their recent
food, training, weigh-ins, calendar, reminders and commitments, plus the text itself and what the coach really
replied. tests/tier2/test_release_moments.py seeds a test database with it, sets the clock to that minute, runs the
coach and checks the reply against --must / --must-not (a model grades the wording; --called-any / --reply-none are
checked in code).

Where it goes: ~/.cache/cued/release_moments/<slug>.json. Never the repo: a pseudonym does not anonymise a thread.
The first name is replaced by --pseudonym everywhere, and phone, email, tokens and account ids are dropped, but the
texts are real.

What the coach saw: when production saved that turn's context (turn_context.py, kept 14 days) it is frozen with the
moment and the replay uses it word for word. Without it the context is rebuilt from the rows, and the person's row is
read as it is NOW, not as it was at that minute: put what has changed since in --set (e.g. --set calorie_target=3500).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

PGURL_FILE = Path("~/.cache/cued/.pgurl").expanduser()


def connect():
    """A connection that cannot write: read-only at the session level and per transaction."""
    import psycopg
    url = os.environ.get("SIM_DATABASE_URL") or (PGURL_FILE.read_text().strip() if PGURL_FILE.exists() else "")
    if not url:
        sys.exit("no database url: set SIM_DATABASE_URL or put it in ~/.cache/cued/.pgurl")
    conn = psycopg.connect(url, connect_timeout=15,
                           options="-c default_transaction_read_only=on -c statement_timeout=30000")
    conn.read_only = True
    return conn


def _rows(cur, sql: str, params=()) -> list[dict]:
    cur.execute(sql, params)
    cols = [c.name for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]

OUT = Path("~/.cache/cued/release_moments").expanduser()
SCHEMA = 1
THREAD_MESSAGES = 80
USER_DROP = {"id", "phone", "email", "google_email", "full_name", "photon_user_id", "archived_phone", "referral_code",
             "referral_code_entered", "referred_by_user_id", "place_id", "weather_lat", "weather_lng", "archived_at",
             "waitlist_status", "invite_join_notified_at", "google_allowlisted_at"}
LINK_RE = re.compile(r"https?://\S*(?:[?&]t=|photon|/users/)\S*")


def _scrub(value, name: str | None, pseudonym: str):
    """The first name → the pseudonym, tokenised links → [link]; through nested dicts and lists."""
    if isinstance(value, str):
        out = LINK_RE.sub("[link]", value)
        if name and len(name) >= 2:
            out = re.sub(rf"(?<![A-Za-z]){re.escape(name)}(?![A-Za-z])", pseudonym, out, flags=re.IGNORECASE)
        return out
    if isinstance(value, dict):
        return {k: _scrub(v, name, pseudonym) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v, name, pseudonym) for v in value]
    return value


def _json(o):
    if isinstance(o, (datetime, date)):
        return o.isoformat()
    return str(o)


def _saved_context(cur, uid: int, at) -> str | None:
    """What the coach saw on that turn, when production saved it (turn_context.py): the first saved turn in the five
    minutes after their text. None before that table existed, or once the row has aged out."""
    import zlib
    if not _rows(cur, "select 1 from information_schema.tables where table_name='turn_contexts'"):
        return None
    rows = _rows(cur, "select context from turn_contexts where user_id=%s and created_at >= %s and created_at < %s "
                      "and coalesce(kind, 'reply') = 'reply' "          # not a check-in decision saved in that window
                      "order by id limit 1", (uid, at - timedelta(seconds=5), at + timedelta(minutes=5)))
    try:
        return zlib.decompress(bytes(rows[0]["context"])).decode("utf-8") if rows else None
    except Exception:  # noqa: BLE001
        return None


def freeze(cur, uid: int, message_id: int, *, pseudonym: str = "Sam", text: str | None = None) -> dict:
    msg = _rows(cur, "select * from messages where id=%s and user_id=%s", (message_id, uid))
    if not msg:
        raise SystemExit(f"no message {message_id} in thread {uid}")
    msg = msg[0]
    if msg["direction"] != "in":
        raise SystemExit("--message must be one of THEIR texts (the one the coach answered)")
    incoming = text or msg["body"]
    if "[image attached]" in (incoming or "") and not text:
        raise SystemExit("that text carried a photo; moments are text-only for now (give --text to describe it)")
    at = msg["created_at"]
    user = _rows(cur, "select * from users where id=%s", (uid,))[0]
    name = (user.get("name") or "").strip()
    thread = _rows(cur, "select direction, body, message_type, channel, created_at, delivery_status from messages "
                        "where user_id=%s and id<%s order by id desc limit %s", (uid, message_id, THREAD_MESSAGES))[::-1]
    reply = _rows(cur, "select body, message_type, created_at from messages where user_id=%s and id>%s and direction='out' "
                       "and created_at < %s order by id", (uid, message_id, at + timedelta(minutes=3)))
    sessions = _rows(cur, "select * from workout_sessions where user_id=%s and date >= %s and date < %s order by id",
                     (uid, at - timedelta(days=21), at))
    sets = (_rows(cur, "select * from set_logs where session_id = any(%s) order by id", ([s["id"] for s in sessions],))
            if sessions else [])
    moment = {
        "schema": SCHEMA, "at": at, "incoming": incoming, "reply_then": [r["body"] for r in reply],
        "context": _saved_context(cur, uid, at),
        "source": {"user_id": uid, "message_id": message_id, "frozen_at": datetime.utcnow(),
                   "limit": "the person's row is as of frozen_at, not as of `at`"},
        "user": {k: v for k, v in user.items() if k not in USER_DROP},
        "messages": thread,
        "meals": _rows(cur, "select * from meals where user_id=%s and logged_at < %s and eaten_at >= %s and "
                            "(deleted_at is null or deleted_at > %s) order by id", (uid, at, at - timedelta(days=10), at)),
        "workouts": _rows(cur, "select * from workouts where user_id=%s and date < %s and date >= %s and "
                               "(deleted_at is null or deleted_at > %s) order by id", (uid, at, at - timedelta(days=21), at)),
        "workout_sessions": sessions, "set_logs": sets,
        "weight_logs": _rows(cur, "select * from weight_logs where user_id=%s and weighed_at < %s order by id", (uid, at)),
        "events": _rows(cur, "select event_type, occurred_at, ends_at, source, raw_text, title, series_id, all_day, guests "
                             "from events where user_id=%s and occurred_at >= %s and occurred_at < %s and created_at < %s "
                             "and (deleted_at is null or deleted_at > %s) order by occurred_at",
                        (uid, at - timedelta(days=2), at + timedelta(days=8), at, at)),
        "reminders": _rows(cur, "select text, local_time, recur_days, fire_at, source, active, every_hours, window_start, "
                                "window_end, created_at from reminders where user_id=%s and created_at < %s and "
                                "(cancelled_at is null or cancelled_at > %s)", (uid, at, at)),
        "commitments": _rows(cur, "select who, what, due_at, next_check_at, status, source, opened_at from commitments "
                                  "where user_id=%s and opened_at < %s and (closed_at is null or closed_at > %s)", (uid, at, at)),
        "wearable_days": _rows(cur, "select * from wearable_days where user_id=%s and day >= %s and day <= %s",
                               (uid, (at - timedelta(days=8)).date().isoformat(), at.date().isoformat())),
        "integrations": _rows(cur, "select provider, status from integrations where user_id=%s", (uid,)),
    }
    for rows in (moment["meals"], moment["workouts"], moment["workout_sessions"], moment["set_logs"],
                 moment["weight_logs"], moment["wearable_days"]):
        for r in rows:
            r.pop("user_id", None)
            r.pop("deleted_at", None)
    moment["user"]["name"] = pseudonym
    return json.loads(json.dumps(_scrub(json.loads(json.dumps(moment, default=_json)), name, pseudonym)))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Freeze one real moment for the release check (read-only).")
    ap.add_argument("--user", type=int, required=True)
    ap.add_argument("--message", type=int, required=True, help="id of THEIR text the coach answered")
    ap.add_argument("--slug", required=True)
    ap.add_argument("--guards", required=True, help="the real miss (or the good moment) in plain words")
    ap.add_argument("--must", action="append", default=[])
    ap.add_argument("--must-not", action="append", default=[])
    ap.add_argument("--called-any", action="append", default=[], help="a tool that must be called (code check)")
    ap.add_argument("--called-none", action="append", default=[], help="a tool that must not be called (code check)")
    ap.add_argument("--reply-none", action="append", default=[], help="a regex the reply must not match (code check)")
    ap.add_argument("--set", action="append", default=[], help="user column as it was then, e.g. calorie_target=3500")
    ap.add_argument("--text", help="what they sent, when the real text carried a photo")
    ap.add_argument("--pseudonym", default="Sam")
    args = ap.parse_args(argv)
    if not (args.must or args.must_not or args.called_any or args.called_none or args.reply_none):
        raise SystemExit("a moment needs at least one --must / --must-not / code check")

    conn = connect()
    try:
        with conn.cursor() as cur:
            moment = freeze(cur, args.user, args.message, pseudonym=args.pseudonym, text=args.text)
    finally:
        conn.rollback()
        conn.close()
    for item in args.set:
        k, _, v = item.partition("=")
        try:
            moment["user"][k] = json.loads(v)
        except ValueError:
            moment["user"][k] = v
    moment.update(slug=args.slug, guards=args.guards, must=args.must, must_not=args.must_not,
                  checks={"called_any": args.called_any, "called_none": args.called_none, "reply_none": args.reply_none})
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{args.slug}.json"
    path.write_text(json.dumps(moment, indent=1, default=_json))
    print(f"froze {path}  ({'exact context' if moment.get('context') else 'context REBUILT from rows'}, "
          f"{len(moment['messages'])} messages, {len(moment['meals'])} meals; reply then: "
          f"{' / '.join(moment['reply_then'])[:160]!r})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
