"""Read every session file and write sim/SYNTHESIS.md (git-ignored). No manual steps.

    python -m sim.synthesize
    python -m sim.synthesize --rules-only      # never call the model

Sections: divergence counts, reference transcripts by decision-point type, candidate
philosophy statements from the "why" lines (with contradictions listed, not smoothed
over), the missing-context list ranked by frequency, and a draft schema from the
notebook. The grouping of "why" lines uses a model when an API key is present and
word overlap otherwise; everything else is plain counting.
"""

from __future__ import annotations

import argparse
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone

from sim import llm
from sim import timeline as tl

TYPE_ORDER = ["signup", "commitment_due", "commitment_followup", "silence_24h_lapse", "silence_24h",
              "silence_3d", "silence_7d", "sunday", "missed_session", "session_logged", "weigh_in",
              "first_meal", "gym_time", "morning", "inbound"]
_STOP = set("a an and are as at be but by for from had has have he her his i if in is it its me my no not "
            "of on or our she so that the their them then there they this to was we were what when which "
            "who will with would you your u ur im dont just too very can do does did need needs know "
            "more about because than out up get got".split())


# ---------------------------------------------------------------------------- loading

def load_decisions(data=None) -> list[dict]:
    out = []
    sdir = tl.sessions_dir(data)
    for path in sorted(sdir.glob("*.jsonl")) if sdir.exists() else []:
        decisions, tags = {}, {}
        with open(path, encoding="utf-8") as f:
            for raw in f:
                if not raw.strip():
                    continue
                ln = json.loads(raw)
                if ln.get("type") == "decision":
                    decisions[ln["point_id"]] = ln
                elif ln.get("type") == "tag":
                    tags[ln["point_id"]] = ln["tag"]
                elif ln.get("type") == "reply":         # a full-conversation session (sim/chat.py)
                    pid = f"s{ln['step']:03d}"
                    kind = {"turn": "inbound", "gap": "silence_24h_lapse", "open": "signup"}[ln["kind"]]
                    decisions[pid] = {**ln, "point_id": pid, "point_types": [kind], "message": " / ".join(ln.get("messages") or []),
                                      "why": ln.get("why") or "", "missing": "", "notes": [], "closed": [],
                                      "point_why": {"turn": "They texted.", "gap": "A day with no text from them.",
                                                    "open": "They just signed up."}[ln["kind"]]}
                    if ln.get("same_as_cued"):
                        tags[pid] = "same"
        for pid, d in decisions.items():
            if d.get("action") == "skip":
                continue
            d = dict(d, tag=tags.get(pid), thread=d.get("thread") or path.stem.split(".")[0])
            d["key"] = f"{d['thread']}/{pid}"
            out.append(d)
    return out


def primary_type(d: dict) -> str:
    types = d.get("point_types") or ["inbound"]
    return min(types, key=lambda t: TYPE_ORDER.index(t) if t in TYPE_ORDER else 99)


def divergence(d: dict) -> str:
    mine, cued = d.get("action"), (d.get("cued") or {}).get("action")
    cued_sent = cued == "sent"
    if mine == "other":
        return "Edwin did something other than message"
    if mine == "silent":
        return "Edwin silent, Cued sent" if cued_sent else "both silent"
    if not cued_sent:
        return "Edwin sent, Cued silent"
    return {"same": "both sent, same", "cued_better": "both sent, Cued was better"}.get(
        d.get("tag"), "both sent, different")


# ---------------------------------------------------------------------------- grouping

def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z']+", (text or "").lower())
    out = set()
    for w in words:
        w = w.strip("'")
        if len(w) < 3 or w in _STOP:
            continue
        for suf in ("ing", "ed", "es", "s"):
            if w.endswith(suf) and len(w) - len(suf) >= 3:
                w = w[: -len(suf)]
                break
        out.add(w)
    return out


def cluster_lines(items: list[tuple[str, str]], threshold: float = 0.34) -> list[dict]:
    """Greedy word-overlap grouping of (key, text). Crude on purpose: it only has to put
    near-identical one-liners next to each other for a person to read."""
    clusters: list[dict] = []
    for key, text in items:
        toks = _tokens(text)
        best, best_score = None, 0.0
        for c in clusters:
            union = len(toks | c["tokens"])
            score = len(toks & c["tokens"]) / union if union else 0.0
            if score > best_score:
                best, best_score = c, score
        if best is not None and best_score >= threshold:
            best["members"].append((key, text))
            best["tokens"] |= toks
        else:
            clusters.append({"tokens": set(toks), "members": [(key, text)]})
    clusters.sort(key=lambda c: -len(c["members"]))
    return clusters


