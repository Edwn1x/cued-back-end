"""Write the comparison for chosen threads with identities removed, one file per thread.

    python -m sim.deidentify --run step1 --threads u42,u32,u40,u77

What is replaced: the user's own name (with their thread id), other people's names and
nicknames, handles, phone numbers, emails, links, referral codes, street addresses, home
towns and schools. What is left: ages, dates, campus venues and course numbers, because
the coaching decisions turn on them.

Two layers. Patterns catch the mechanical things (phones, emails, links, handles, codes,
the user's own name). A model pass lists the rest, since names in texts are often
lowercase and a pattern cannot find them; a second pass over the result looks for anything
left. The files hold real thread text minus those identifiers: still git-ignored.
"""

from __future__ import annotations

import argparse
import re

from sim import coach, compare, llm
from sim import timeline as tl

KINDS = ("person", "handle", "address", "town", "school", "workplace", "group", "other")
PLACEHOLDER = {"person": "person", "handle": "handle", "address": "address", "town": "town",
               "school": "school", "workplace": "workplace", "group": "group", "other": "redacted"}
_URL = re.compile(r"https?://\S+|\bwww\.\S+")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
# A phone number, not a date or a weight: +country digits, or the US 3-3-4 shape.
_PHONE = re.compile(r"(?<![\w$])(?:\+\d{10,15}|(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}|\b\d{10}\b)(?!\w)")
_HANDLE = re.compile(r"(?<![\w@])@(?=[A-Za-z0-9_.]*[A-Za-z])[A-Za-z0-9_.]{3,}")       # "@135" is a weight, not a handle
_CODE = re.compile(r"\b[A-Z]{3,10}\d{3,5}\b")              # referral codes are a first name plus digits
# Never treated as a name, whatever a model says: the product, and words that are also names.
KEEP = {"cued", "user", "coach", "may", "will", "mark", "grace", "hope", "joy", "summer", "april", "june", "august",
        "rose", "max", "bill", "pat", "art", "dawn", "rsf", "moffitt", "crossroads", "foothill", "cafe 3", "clark kerr",
        # campus services, left in like the venues: the coaching refers to them
        "tang", "tang center", "ship", "bcourses", "ib"}

SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {"text": {"type": "string"}, "kind": {"type": "string", "enum": list(KINDS)}},
        "required": ["text", "kind"], "additionalProperties": False}}},
    "required": ["items"],
    "additionalProperties": False,
}
SYSTEM = """You are removing identities from a document before it is shared. It is a text-message thread between a
coaching service and one user, with notes about each moment. The user's own first name is already replaced.

List every piece of text that could identify the user or another real person:
- person: any real person's name or nickname, first or last, in any capitalisation (friends, family, roommates,
  teammates, teachers, the service's staff). Not brand names, not public figures named as an example.
- handle: usernames and account names.
- address: street addresses, building or dorm room numbers, a named house or apartment complex where they live.
- town: the city, town or neighbourhood where they live, are from, or are travelling to.
- school: the name of their school, university, or high school programme, in every form it appears.
- workplace: a named employer.
- group: a named team, club, fraternity or sorority they belong to.
- other: anything else that would let someone work out who this is (a named local event, a licence plate, an ID number).

Do NOT list: ages, dates, times, weights, foods, restaurant chains, course numbers, gym or dining-hall names on a
campus, exercise names, or the placeholders already in square brackets.

Give each distinct piece exactly as it is written in the document, once per spelling or capitalisation. An empty
list is a fine answer."""


def patterns(text: str, user_names: list[str], tid: str) -> tuple[str, dict[str, int]]:
    """The mechanical layer. Returns the text and how many of each kind were replaced."""
    counts: dict[str, int] = {}

    def sub(pattern, repl, label, t):
        t, n = pattern.subn(repl, t)
        if n:
            counts[label] = counts.get(label, 0) + n
        return t

    text = sub(_URL, "[link]", "link", text)
    text = sub(_EMAIL, "[email]", "email", text)
    text = sub(_PHONE, "[phone]", "phone", text)
    text = sub(_HANDLE, "[handle]", "handle", text)
    text = sub(_CODE, "[code]", "code", text)
    for name in sorted({n for n in user_names if n and len(n) >= 2}, key=len, reverse=True):
        # the name, and stretched spellings a friend types ("jaydennn")
        pat = re.compile(rf"\b{re.escape(name)}{re.escape(name[-1])}*(?:'s)?\b", re.I)
        text = sub(pat, f"[{tid}]", "user's name", text)
    return text, counts


