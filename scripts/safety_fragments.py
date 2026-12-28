"""Safety notes that are only a word-list match: list them, and close the ones you name.

    python scripts/safety_fragments.py                      # list every account's safety notes (writes nothing)
    python scripts/safety_fragments.py 12:ab12cd34ef56 12:0f9e8d7c6b5a     # what closing these would do (writes nothing)
    APPLY=1 python scripts/safety_fragments.py 12:ab12cd34ef56             # close them, printing undo data first
    IDS="12:ab12cd34ef56 40:0f9e8d7c6b5a" APPLY=1 python - < scripts/safety_fragments.py     # when run over stdin

What it is for. Until safety_mentions.py, code saved whatever fragment its word list matched in a text as a permanent
safety note ("hurt my macros", "hurts", "sprained", a meal with pulled pork in it, "diabetes" from a joke). Safety
notes never age out and are shown to the coach on every turn, so those fragments still sit beside the real ones. The
fix stops new ones; this is for the ones already there.

It decides nothing. For each safety note it prints two facts a person can check at a glance:

    matcher   the note is, word for word, what the word list would cut out of a text (the old code's own writing);
              the notes the coach or the extractor wrote are sentences and are not marked
    words     how many words it has

and a person reads the list and names the notes to close, as <user id>:<entry id>. A named note is closed the way
any note is (memory.invalidate_entry: it moves to the account's history with who closed it and why, nothing is
deleted). A note that is not a safety note, or an id that is not there, stops the run before anything is written.
Notes the list marks `matcher` can still be true ("PT said no overhead pressing"): read them.

Also listed, never changed: pieces of users.restrictions that look like the same matcher's work ("can't eat ...").
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone

_DATE_NOTE = re.compile(r"\s*\((?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[^)]*\)")     # what resolve_deixis adds after "today"
TRIGGER = "matcher fragment, closed by hand"


def _is_matcher_fragment(text: str) -> bool:
    """True when the word list, run over the note itself, cuts out the whole note: it is the old code's writing."""
    from memory import detect_safety_signals
    bare = _DATE_NOTE.sub("", text or "").strip().rstrip(".,!?;:").strip().lower()
    if not bare:
        return False
    return any((frag or "").strip().lower() == bare for frag in detect_safety_signals(bare)["constraints"])


def _safety_notes(profile: dict) -> list:
    from memory import HISTORY_KEY
    return [(cat, e) for cat, es in (profile or {}).items() if cat != HISTORY_KEY
            for e in (es or []) if isinstance(e, dict) and e.get("safety")]


def listing(session) -> dict:
    from models import User
    counts = {"accounts": 0, "notes": 0, "matcher": 0, "sentence": 0, "restriction_pieces": 0}
    for u in session.query(User).order_by(User.id).all():
        notes = _safety_notes(u.user_profile_memory)
        pieces = [p.strip() for p in (u.restrictions or "").split(";")
                  if re.match(r"(?i)^can(?:'t|not)\s+eat\b", p.strip())]
        if not notes and not pieces:
            continue
        counts["accounts"] += 1
        print(f"\naccount {u.id}")
        for cat, e in notes:
            text = e.get("text") or ""
            frag = _is_matcher_fragment(text)
            counts["notes"] += 1
            counts["matcher" if frag else "sentence"] += 1
            print(f"  {u.id}:{e.get('id')}  {'matcher ' if frag else '        '} words={len(text.split()):<3} "
                  f"since={str(e.get('ts') or '')[:10]} shown={e.get('uses', 0):<4} [{cat}] {text!r}")
        for p in pieces:
            counts["restriction_pieces"] += 1
            print(f"  restrictions piece (listed only): {p!r}")
    print("\n" + json.dumps(counts))
    return counts


def close(session, pairs: list, *, apply: bool) -> None:
    from sqlalchemy.orm.attributes import flag_modified
    from memory import invalidate_entry
    from models import User
    by_user: dict = {}
    for pair in pairs:
        uid, _, eid = pair.partition(":")
        if not uid.isdigit() or not eid:
            raise SystemExit(f"not <user id>:<entry id>: {pair!r}")
        by_user.setdefault(int(uid), []).append(eid)
    day = datetime.now(timezone.utc).date().isoformat()
    for uid, ids in by_user.items():
        user = session.query(User).filter(User.id == uid).with_for_update(key_share=True).one_or_none()
        if user is None:
            raise SystemExit(f"no account {uid}; nothing written")
        profile = json.loads(json.dumps(user.user_profile_memory or {}))
        held = {e.get("id"): (cat, e) for cat, e in _safety_notes(profile)}
        missing = [i for i in ids if i not in held]
        if missing:
            raise SystemExit(f"account {uid}: not a current safety note: {missing}; nothing written")
        print("UNDO " + json.dumps({"user": uid, "entries": [{"category": held[i][0], **held[i][1]} for i in ids]}))
        for i in ids:
            print(f"  close {uid}:{i} [{held[i][0]}] {held[i][1].get('text')!r}")
            assert invalidate_entry(profile, i, by="admin", trigger=f"{TRIGGER} {day}")
        if apply:
            user.user_profile_memory = profile
            flag_modified(user, "user_profile_memory")
    if apply:
        session.commit()
        print("WRITTEN")
    else:
        session.rollback()
        print("dry run, nothing written (APPLY=1 to write)")


def main(argv: list) -> None:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))) if "__file__" in globals() else ".")
    from models import get_session
    pairs = [a for a in argv if not a.startswith("-")] or os.environ.get("IDS", "").split()
    session = get_session()
    try:
        if pairs:
            close(session, pairs, apply=os.environ.get("APPLY") == "1")
        else:
            listing(session)
    finally:
        session.close()


if __name__ == "__main__":
    main(sys.argv[1:])