_PHIL_SCHEMA = {
    "type": "object",
    "properties": {"statements": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "statement": {"type": "string"},
            "supporting": {"type": "array", "items": {"type": "string"}},
            "contradicting": {"type": "array", "items": {"type": "string"}},
            "note": {"type": "string"},
        },
        "required": ["statement", "supporting", "contradicting", "note"],
        "additionalProperties": False}}},
    "required": ["statements"],
    "additionalProperties": False,
}
_PHIL_SYSTEM = """You are helping a founder write down his coaching philosophy from his own decisions.
Each line below is one decision he made while acting as the coach on a real thread: an id, the kind of
moment, what he did, and his one-line reason.

Group the reasons into candidate philosophy statements: positions on a tradeoff that would decide what to
do in a situation no rule covers. Write each as one plain sentence in his voice, using his words where you can.

Rules:
- Every statement needs at least two supporting ids, taken from the list.
- Where his decisions pull in different directions on the same tradeoff, do NOT blend them. List the ids
  that go against the statement under "contradicting" and say in "note" what differs between the cases,
  or that nothing obvious does.
- Do not invent a position that the reasons do not support. Fewer, well-supported statements are better.
- "note" is one sentence, or empty."""


def philosophy_model(decisions: list[dict], client=None) -> list[dict] | None:
    lines = [f"{d['key']} | {primary_type(d)} | {d['action']} | {d['why']}" for d in decisions if d.get("why")]
    if len(lines) < 4:
        return None
    data = llm.json_call(_PHIL_SYSTEM, "\n".join(lines), _PHIL_SCHEMA, client=client, effort="high")
    if data is None:
        return None
    known = {d["key"] for d in decisions}
    out = []
    for s in data.get("statements", []):
        sup = [k for k in s.get("supporting", []) if k in known]
        con = [k for k in s.get("contradicting", []) if k in known]
        if len(sup) >= 2:
            out.append({"statement": s.get("statement", "").strip(), "supporting": sup,
                        "contradicting": con, "note": s.get("note", "").strip()})
    return out


def philosophy_rules(decisions: list[dict]) -> list[dict]:
    by_key = {d["key"]: d for d in decisions}
    out = []
    for c in cluster_lines([(d["key"], d["why"]) for d in decisions if d.get("why")]):
        keys = [k for k, _ in c["members"]]
        actions = Counter(by_key[k]["action"] for k in keys)
        major = actions.most_common(1)[0][0]
        con = [k for k in keys if by_key[k]["action"] != major] if len(actions) > 1 else []
        out.append({"statement": c["members"][0][1], "supporting": [k for k in keys if k not in con],
                    "contradicting": con,
                    "note": ("similar reason, different action" if con else "")})
    return out


# ---------------------------------------------------------------------------- writing

def _situation(d: dict, data, cache: dict) -> list[str]:
    tid = d["thread"]
    if tid not in cache:
        try:
            cache[tid] = tl.load_thread(tid, data)
        except (OSError, ValueError):
            cache[tid] = None
    thread = cache[tid]
    if thread is None:
        return []
    msgs = [e for e in tl.visible_slice(thread, d["t"]) if e["kind"] in tl.MESSAGE_KINDS
            and e.get("sender") not in ("tapback", "water")][-6:]
    out = []
    for e in msgs:
        who = "them" if e["kind"] == "inbound" else (e.get("sender_label") or "Cued")
        text = (e.get("text") or "").replace("\n", " / ")
        out.append(f"    - {tl.local_label(thread, e['t'])} · {who}: {text[:300]}")
    return out


def _followed(f: dict | None) -> str:
    if not f:
        return ""
    bits = []
    if f.get("next_inbound_min") is None:
        bits.append("they never texted again")
    elif f.get("replied_2h"):
        bits.append(f"they replied {f['next_inbound_min']:.0f} min later")
    elif f.get("replied_24h"):
        bits.append(f"they replied {f['next_inbound_min'] / 60:.1f} h later")
    else:
        bits.append(f"no reply for {f['next_inbound_min'] / 1440:.1f} days")
    if f.get("session_started_24h"):
        bits.append("a session started within 24 h")
    if f.get("meals_logged_24h"):
        bits.append(f"{f['meals_logged_24h']} meals logged within 24 h")
    if f.get("weigh_in_24h"):
        bits.append("a weigh-in within 24 h")
    return "; ".join(bits)


