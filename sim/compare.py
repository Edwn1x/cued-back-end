"""Old versus new: what Cued did at each decision point, beside what the model coach would do.

    python -m sim.compare            # writes sim/COMPARE.html (git-ignored)

One self-contained page built from the thread exports and sim/ai/. It holds real thread
text, so it is git-ignored and never leaves the machine. Threads are folded shut: opening
one before coaching it yourself will colour your own replay.
"""

from __future__ import annotations

import argparse
import html
import json
from collections import Counter
from datetime import datetime, timezone

from sim import coach, timeline as tl

MODEL_SENDERS = {"reply", "heartbeat", "onboarding"}
POSITIONS = {1: "the plan they'll follow", 2: "busy: restructure", 3: "their destination, coach's milestones",
             4: "honest, with the cost", 5: "anchors are the floor", 6: "into silence: later, lighter, stop",
             7: "prompting fades", 8: "one change at a time", 9: "push follows commitment",
             10: "no reliable data, no message"}

CSS = """
:root{color-scheme:light dark;--bg:light-dark(#f6f5f2,#161513);--panel:light-dark(#fff,#201f1c);--ink:light-dark(#1c1b19,#ecebe7);
--muted:light-dark(#6d6a64,#a09c94);--line:light-dark(#e3e0d9,#34322d);--them:light-dark(#e9e8e4,#33312c);--cued:#2f6fd0;
--code:light-dark(#7a5af8,#a48afb);--team:light-dark(#b54708,#f79009);--new:light-dark(#0f766e,#2dd4bf);--warn:light-dark(#b42318,#f97066)}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif}
main{max-width:1280px;margin:0 auto;padding:24px 20px 80px}h1{font-size:22px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 8px}
.sub{color:var(--muted);margin:0 0 14px}.note{background:var(--panel);border:1px solid var(--line);border-left:4px solid var(--warn);border-radius:8px;padding:10px 14px;margin:12px 0}
.note li{margin:3px 0}table{border-collapse:collapse;width:100%;background:var(--panel);border:1px solid var(--line);border-radius:8px}
th,td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}th{font-size:12px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);font-weight:650}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}tr.total td{font-weight:650}
details.thread{background:var(--panel);border:1px solid var(--line);border-radius:10px;margin:12px 0}details.thread>summary{cursor:pointer;padding:12px 16px;font-weight:650}
details.thread>summary span{font-weight:400;color:var(--muted)}.inner{padding:0 16px 16px}.cmp{table-layout:fixed}.cmp th:first-child{width:19%}
.when{font-weight:650}.types{font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:var(--new)}.small{font-size:12.5px;color:var(--muted)}
.b{display:inline-block;max-width:100%;padding:6px 10px;border-radius:14px;margin:2px 0;white-space:pre-wrap;overflow-wrap:anywhere}
.b.model{background:var(--cued);color:#fff}.b.code{border:1.5px solid var(--code)}.b.human{border:1.5px dashed var(--team)}.b.unknown{border:1.5px dotted var(--muted)}
.b.new{background:color-mix(in oklab,var(--new) 16%,transparent);border:1.5px solid var(--new)}
.lab{font-size:11px;color:var(--muted);margin:0 0 6px 4px}.silent{color:var(--muted);font-style:italic}.tag{display:inline-block;font-size:11px;border:1px solid var(--line);border-radius:99px;padding:1px 8px;margin:2px 4px 0 0;color:var(--muted)}
ul.do{margin:6px 0 0 18px;padding:0;font-size:13px}.legend{font-size:12px;color:var(--muted);margin:8px 0}.legend .b{font-size:11px;padding:2px 8px}
.blind{border-left:3px solid var(--warn);padding-left:8px;margin-top:6px}.cfg td:first-child{width:22%;color:var(--muted)}
.nb{font-size:13px;margin:6px 0 12px}.nb li{margin:2px 0}.closed{opacity:.55;text-decoration:line-through}
"""


def _e(s) -> str:
    return html.escape(str(s if s is not None else ""))


def _load_ai(tid: str, data=None, run: str = coach.DEFAULT_RUN) -> list[dict]:
    path = coach.session_path(tid, data, run)
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def _own_decisions(tid: str, data=None) -> int:
    path = tl.sessions_dir(data) / f"{tid}.jsonl"
    if not path.exists():
        return 0
    with open(path, encoding="utf-8") as f:
        rows = [json.loads(x) for x in f if x.strip()]
    return sum(1 for r in rows if r.get("type") == "decision" and r.get("action") != "skip")