def find_identifiers(text: str, client=None) -> list[dict] | None:
    out = llm.json_call(SYSTEM, text, SCHEMA, client=client, effort="medium", stream=client is None)
    if out is None:
        return None
    seen, items = set(), []
    for it in out["items"]:
        t = (it.get("text") or "").strip()
        if len(t) < 2 or t.lower() in KEEP or t.startswith("[") or t in seen or t not in text:
            continue
        seen.add(t)
        items.append({"text": t, "kind": it["kind"]})
    return items


def apply_items(text: str, items: list[dict], numbering: dict[str, str]) -> tuple[str, dict[str, int]]:
    """Replace each listed piece with a numbered placeholder, the same one every time it
    appears, so a reader can still follow who is who. Longest first; whole words only."""
    counts: dict[str, int] = {}
    for it in sorted(items, key=lambda i: -len(i["text"])):
        key = it["text"].lower()
        if key not in numbering:
            kind = PLACEHOLDER[it["kind"]]
            n = 1 + sum(1 for v in numbering.values() if v.startswith(f"[{kind} "))
            numbering[key] = f"[{kind} {n}]"
        pat = re.compile(rf"(?<![\w\[]){re.escape(it['text'])}(?:'s)?(?![\w\]])", re.I)
        text, n = pat.subn(numbering[key], text)
        if n:
            counts[it["kind"]] = counts.get(it["kind"], 0) + n
    return text, counts


def deidentify(md: str, tid: str, user_names: list[str], *, client=None, rounds: int = 5) -> tuple[str, dict]:
    text, counts = patterns(md, user_names, tid)
    numbering: dict[str, str] = {}
    found_all: list[dict] = []
    left_after_last = None
    for _ in range(rounds):
        items = find_identifiers(text, client=client)
        if items is None:
            raise RuntimeError("the model pass failed; nothing was written")
        left_after_last = len(items)
        if not items:
            break
        found_all += items
        text, c = apply_items(text, items, numbering)
        for k, v in c.items():
            counts[k] = counts.get(k, 0) + v
    names_left = [n for n in user_names if n and re.search(rf"\b{re.escape(n)}\b", text, re.I)]
    return text, {"replaced": counts, "distinct": len(numbering), "found": found_all,
                  "left_after_last_pass": left_after_last, "user_name_left": names_left}


HEADER = """> De-identified copy. Replaced: the user's name (with the thread id), other people's names, handles, phone
> numbers, emails, links, referral codes, addresses, home towns and schools. The same person or place keeps the same
> numbered placeholder throughout. Left as they are: ages, dates, campus venues and course numbers.
> A model found the names and a second pass checked for leftovers; read it as carefully redacted, not as proof.

"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="De-identified comparison, one file per thread.")
    ap.add_argument("--data", default=None)
    ap.add_argument("--run", default=coach.DEFAULT_RUN, choices=sorted(coach.RUNS))
    ap.add_argument("--threads", required=True, help="comma-separated thread ids")
    ap.add_argument("--also", default="", help="extra names to replace as the user's (comma-separated), e.g. a full name")
    ap.add_argument("--show", action="store_true", help="print what the model listed (it is real text; for your eyes)")
    args = ap.parse_args(argv)
    if not llm.available():
        print("no API key")
        return 2
    for tid in [t.strip() for t in args.threads.split(",") if t.strip()]:
        thread = tl.load_thread(tid, args.data)
        names = [(thread.get("user") or {}).get("name") or ""] + [x.strip() for x in args.also.split(",") if x.strip()]
        md = compare.markdown(args.data, args.run, [tid])
        text, report = deidentify(md, tid, names)
        head, _, body = text.partition("\n\n")
        out = tl.data_dir(args.data) / f"COMPARE.{args.run}.deid.{tid}.md"
        out.write_text(head + "\n\n" + HEADER + body, encoding="utf-8")
        print(f"{tid}: wrote {out.name} ({len(text) // 1024} KB); replaced {report['replaced']}; "
              f"{report['distinct']} distinct names or places; last check found {report['left_after_last_pass']}; "
              f"user's name left: {report['user_name_left'] or 'none'}", flush=True)
        if args.show:
            for it in report["found"]:
                print(f"    {it['kind']:10s} {it['text']}")
    print(f"about ${llm.cost_usd():.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
