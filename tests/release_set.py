"""The release set: live-model checks that are rerun before every release (scripts/release_check.py).

Founder, 2026-12-16: "94 PRs means a lot of rules interacting, and a fix in one place can quietly break another. A
fixed set of real threads that you rerun before every release is what keeps it great once it gets there."

Each entry is one tier-2 file and the real incident(s) it guards, in plain words. A file belongs here when it replays
something that happened to a real person and asserts what must (or must not) happen. "core" entries are this
month's misses and run on every release; the rest run with --set full.

Add to this list in the same PR that fixes a live miss. Nothing is ever removed without saying why in the PR.
"""
from __future__ import annotations

T2 = "tests/tier2/"

# (file, core?, what it guards)
RELEASE_SET: list[tuple[str, bool, str]] = [
    # ── this month's misses ──────────────────────────────────────────────────────────────
    ("test_what_they_train_live.py", True,
     "12-22 a climber with a +60 lb pull-up was set up as a beginner lifter: 'BEGINNER following you', a default lifting split, 'weighted pull-ups come after strict bodyweight ones'"),
    ("test_second_look_live.py", True,
     "12-14 a late eater's 10pm recap said 'protein 90g short'; 12-13 a recap asked for food pics after food was left out"),
    ("test_claims_live.py", True,
     "12-15 '8 days since legs', 'before English at 3:30', a garbled weather line, 'Quick legs?' to someone who only tracks"),
    ("test_learned_not_assumed_live.py", True,
     "12-14 offered to delete calendar entries that weren't hers; sarcasm taken literally and nothing learned; no lesson from a non-correction"),
    ("test_day_one_start_from_seen_live.py", True,
     "12-15 'Yesterday came to 2,020. From that, I'd start you at 3,500'"),
    ("test_first_plan_live.py", True,
     "12-15 the plan is proposed from what they eat and set only when they agree"),
    ("test_week_review_facts_live.py", True,
     "12-13 'your weight has held' from one weigh-in; a week of the same night eating never put side by side"),
    ("test_off_plan_floors_live.py", True,
     "12-12 the target restated every night to someone eating far under it"),
    ("test_focus_honoured_live.py", True,
     "12-12 'im just here to track my workouts' followed by calorie numbers"),
    ("test_day_one_observe_live.py", True,
     "12-05 to 12-13 numbers given before anyone had watched them eat"),
    ("test_quiet_pings_live.py", True,
     "12-12 pings kept going to someone silent for days"),
    ("test_briefing_second_look_live.py", True,
     "12-12 an exam worded as 'due', a leftover weekly homework entry added back by code"),
    ("test_setup_stats_read_by_model_live.py", True,
     "12-12 setup stats misread by code patterns (weight of a lift taken as body weight)"),
    ("test_receipt_to_coach_live.py", True,
     "12-08 a receipt read and handed to the coach"),
    ("test_internals_stay_inside_live.py", True,
     "12-12 the coach keeps what is behind it private and still says it is an AI"),
    ("test_situations_not_orders_live.py", True,
     "12-16 'start with a big glass of water' the morning after water pings were paused; a pause notice that pasted a reminder's first four words"),
    ("test_facts_not_orders_live.py", True,
     "12-17 five orders became facts (past event, watch link, profile page, wearable numbers, default card): same behaviour either way"),
    ("test_release_moments.py", True,
     "real moments frozen from threads (scripts/freeze_moment.py); empty where none are on this machine"),
    # ── earlier incidents that must stay fixed ────────────────────────────────────────────
    ("test_coach_reads_it_live.py", False, "12-08 phrase lists replaced by the coach reading 'done', meal counts, card asks"),
    ("test_told_once_and_said_done_live.py", False, "12-09 told once; a said-done gets logged"),
    ("test_reminder_sees_the_day_live.py", False, "12-09 a reminder named food she had said she wasn't eating"),
    ("test_coach_moves_pings_live.py", False, "12-08 the coach can move, skip or hold a scheduled text"),
    ("test_gym_ping_fact_live.py", False, "12-11 the coach is told what the gym ping is"),
    ("test_first_set_opens_the_card_live.py", False, "12-09 they started without the coach: a first set opens the session"),
    ("test_data_text_layout_live.py", False, "12-10 data texts laid out, conversation plain"),
    ("test_day_card_first_live.py", False, "12-13 asked about their day: the card first, the list under it"),
    ("test_add_a_lift_live.py", False, "12-09 a lift added to the open card; a reply never dropped silently"),
    ("test_nightly_recap_layout_live.py", False, "12-10 the nightly recap in labelled lines"),
    ("test_last_message_live.py", False, "12-08 one last message, then silence"),
    ("test_sunday_agenda_live.py", False, "12-05 the Sunday sit-down"),
    ("test_asleep_fact_live.py", False, "12-08 small-hours check-ins know they are probably asleep"),
    ("test_one_full_recap_live.py", False, "12-09 one full recap a day"),
    ("test_school_week_live.py", False, "12-10 the school calendar's word on this week"),
    ("test_place_clock_live.py", False, "12-11 a stay carries its clock"),
    ("test_person_page_live.py", False,
     "12-17 the nightly page on a person: said is marked said, a pattern is marked inferred, one unanswered text is not a preference, a taken-back boundary goes"),
    ("test_shared_tools_live.py", False,
     "12-24 one tool list for everyone: someone on green bubbles or at another school still has exactly their own tools, still gets a search, and reads the copy everyone shares"),
    ("test_openai_bridge_live.py", False,
     "12-24 the founder's number on OpenAI's gpt-6.2-sol: food is looked up and logged in one call, a search texts no citation marks, a photo arrives, a check-in is decided, and Claude takes over a turn OpenAI cannot finish"),
    ("test_checkin_person_live.py", True,
     "12-16 check-ins kept going to people who had stopped answering (3 of 24 answered after 3 days, 0 of 17 after 7); the instructions said 'DON'T RATION YOURSELF'"),
    ("test_tool_rules_on_tools_live.py", True,
     "12-17 eleven routing rules left the voice file for their tools: meal time, pantry, menu, weigh-in, stated lift, last session, a run, plain link, invite, swap on the card, a card that won't send"),
    ("test_copyable_own_text_live.py", False,
     "12-14 the computer's first live result put the booking link at the end of a sentence; a link, a code or an address they will copy goes alone in its own text"),
    ("test_reply_reads_page_live.py", False,
     "12-22 the reply reads the page on the person: a night owl logging at 2am is not sent to bed; 24 total reps are not logged as one set; no intake verdict from guessed portions"),
]


def files(which: str = "full") -> list[str]:
    return [T2 + f for f, core, _ in RELEASE_SET if core or which == "full"]


def guards(path: str) -> str:
    name = path.rsplit("/", 1)[-1]
    return next((g for f, _c, g in RELEASE_SET if f == name), "")