def _old_cell(thread: dict, d: dict) -> str:
    cued = d.get("cued") or {}
    out = []
    words = [s for s in cued.get("sent") or [] if s.get("sender") != "tapback"]
    for s in words:
        cls = "human" if s.get("sender") == "human" else "unknown" if s.get("sender") == "unknown" else \
              "model" if s.get("sender") in MODEL_SENDERS else "code"
        when = tl.local_label(thread, s["t"]) if s.get("t") else ""
        out.append(f"<div><span class='b {cls}'>{_e(s.get('text'))}</span></div>"
                   f"<div class='lab'>{_e(when)} · {_e(s.get('sender_label') or s.get('sender'))}</div>")
    for text in cued.get("team_sent") or []:
        out.append(f"<div><span class='b human'>{_e(text)}</span></div><div class='lab'>typed by the team</div>")
    if not words and not cued.get("team_sent"):
        only_tap = any(s.get("sender") == "tapback" for s in cued.get("sent") or [])
        out.append(f"<div class='silent'>{'only a tapback' if only_tap else 'nothing sent'}</div>")
    reasons = list(dict.fromkeys(r for r in cued.get("silent_reasons") or [] if r))
    if reasons:
        n = cued.get("silent_look_count") or len(reasons)
        out.append(f"<div class='small'>heartbeat looked {n}× and stayed silent: {_e('; '.join(reasons[:2])[:260])}</div>")
    return "".join(out)


def _new_cell(d: dict) -> str:
    out = []
    if d["action"] == "send":
        out += [f"<div><span class='b new'>{_e(m)}</span></div>" for m in d.get("messages") or []]
    elif d["action"] == "other":
        out.append("<div class='silent'>no message; acts instead</div>")
    else:
        out.append("<div class='silent'>stays silent</div>")
    if d.get("also_do"):
        out.append("<ul class='do'>" + "".join(f"<li>{_e(a)}</li>" for a in d["also_do"]) + "</ul>")
    if d.get("half_blind"):
        out.append(f"<div class='small blind'><b>half blind:</b> their text looks like an answer to a message the coach "
                   f"could not see (“{_e((d['half_blind'].get('hidden_text') or '')[:160])}”)</div>")
    out.append(f"<div class='small' style='margin-top:6px'><b>why:</b> {_e(d.get('why'))}</div>")
    tags = "".join(f"<span class='tag'>{p}. {_e(POSITIONS.get(p, ''))}</span>" for p in d.get("positions") or [])
    if d.get("area"):
        tags += f"<span class='tag'>{_e(d['area'])}</span>"
    out.append(f"<div>{tags}</div>")
    if d.get("missing"):
        out.append(f"<div class='small'><b>couldn't see:</b> {_e(d['missing'])}</div>")
    return "".join(out)


def thread_stats(thread: dict, rows: list[dict]) -> dict:
    old_words = lambda d: [s for s in (d.get("cued") or {}).get("sent") or [] if s.get("sender") != "tapback"]  # noqa: E731
    counts = thread.get("counts") or {}
    total_out = sum(v for k, v in counts.items() if k.startswith("outbound:") and k not in ("outbound:tapback", "outbound:human"))
    timer = sum(counts.get(f"outbound:{k}", 0) for k in ("water", "reminder", "reminder_checkin", "gym_beat",
                                                           "onboarding_nudge", "setup_step"))
    return {
        "points": len(rows),
        "old_sent": sum(1 for d in rows if old_words(d)),
        "new_sent": sum(1 for d in rows if d["action"] == "send"),
        "old_bubbles": sum(len(old_words(d)) for d in rows),
        "new_bubbles": sum(len(d.get("messages") or []) for d in rows),
        "old_sent_new_silent": sum(1 for d in rows if old_words(d) and d["action"] != "send"),
        "new_sent_old_silent": sum(1 for d in rows if not old_words(d) and d["action"] == "send"),
        "stops": sum(1 for d in rows if any("pause" in a.lower() and "send" in a.lower() for a in d.get("also_do") or [])),
        "half_blind": sum(1 for d in rows if d.get("half_blind")),
        "thread_out": total_out, "thread_timer": timer, "inbound": counts.get("inbound", 0),
    }