def build(data=None, *, use_model: bool | None = None, client=None) -> str:
    decisions = load_decisions(data)
    L: list[str] = []
    w = L.append
    w("# Simulation synthesis")
    w("")
    w(f"Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')} from "
      f"{len(decisions)} recorded decisions across {len({d['thread'] for d in decisions})} threads. "
      "Built by `python -m sim.synthesize`; do not edit by hand. Contains real thread text: git-ignored.")
    w("")
    if not decisions:
        w("No decisions recorded yet.")
        return "\n".join(L) + "\n"

    # 1. divergence
    w("## 1. Divergence between Edwin and Cued")
    w("")
    div = Counter(divergence(d) for d in decisions)
    w("| | count |")
    w("|---|---|")
    for k, v in div.most_common():
        w(f"| {k} | {v} |")
    w("")
    seen = [d for d in decisions if d.get("saw_cued_first")]
    if seen:
        w(f"**{len(seen)} of {len(decisions)} decisions were made after looking at what Cued did** "
          f"({sum(1 for d in seen if d.get('same_as_cued'))} of them taken over as they were). Those are not independent "
          "of Cued and are marked \"saw Cued's first\" below.")
        w("")
    tags = Counter(d.get("tag") or "untagged" for d in decisions)
    w("Tags: " + ", ".join(f"{k} {v}" for k, v in tags.most_common()) + ".")
    w("")
    w("| decision-point type | decisions | Edwin sent | Edwin silent | Cued sent | tagged same |")
    w("|---|---|---|---|---|---|")
    by_type: dict[str, list[dict]] = defaultdict(list)
    for d in decisions:
        by_type[primary_type(d)].append(d)
    ordered = sorted(by_type, key=lambda t: TYPE_ORDER.index(t) if t in TYPE_ORDER else 99)
    for t in ordered:
        ds = by_type[t]
        w(f"| {t} | {len(ds)} | {sum(d['action'] == 'send' for d in ds)} | "
          f"{sum(d['action'] == 'silent' for d in ds)} | "
          f"{sum((d.get('cued') or {}).get('action') == 'sent' for d in ds)} | "
          f"{sum(d.get('tag') == 'same' for d in ds)} |")
    w("")

    # 1b. coaching or assistant
    acted = [d for d in decisions if d["action"] in ("send", "other")]
    area = Counter(d.get("area") or "untagged" for d in acted)
    w("### What Edwin chose to act on")
    w("")
    w(f"Of {len(acted)} decisions where he sent or did something: "
      + (", ".join(f"{k} {v}" for k, v in area.most_common()) or "none yet") + ". "
      "\"Assistant\" is school, calendar or life admin with no coaching in it; decisions recorded before "
      "this tag existed show as untagged.")
    w("")
    if acted:
        w("| decision-point type | coaching | assistant | both | untagged |")
        w("|---|---|---|---|---|")
        for t in ordered:
            row = Counter(d.get("area") or "untagged" for d in by_type[t] if d["action"] in ("send", "other"))
            if row:
                w(f"| {t} | {row['coaching']} | {row['assistant']} | {row['both']} | {row['untagged']} |")
        w("")
        alone = [d for d in acted if d.get("area") == "assistant"]
        if alone:
            w("Spoke about school or life admin alone: " + ", ".join(d["key"] for d in alone) + ".")
            w("")

    # 2. reference transcripts
    w("## 2. Reference transcripts, by decision-point type")
    w("")
    cache: dict = {}
    for t in ordered:
        w(f"### {t}")
        w("")
        for d in by_type[t]:
            cued = d.get("cued") or {}
            w(f"- **{d['key']}**, {d.get('local')}. {d.get('point_why', '')}")
            sit = _situation(d, data, cache)
            if sit:
                w("  - The thread just before:")
                L.extend(sit)
            act = {"send": "sent", "silent": "stayed silent", "other": "did something else"}.get(d["action"], d["action"])
            about = f" [{d['area']}]" if d.get("area") else ""
            if d.get("saw_cued_first"):
                about += " [took Cued's as it was]" if d.get("same_as_cued") else " [saw Cued's first]"
            w(f"  - **Edwin {act}**{about}" + (f": {d['message']}" if d.get("message") else "") + f" — why: {d.get('why')}")
            if cued.get("sent"):
                said = " / ".join(f"[{s.get('sender_label') or s.get('sender')}] {(s.get('text') or '').replace(chr(10), ' ')}"
                                  for s in cued["sent"])
                w(f"  - **Cued sent**: {said[:700]}")
            else:
                reasons = "; ".join(dict.fromkeys(r for r in cued.get("silent_reasons") or [] if r))
                w("  - **Cued sent nothing**" + (f" (heartbeat: {reasons[:300]})" if reasons else ""))
            if cued.get("team_sent"):
                w(f"  - Typed by the team at the time: {' / '.join(cued['team_sent'])[:300]}")
            tail = _followed(cued.get("followed"))
            w(f"  - Tag: {d.get('tag') or 'untagged'}" + (f". After Cued's real message: {tail}." if tail else "."))
        w("")

    # 3. philosophy
    use_model = llm.available() if use_model is None else use_model
    statements = philosophy_model(decisions, client=client) if use_model else None
    how = "grouped by the model"
    if statements is None:
        statements, how = philosophy_rules(decisions), "grouped by word overlap (no model); treat as a reading aid"
    by_key = {d["key"]: d for d in decisions}
    w("## 3. Candidate philosophy statements")
    w("")
    w(f"From the \"why\" lines, {how}. Contradictions are listed, not resolved.")
    w("")
    for i, s in enumerate(statements, 1):
        w(f"{i}. **{s['statement']}** ({len(s['supporting'])} supporting)")
        for k in s["supporting"][:8]:
            d = by_key[k]
            w(f"   - {k} ({primary_type(d)}, {d['action']}): {d['why']}")
        if s["contradicting"]:
            w(f"   - **Against it** ({len(s['contradicting'])})" + (f": {s['note']}" if s.get("note") else ""))
            for k in s["contradicting"][:8]:
                d = by_key[k]
                w(f"     - {k} ({primary_type(d)}, {d['action']}): {d['why']}")
    w("")

    # 4. missing context
    w("## 4. What the coach needed to know but could not see")
    w("")
    missing = [(d["key"], d["missing"]) for d in decisions if (d.get("missing") or "").strip()]
    if not missing:
        w("Nothing recorded.")
    for c in cluster_lines(missing):
        keys = ", ".join(k for k, _ in c["members"][:10])
        w(f"- **{len(c['members'])}×** {c['members'][0][1]} ({keys})")
        for _, text in c["members"][1:4]:
            w(f"  - also worded: {text}")
    w("")

    # 5. schema from the notebook
    w("## 5. Draft schema, from the notebook")
    w("")
    notes, closed = [], {}
    for d in decisions:
        for n in d.get("notes") or []:
            notes.append(dict(n, key=d["key"], thread=d["thread"]))
        for c in d.get("closed") or []:
            closed[(d["thread"], c["id"])] = c["status"]
    if not notes:
        w("Nothing written down yet.")
    kinds = Counter(n["kind"] for n in notes)
    w("| kind of note | written | later closed as |")
    w("|---|---|---|")
    for kind, n in kinds.most_common():
        st = Counter(closed[(x["thread"], x["id"])] for x in notes
                     if x["kind"] == kind and (x["thread"], x["id"]) in closed)
        w(f"| {kind} | {n} | {', '.join(f'{k} {v}' for k, v in st.most_common()) or 'none closed'} |")
    w("")
    for kind, _ in kinds.most_common():
        w(f"**{kind}**")
        for x in [n for n in notes if n["kind"] == kind][:12]:
            status = closed.get((x["thread"], x["id"]))
            w(f"- {x['text']} ({x['key']}" + (f", closed: {status}" if status else "") + ")")
        w("")
    threads_touched = len({n["thread"] for n in notes})
    w(f"Notes were written in {threads_touched} of {len({d['thread'] for d in decisions})} threads. "
      "A kind that recurs across threads, and gets closed with an outcome, is a candidate table or field; "
      "a kind that never gets closed is a candidate free-text note.")
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build sim/SYNTHESIS.md from the session files.")
    ap.add_argument("--data", default=None)
    ap.add_argument("--rules-only", action="store_true", help="never call the model")
    args = ap.parse_args(argv)
    text = build(args.data, use_model=False if args.rules_only else None)
    out = tl.data_dir(args.data) / "SYNTHESIS.md"
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out} ({len(text.splitlines())} lines)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