CHANGED = {
    "step1": ("<b>What changed in the measurement since the first run</b> (the philosophy is the same, draft 4)<ul>"
              "<li><b>\"New: texted at\" and \"New bubbles\"</b> are now decided without the coach seeing Cued's unanswered "
              "automated sends. It sees the user's texts, Cued's direct replies and anything the user answered within two hours. "
              "The old side still shows everything Cued sent.</li>"
              "<li><b>\"Points\"</b> are a different set, so totals do not line up with the first run one for one: the sign-up "
              "point is gone on iMessage (the user texts first there), and the four threads with 100 or more user texts have up to 60 points.</li>"
              "<li>The coach now writes in Cued's voice (identity.md and the style parts of voice.md).</li>"
              "<li>A row marked <b>half blind</b> is one where the user's text looks like an answer to a message the coach could not see.</li></ul>"),
}


def build(data=None, run: str = coach.DEFAULT_RUN) -> str:
    index = tl.load_json(tl.threads_dir(data) / "index.json", {"order": []})
    threads, stats, all_rows = {}, {}, []
    for tid in index["order"]:
        rows = _load_ai(tid, data, run)
        if not rows:
            continue
        threads[tid] = tl.load_thread(tid, data)
        # The half-blind flag is worked out here, from the same rule the run used for what it hid.
        _, hidden = coach.coach_thread(threads[tid], coach.RUNS[run]["visibility"])
        for r in rows:
            r["half_blind"] = coach.half_blind(threads[tid], {"t": r["t"], "types": r["point_types"]}, hidden)
        stats[tid] = thread_stats(threads[tid], rows)
        all_rows += [(tid, r) for r in rows]

    H: list[str] = []
    w = H.append
    w(f"<!doctype html><html lang='en'><head><meta charset='utf-8'><title>Cued: old versus new</title>"
      f"<meta name='viewport' content='width=device-width, initial-scale=1'><style>{CSS}</style></head><body><main>")
    w("<h1>Old versus new</h1>")
    w(f"<p class='sub'>What Cued did at each decision point, beside what a model coach following the written philosophy "
      f"would do. {len(all_rows)} decision points across {len(threads)} real threads. "
      f"Built {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}.</p>")
    w("<div class='note'><b>Read this first</b><ul>"
      "<li><b>The new side is a model's reading of the philosophy, not a tested coach.</b> It shows what the written positions "
      "produce at real moments. Whether users would have responded better is not something this can show.</li>"
      "<li><b>The user's texts are the real ones,</b> written in reply to the old system. Nobody was simulated. Each new "
      "decision is made from the real thread up to that moment plus the coach's own earlier actions and notebook.</li>"
      "<li><b>Opening a thread you have not coached yourself will colour your own replay.</b> The summary table is safe; "
      "the threads are folded shut for that reason.</li>"
      "<li>\"Old\" counts only what Cued sent in the window after each point, up to the next point or the user's next text.</li>"
      "</ul></div>")
    if not all_rows:
        w("<p>No model-coach decisions yet. Run <code>python -m sim.coach</code>.</p></main></body></html>")
        return "".join(H)
    cfg = tl.load_json(coach.ai_dir(data, run) / "config.json") or coach.run_config(run)
    w(f"<h2>This run: {_e(run)}</h2><table class='cfg'>")
    for label, key in (("Model", "model"), ("Philosophy", "philosophy"), ("What the coach can see", "visibility_rule"),
                       ("Voice", "voice_files"), ("Point caps", "point_caps"), ("Sign-up point", "signup_rule"),
                       ("Commitments used", "commitments")):
        val = cfg.get(key)
        val = "; ".join(val) if isinstance(val, list) else val
        w(f"<tr><td>{_e(label)}</td><td>{_e(val)}</td></tr>")
    w("</table>")
    if run in CHANGED:
        w(f"<div class='note'>{CHANGED[run]}</div>")

    # ---- summary
    w("<h2>Summary by thread</h2><table><tr><th>Thread</th><th class='n'>Their texts</th><th class='n'>Cued texts, whole thread</th>"
      "<th class='n'>of those, timer or template</th><th class='n'>Points</th><th class='n'>Old: texted at</th>"
      "<th class='n'>New: texted at</th><th class='n'>Old bubbles</th><th class='n'>New bubbles</th>"
      "<th class='n'>Old texted, new silent</th><th class='n'>New texted, old silent</th><th class='n'>Half blind</th></tr>")
    keys = ("inbound", "thread_out", "thread_timer", "points", "old_sent", "new_sent", "old_bubbles", "new_bubbles",
            "old_sent_new_silent", "new_sent_old_silent", "half_blind")
    for tid, s in stats.items():
        w(f"<tr><td>{_e(tid)}</td>" + "".join(f"<td class='n'>{s[k]}</td>" for k in keys) + "</tr>")
    w("<tr class='total'><td>All</td>" + "".join(f"<td class='n'>{sum(s[k] for s in stats.values())}</td>" for k in keys) + "</tr></table>")

    # ---- by point type
    by_type: dict[str, list[dict]] = {}
    for _, r in all_rows:
        by_type.setdefault(r["point_types"][0], []).append(r)
    w("<h2>By kind of moment</h2><table><tr><th>Moment</th><th class='n'>Points</th><th class='n'>Old texted</th>"
      "<th class='n'>New texted</th><th class='n'>New acted without a text</th><th class='n'>New silent</th></tr>")
    for typ, rows in sorted(by_type.items(), key=lambda kv: -len(kv[1])):
        old = sum(1 for d in rows if any(s.get("sender") != "tapback" for s in (d.get("cued") or {}).get("sent") or []))
        w(f"<tr><td>{_e(typ.replace('_', ' '))}</td><td class='n'>{len(rows)}</td><td class='n'>{old}</td>"
          f"<td class='n'>{sum(d['action'] == 'send' for d in rows)}</td><td class='n'>{sum(d['action'] == 'other' for d in rows)}</td>"
          f"<td class='n'>{sum(d['action'] == 'silent' for d in rows)}</td></tr>")
    w("</table>")

    # ---- positions and missing context
    pos = Counter(p for _, r in all_rows for p in r.get("positions") or [])
    w("<h2>Which positions decided things</h2><table><tr><th>Position</th><th class='n'>Decisions citing it</th></tr>")
    for p, n in pos.most_common():
        w(f"<tr><td>{p}. {_e(POSITIONS.get(p, ''))}</td><td class='n'>{n}</td></tr>")
    w("</table>")
    area = Counter((r.get("area") or "none (silent)") for _, r in all_rows)
    w("<p class='small'>What the coach's actions were about: " + ", ".join(f"{_e(k)} {v}" for k, v in area.most_common()) + ".</p>")

    # ---- what it could not see, clustered (written by sim.missing)
    themes = tl.load_json(coach.ai_dir(data, run) / "missing.json")
    if themes:
        w(f"<h2>What the coach couldn't see</h2><p class='small'>{themes['lines']} of {len(all_rows)} decisions named something. "
          "Grouped by a model; whether Cued stores it today is from the repo check.</p>"
          "<table><tr><th>What it wanted to know</th><th class='n'>Times</th><th>Stored today?</th><th>Where, or why not</th></tr>")
        for t in themes["themes"]:
            w(f"<tr><td><b>{_e(t['theme'])}</b><div class='small'>{_e(t.get('example', ''))}</div></td>"
              f"<td class='n'>{t['count']}</td><td>{_e(t['stored'])}</td><td class='small'>{_e(t.get('where', ''))}</td></tr>")
        w("</table>")

    # ---- threads
    w("<h2>Threads</h2><div class='legend'>Old side: <span class='b model'>model reply or heartbeat</span> "
      "<span class='b code'>code timer or template</span> <span class='b human'>typed by the team</span> "
      "<span class='b unknown'>sender unknown</span> &nbsp; New side: <span class='b new'>the model coach</span></div>")
    for tid, thread in threads.items():
        rows, s = [r for t, r in all_rows if t == tid], stats[tid]
        mine = _own_decisions(tid, data)
        warn = ("you have not coached this thread yourself yet" if not mine
                else f"you have recorded {mine} decision{'s' if mine != 1 else ''} on it")
        w(f"<details class='thread'><summary>{_e(tid)} <span>· {s['points']} points · old texted at {s['old_sent']}, "
          f"new at {s['new_sent']} · {warn}</span></summary><div class='inner'>")
        notes = coach.notebook(tid, data, run)
        def note_li(n: dict) -> str:
            due = f" (due {_e(n['due'])})" if n.get("due") else ""
            st = f" — {_e(n['status'])}" if n.get("status") else ""
            return f"<li><b>{_e(n['kind'])}</b>{due}: {_e(n['text'])}{st}</li>"

        still_open = [n for n in notes if not n.get("status")]
        shut = [n for n in notes if n.get("status")]
        if still_open:
            w("<div class='small'><b>The coach's notebook at the end of the thread</b> (what was still open)</div>"
              "<ul class='nb'>" + "".join(note_li(n) for n in still_open) + "</ul>")
        if shut:
            by = Counter(n["status"] for n in shut)
            w(f"<details class='small'><summary>{len(shut)} notes it closed along the way ("
              + ", ".join(f"{k} {v}" for k, v in by.most_common()) + ")</summary><ul class='nb closed'>"
              + "".join(note_li(n) for n in shut) + "</ul></details>")
        w("<table class='cmp'><tr><th>Moment</th><th>Old: what Cued did</th><th>New: what the coach would do</th></tr>")
        for d in rows:
            w(f"<tr><td><div class='types'>{_e(' · '.join(d['point_types']).replace('_', ' '))}</div>"
              f"<div class='when'>{_e(d.get('local'))}</div><div class='small'>{_e(d.get('point_why'))}</div></td>"
              f"<td>{_old_cell(thread, d)}</td><td>{_new_cell(d)}</td></tr>")
        w("</table></div></details>")
    w("</main></body></html>")
    return "".join(H)


def markdown(data=None, run: str = coach.DEFAULT_RUN, tids: list[str] | None = None) -> str:
    """The same comparison as plain markdown, for handing to a reader without the page: no
    images, every point in order, with what the user texted since the previous point."""
    from sim import review
    index = tl.load_json(tl.threads_dir(data) / "index.json", {"order": []})
    tids = tids or index["order"]
    cfg = tl.load_json(coach.ai_dir(data, run) / "config.json") or coach.run_config(run)
    L: list[str] = []
    w = L.append
    one = lambda t: " ".join((t or "").split())  # noqa: E731
    w(f"# Old versus new, run {run}: threads {', '.join(tids)}")
    w("")
    w(f"Built {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}. Real thread text; keep it out of git and off shared drives.")
    w("")
    w("- **Old** is what Cued actually sent in the window after each point (up to the next point or the user's next text).")
    w("- **New** is a model coach's decision under the written philosophy. It is a reading of the philosophy, not a tested coach.")
    w("- The user's texts are real and were written in reply to the old system. Nobody was simulated.")
    w(f"- Model {cfg.get('model')}; philosophy {cfg.get('philosophy')}; what the coach can see: {cfg.get('visibility_rule')}.")
    w(f"- Voice: {'; '.join(cfg.get('voice_files') or [])}.")
    w(f"- Points: {cfg.get('point_caps')}. Commitments: {cfg.get('commitments')}.")
    w("")
    for tid in tids:
        rows = _load_ai(tid, data, run)
        if not rows:
            continue
        thread = tl.load_thread(tid, data)
        _, hidden = coach.coach_thread(thread, coach.RUNS[run]["visibility"])
        st = thread_stats(thread, rows)
        w(f"## {tid}")
        w("")
        w(f"{st['inbound']} texts from the user; Cued sent {st['thread_out']} over the whole thread, {st['thread_timer']} from a timer "
          f"or template. {st['points']} points: old texted at {st['old_sent']}, new at {st['new_sent']}.")
        w("")
        still_open = [n for n in coach.notebook(tid, data, run) if not n.get("status")]
        if still_open:
            w("**The coach's notebook at the end (still open)**")
            w("")
            for n in still_open:
                w(f"- {n['kind']}" + (f" (due {n['due']})" if n.get("due") else "") + f": {one(n['text'])}")
            w("")
        prev = None
        events = tl.events(thread)
        for d in rows:
            cut = tl.parse_t(d["t"])
            since = [e for e in events if (prev is None or tl.parse_t(e["t"]) > prev) and tl.parse_t(e["t"]) <= cut]
            tags = f" [{', '.join(d.get('point_tags') or [])}]" if d.get("point_tags") else ""
            w(f"### {tid}/{d['point_id']} · {d.get('local')} · {' + '.join(d['point_types']).replace('_', ' ')}{tags}")
            w("")
            w(f"{d.get('point_why', '')}")
            w("")
            texts = [e for e in since if e["kind"] == "inbound"]
            if texts:
                w("They texted since the last point:")
                for e in texts[-14:]:
                    w(f"> {tl.local_label(thread, e['t'])}: {one(e.get('text'))[:400]}")
                if len(texts) > 14:
                    w(f"> (and {len(texts) - 14} earlier texts)")
                w("")
            n_hidden = sum(1 for e in since if e["kind"] == "outbound" and e["id"] in hidden)
            if n_hidden:
                w(f"({n_hidden} of Cued's sends since the last point were hidden from the coach.)")
                w("")
            cued = d.get("cued") or {}
            words = [x for x in cued.get("sent") or [] if x.get("sender") != "tapback"]
            if words:
                w("**Old, Cued sent:**")
                for x in words:
                    w(f"- [{x.get('sender_label') or x.get('sender')}] {one(x.get('text'))}")
            else:
                reasons = list(dict.fromkeys(r for r in cued.get("silent_reasons") or [] if r))
                w("**Old, Cued sent nothing.**" + (f" Heartbeat: {one('; '.join(reasons[:2]))[:260]}" if reasons else ""))
            for text in cued.get("team_sent") or []:
                w(f"- [typed by the team] {one(text)}")
            w("")
            if d["action"] == "send":
                w("**New, the coach sends:**")
                for m in d.get("messages") or []:
                    w(f"- {one(m)}")
            elif d["action"] == "other":
                w("**New, the coach sends nothing and acts instead.**")
            else:
                w("**New, the coach stays silent.**")
            for a in d.get("also_do") or []:
                w(f"- also: {one(a)}")
            w(f"- why: {one(d.get('why'))}")
            if d.get("positions"):
                w("- positions: " + ", ".join(f"{p} ({POSITIONS.get(p, '')})" for p in d["positions"]))
            if d.get("missing"):
                w(f"- couldn't see: {one(d['missing'])}")
            said = review.coach_said_answering_other(d)
            blind = coach.half_blind(thread, {"t": d["t"], "types": d["point_types"]}, hidden)
            if said or blind:
                w("- **half blind:** " + ("the coach said their text was answering another message" if said
                                         else "their text looks like an answer to a message the coach could not see")
                  + (f" (“{one(blind['hidden_text'])[:160]}”)" if blind else ""))
            w("")
            prev = cut
    return "\n".join(L) + "\n"


PRINT_CSS = """
:root{color-scheme:light}
@page{size:letter landscape;margin:11mm}
body{font-size:11.5px}main{max-width:none;padding:0}
details.thread{border:none;margin:0;break-before:page}details.thread>summary{list-style:none;padding:0 0 8px;font-size:16px}
details.thread>summary::-webkit-details-marker{display:none}.inner{padding:0}
tr{break-inside:avoid}h2{break-after:avoid}table{border-radius:0}.b{padding:4px 8px}
"""


def for_print(page: str) -> str:
    """The same page laid out for paper: every thread unfolded, one per page run, light colours."""
    page = page.replace("<details class='thread'>", "<details class='thread' open>")
    # The closed-notes lists stay folded: on paper they print as their one-line summary.
    page = page.replace("The summary table is safe; the threads are folded shut for that reason.",
                        "In this copy every thread is unfolded: the summary tables come first, "
                        "and each thread starts on a new page after them.")
    return page.replace("</style>", PRINT_CSS + "</style>", 1)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build the old-versus-new page.")
    ap.add_argument("--data", default=None)
    ap.add_argument("--run", default=coach.DEFAULT_RUN, choices=sorted(coach.RUNS))
    ap.add_argument("--print", action="store_true", dest="for_print",
                    help="also write the unfolded print layout, for turning into a PDF")
    ap.add_argument("--markdown", metavar="THREADS", default=None,
                    help="write COMPARE.<run>.<name>.md for these threads (comma-separated), text only")
    ap.add_argument("--name", default="threads", help="name for the markdown file")
    args = ap.parse_args(argv)
    if args.markdown:
        tids = [t.strip() for t in args.markdown.split(",") if t.strip()]
        md = tl.data_dir(args.data) / f"COMPARE.{args.run}.{args.name}.md"
        text = markdown(args.data, args.run, tids)
        md.write_text(text, encoding="utf-8")
        print(f"wrote {md} ({len(text) // 1024} KB, {len(text.splitlines())} lines)")
        return 0
    out = tl.data_dir(args.data) / f"COMPARE.{args.run}.html"
    text = build(args.data, args.run)
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out} ({len(text) // 1024} KB)")
    if args.for_print:
        printable = out.with_name(f"COMPARE.{args.run}.print.html")
        printable.write_text(for_print(text), encoding="utf-8")
        print(f"wrote {printable}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
