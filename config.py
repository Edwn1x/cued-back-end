import os
import re
from dotenv import load_dotenv

load_dotenv()

TWILIO_ACCOUNT_SID = os.getenv("TWILIO_ACCOUNT_SID")
TWILIO_AUTH_TOKEN = os.getenv("TWILIO_AUTH_TOKEN")
TWILIO_PHONE_NUMBER = os.getenv("TWILIO_PHONE_NUMBER")
# Inbound-webhook authenticity (2026-10-15 probe: unsigned POSTs to /webhook with
# forged From= numbers). Twilio signs every request with X-Twilio-Signature
# (HMAC-SHA1 of url+params under the auth token). Modes:
#   off     — never check
#   shadow  — check + log TWILIO_SIG ok|mismatch, always process   (default)
#   enforce — mismatch → 403, nothing processed
# Rollout: deploy in shadow, confirm TWILIO_SIG ok=True on real inbounds (the
# URL Twilio signs must equal what Flask sees behind ProxyFix — scheme + host +
# path + query), THEN set TWILIO_SIGNATURE_MODE=enforce in Railway.
TWILIO_SIGNATURE_MODE = (os.getenv("TWILIO_SIGNATURE_MODE", "shadow") or "shadow").strip().lower()
# Stalled-onboarding re-engagement (onboarding_reengage.sweep). Live 2026-10-15: 15 sign-ups
# in one night, 1 finished setup, 11 stalled mid-intake and were never contacted again (the
# heartbeat only serves step-3 users). Two nudges max: ~20h and ~72h after the thread went
# quiet, 10:00–21:00 local, each ending in the next intake ask.
ONBOARDING_REENGAGE_ENABLED = os.getenv("ONBOARDING_REENGAGE_ENABLED", "true").lower() == "true"
ONBOARDING_REENGAGE_FIRST_HOURS = int(os.getenv("ONBOARDING_REENGAGE_FIRST_HOURS", "20"))
ONBOARDING_REENGAGE_SECOND_HOURS = int(os.getenv("ONBOARDING_REENGAGE_SECOND_HOURS", "72"))
# The setup follow-up waits for the person, not just its own 10-to-9 window: not inside the night they told us
# about, and not within a night's sleep of a text they sent in the small hours (simulated 2026-12-05: it landed
# at 10:10 am on someone who wakes at noon and had texted at 3:27 am).
SETUP_FOLLOWUP_RESPECTS_SLEEP_ENABLED = os.getenv("SETUP_FOLLOWUP_RESPECTS_SLEEP_ENABLED", "false").lower() == "true"
# Founder 2026-10-25: nudge #1 is model-written per person (goal + their own words → the food ask);
# a nudged mid-setup user's replies go to the agent loop for ONBOARDING_REENGAGE_FOOD_FIRST_HOURS
# (log_meal + the numbers) until a meal is logged, then code asks the next intake field.
ONBOARDING_REENGAGE_MODEL_COPY_ENABLED = os.getenv("ONBOARDING_REENGAGE_MODEL_COPY_ENABLED", "true").lower() == "true"
# The first follow-up is LIGHT (founder 2026-12-04: "replace with lighter follow up"): one bubble,
# nothing owed, no "u signed up so u want this" and no "lock in" — the push went out to people who
# had not committed to anything, and 6 of 39 answered it. The food ask and the second ("last one")
# follow-up are unchanged. false = the 2026-10-24 push copy.
ONBOARDING_REENGAGE_LIGHT_ENABLED = os.getenv("ONBOARDING_REENGAGE_LIGHT_ENABLED", "true").lower() == "true"
ONBOARDING_REENGAGE_FOOD_FIRST_ENABLED = os.getenv("ONBOARDING_REENGAGE_FOOD_FIRST_ENABLED", "true").lower() == "true"
# Per-user hold (founder 2026-11-05, user 93: "do not send any other follow up text without
# getting my approval first"): comma-separated user ids the stalled-setup sweep never nudges.
# Their own texts are still answered; only the code-initiated nudge is held.
ONBOARDING_REENGAGE_HOLD_USER_IDS = frozenset(
    int(x) for x in os.getenv("ONBOARDING_REENGAGE_HOLD_USER_IDS", "").replace(" ", "").split(",") if x.isdigit())
# Per-user reply hold (founder 2026-12-02, user 101: "can we stop the cued replies then?" — he was
# answering her by hand from the admin console while the setup flow kept answering over him):
# comma-separated user ids whose texts are logged, marked read and shown in the admin thread but
# never answered automatically — no buffer, no model turn, no setup step, no tapback. STOP still
# works and the safety pre-pass still runs. Code-initiated sends (nudges, reminders, the
# heartbeat) are NOT held by this; the setup nudge has its own list above.
REPLY_HOLD_USER_IDS = frozenset(
    int(x) for x in os.getenv("REPLY_HOLD_USER_IDS", "").replace(" ", "").split(",") if x.isdigit())
# Role and place (person.py; coach rework, handoff update 6): the sign-up form's own answers
# (student | working | both | other, the school, the job) are stored and the student / campus
# gates read them for any row that has them. A row from before this keeps the old text reading.
# false = every row takes the old path (the stored fields are still written).
ROLE_PLACE_FIELDS_ENABLED = os.getenv("ROLE_PLACE_FIELDS_ENABLED", "true").lower() == "true"
# Where they are right now vs where they usually are (where.py, build plan step 1.5): a current place
# with dates (home for break, travelling), and role changes (graduated, new job, transferred), both saved
# by the coach only after a confirmation. Off = no WHERE THEY ARE block, no tools, nobody is "away".
CURRENT_PLACE_ENABLED = os.getenv("CURRENT_PLACE_ENABLED", "false").lower() == "true"
# A stay carries its clock (where.py): set_current_place takes a time zone and a future start date; while the stay
# is active their timezone is that zone and standing reminders keep their local hours; both revert when it ends.
# Production 2026-12-10 (user 110): six weeks in Vietnam, every clock-based text twelve hours off.
PLACE_CLOCK_ENABLED = os.getenv("PLACE_CLOCK_ENABLED", "false").lower() == "true"
# A goal on file for every person (goals.py, build plan step 2.1): the destination in their words
# with a reasoned date (goal_horizon.py), the coach's one-month milestone and week target, a GOAL
# block at the top of every context, and the three tools that fill it in. Off = no block, no tools.
GOAL_RECORD_ENABLED = os.getenv("GOAL_RECORD_ENABLED", "false").lower() == "true"
# The first conversation is about their goal (goal_first.py, build plan step 3.1): the first text
# asks what they are going for, the coach reasons the date and sets the goal, and setup needs only
# what week one needs. For the one-loop group, and only with GOAL_RECORD_ENABLED on. Off = today's setup.
GOAL_FIRST_ENABLED = os.getenv("GOAL_FIRST_ENABLED", "false").lower() == "true"
# The nightly recap (nightly_recap.py, build plan step 4.2): one line from the coach and the week-at-a-
# glance card, in their evening, on by default for anyone with a goal on file ("stop the recaps" turns
# it off). Off = the sweep does nothing.
NIGHTLY_RECAP_ENABLED = os.getenv("NIGHTLY_RECAP_ENABLED", "false").lower() == "true"
# The goal conversation for people already signed up (goal_invite.py, build plan step 3.5): the coach
# asks once, at the start of a conversation they opened, if they have a couple of minutes now or
# later; "later" comes back at their time, "no" rests it. Needs GOAL_RECORD_ENABLED. Off = never asked.
GOAL_INVITE_ENABLED = os.getenv("GOAL_INVITE_ENABLED", "false").lower() == "true"
# A goal that was talked about is not lost (goal_invite.py). (1) Setup can end early when they ask for a workout
# in the middle of the goal talk; if they had just said yes to a target the coach proposed, that is carried to
# their next text so the coach saves it instead of dropping it. (2) The invite above counts as "shown" only
# when the coach actually raised it; a turn where it rightly kept quiet (they were upset, or in a rush) no
# longer uses up the invite. Off = as before.
GOAL_NOT_LOST_ENABLED = os.getenv("GOAL_NOT_LOST_ENABLED", "false").lower() == "true"
# The Sunday sit-down (sunday_review.py, build plan step 4.3): a poll asks for ten minutes to go over the
# week; yes is a review ending in next week's target, later comes back, no (or no answer) gets one line
# and the week card. Needs GOAL_RECORD_ENABLED. Off = the sweep does nothing.
SUNDAY_REVIEW_ENABLED = os.getenv("SUNDAY_REVIEW_ENABLED", "false").lower() == "true"
# The sit-down is shown what the coach said it would come back to and has not yet, and closes what it
# covers, so the same week is not reviewed twice (sunday_review.own_promises). Off = the block as before.
SUNDAY_REVIEW_FOLDS_PROMISES_ENABLED = os.getenv("SUNDAY_REVIEW_FOLDS_PROMISES_ENABLED", "true").lower() == "true"
# How a yes to the sit-down is run (sunday_review._yes_part): listen first with a few questions, then the coach's
# read in one reply (the work they did, what stays, what the numbers mean, the number, one action, a short list of
# everything agreed), a poll to confirm, and the review closed when they do. Off = "one question at a time…
# propose it, and when they agree", which ran to nine questions and no ending on 2026-12-27.
SUNDAY_REVIEW_LANDS_ENABLED = os.getenv("SUNDAY_REVIEW_LANDS_ENABLED", "true").lower() == "true"
# While a sit-down is open the coach is shown each standing reminder with what happened after it over the last two
# weeks (reminder_review.py), and asks about the one or two that look spent: keep, move or drop. It asks; it never
# pauses or cancels one itself. Off: the sit-down is as before.
SUNDAY_REVIEW_REMINDERS_ENABLED = os.getenv("SUNDAY_REVIEW_REMINDERS_ENABLED", "true").lower() == "true"   # on for everyone since 2026-12-28 (trial.ON_FOR_EVERYONE)
NIGHTLY_RECAP_SWEEP_MINUTES = int(os.getenv("NIGHTLY_RECAP_SWEEP_MINUTES", "10"))
# Meals mid-setup (onboarding_meals.py, founder 2026-10-27): a meal text / any photo from a
# user still in onboarding runs the normal agent loop (log_meal etc.), then code asks the
# next intake field. Off → the intake agent answers every mid-setup text, as before.
ONBOARDING_MEALS_ENABLED = os.getenv("ONBOARDING_MEALS_ENABLED", "true").lower() == "true"
ONBOARDING_REENGAGE_FOOD_FIRST_HOURS = int(os.getenv("ONBOARDING_REENGAGE_FOOD_FIRST_HOURS", "48"))
# Founder 2026-10-25: "have the first nudges go out tmr morning, like 10am" — an ISO UTC instant
# before which the sweep sends nothing (flag on, job armed, first tick at/after this sends).
ONBOARDING_REENGAGE_START_AT = os.getenv("ONBOARDING_REENGAGE_START_AT", "")
# "A number texting cued is a Berkeley student" holds for the campus, not for everyone the
# sign-up page reaches. Live 2026-11-05 (user 93: 28, signed up off the hero page, occupation
# blank) the first reply was about to be "im assuming ur a berkeley student? what major" — as it
# was for user 80 (26, desk job). A sign-up age past this, or an occupation on file that isn't a
# college student's, drops the assumption and the campus from the intake asks. 0 = always assume.
ONBOARDING_ASSUME_STUDENT_MAX_AGE = int(os.getenv("ONBOARDING_ASSUME_STUDENT_MAX_AGE", "24"))
# Legacy public sign-up surface (2026-10-15 retirement, after the probe). The live site
# signs up through /waitlist only; /signup (JSON) + /activate-sms are retired (410) unless
# this is flipped on for a rollback. GET /signup always redirects to the site.
LEGACY_SIGNUP_ENABLED = os.getenv("LEGACY_SIGNUP_ENABLED", "false").lower() == "true"
SITE_SIGNUP_URL = os.getenv("SITE_SIGNUP_URL", "https://cued.fit/#signup")
# /admin basic-auth brute-force throttle: this many failed attempts per client IP inside
# the window → 429 for that IP (even with the right password) until the window drains.
ADMIN_AUTH_MAX_FAILS = int(os.getenv("ADMIN_AUTH_MAX_FAILS", "10"))
ADMIN_AUTH_FAIL_WINDOW_S = int(os.getenv("ADMIN_AUTH_FAIL_WINDOW_S", "600"))
# "Show in English" on the admin person page (admin_translate.py): bubbles in another language are translated
# on a click, once each, by this cheap model, for the founder to read. The coach never sees these.
ADMIN_TRANSLATE_MODEL = os.getenv("ADMIN_TRANSLATE_MODEL", "claude-haiku-5-5")
ADMIN_TRANSLATE_BATCH = int(os.getenv("ADMIN_TRANSLATE_BATCH", "25"))          # bubbles per model call
ADMIN_TRANSLATE_MAX_PER_CLICK = int(os.getenv("ADMIN_TRANSLATE_MAX_PER_CLICK", "400"))   # newest first; click again for older
# Heartbeat schedule-claim guard (live 2026-10-16, user 61: "no classes down for today so good
# shot at an evening lift" — calendar never connected, memory says 8am classes daily; the model
# read an empty events list as knowledge). Context names the unconnected calendar, and a
# send-time guard drops a sentence that claims a free/no-class day when none is connected.
HEARTBEAT_NO_CALENDAR_GUARD_ENABLED = os.getenv("HEARTBEAT_NO_CALENDAR_GUARD_ENABLED", "true").lower() == "true"
# Briefing due-TODAY guarantee (live 2026-10-21 12:59 PT: the whole briefing was "67° and
# overcast out" — CS 70 HW due at 4pm, the gym window and nutrition all dropped; only the
# weather had a code guarantee). A dropped due-today item is appended as its own bubble.
BRIEFING_DUE_TODAY_GUARANTEE_ENABLED = os.getenv("BRIEFING_DUE_TODAY_GUARANTEE_ENABLED", "true").lower() == "true"
# Search dead-end backstop (live 2026-10-16, user 61: "couldn't pin GARA's exact number, their
# menu doesn't post macros" — no estimate, no question, no next step; the founder had to text
# "send me a pic" by hand). When a reply says it couldn't find the number and carries neither a
# number nor a question, code appends the one next step. voice.md carries the real rule.
SEARCH_DEAD_END_BACKSTOP_ENABLED = os.getenv("SEARCH_DEAD_END_BACKSTOP_ENABLED", "true").lower() == "true"
CARD_PLAN_TEXT_SILENT_ENABLED = os.getenv("CARD_PLAN_TEXT_SILENT_ENABLED", "true").lower() == "true"
CARD_NUMBER_CONFLICT_GUARD_ENABLED = os.getenv("CARD_NUMBER_CONFLICT_GUARD_ENABLED", "true").lower() == "true"
BRIEFING_DUE_SOON_RADAR_ENABLED = os.getenv("BRIEFING_DUE_SOON_RADAR_ENABLED", "true").lower() == "true"
BRIEFING_DUE_SOON_RADAR_DAYS = int(os.getenv("BRIEFING_DUE_SOON_RADAR_DAYS", "5"))
REPEAT_MEAL_ANCHOR_ENABLED = os.getenv("REPEAT_MEAL_ANCHOR_ENABLED", "true").lower() == "true"
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY")
_raw_db_url = os.getenv("DATABASE_URL", "sqlite:///baseline.db")
if _raw_db_url.startswith("postgres://"):
    _raw_db_url = _raw_db_url.replace("postgres://", "postgresql+psycopg://", 1)
elif _raw_db_url.startswith("postgresql://"):
    _raw_db_url = _raw_db_url.replace("postgresql://", "postgresql+psycopg://", 1)
DATABASE_URL = _raw_db_url
FLASK_SECRET_KEY = os.getenv("FLASK_SECRET_KEY", "dev-key-change-me")
# Admin console auth (Tier 0). When set, every /admin* route requires HTTP Basic
# auth with this password (any username). When EMPTY the console stays open —
# deliberate non-breaking rollout so a deploy without the var can't lock the
# founder out; the /admin/system page shows a red banner until it's set.
ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")
# The team dashboard (2026-12-22; founder: "a separate admin dashboard for the cued team
# … they shouldnt be able to see any of the texts or interact with the users"). Its own logins
# (team_auth.py: one per teammate, added by the founder at /admin/team), its own pages
# (team_dashboard.py) and counts only (team_metrics.py). Nothing on it reads a message
# body, a name, a number or an email, and nothing there writes to a person's account.
# Off = every page of it is a 404; the logins stay on file.
TEAM_DASHBOARD_ENABLED = os.getenv("TEAM_DASHBOARD_ENABLED", "true").lower() == "true"
# Where it lives. Founder, 2026-12-22: "we dont really want regular users/non-team members
# finding it so if we could make the url something niche": so not /team, which anyone would
# guess, but the green room (where you wait for your cue). This only keeps it out of the way;
# what keeps people out is the login. One lowercase word (letters, digits, dashes); anything
# else, or a name the app already uses, falls back to the default.
_TEAM_PATH_DEFAULT = "/greenroom"
_team_path = "/" + os.getenv("TEAM_DASHBOARD_PATH", _TEAM_PATH_DEFAULT).strip().strip("/").lower()
TEAM_DASHBOARD_PATH = (_team_path if re.fullmatch(r"/[a-z0-9][a-z0-9-]{2,40}", _team_path)
                       and _team_path.lstrip("/") not in {"admin", "static", "api", "team"} else _TEAM_PATH_DEFAULT)
TEAM_SESSION_DAYS = int(os.getenv("TEAM_SESSION_DAYS", "14"))      # how long a sign-in lasts
TEAM_INVITE_DAYS = int(os.getenv("TEAM_INVITE_DAYS", "7"))         # how long a set-your-password link works
# Website numbers for the team dashboard come from Umami, the cookieless analytics cued.fit
# already reports to (umami.py). The website id is the public one in the site's script tag;
# the API key is a secret made in Umami (Settings > API keys) and needs a plan with API
# access. Empty key = the Website page shows sign-ups only and says traffic is not connected.
UMAMI_API_KEY = os.getenv("UMAMI_API_KEY", "")
# The free way in (founder, 2026-12-22): the website's share link from Umami, the whole link as
# Umami shows it (https://cloud.umami.is/share/<code>/cued.fit). Used when there is no API key.
# It is Umami's own page plumbing, not a published API, so it can stop working without notice
# (umami.py says how it works and what happens then). Whoever has the link can see the site's
# totals, so it lives here as a variable and not in the code.
UMAMI_SHARE_URL = os.getenv("UMAMI_SHARE_URL", "")
UMAMI_WEBSITE_ID = os.getenv("UMAMI_WEBSITE_ID", "ddb5f65b-1a10-4c50-a155-46ba8095639f")
UMAMI_API_BASE = os.getenv("UMAMI_API_BASE", "https://api.umami.is/v1")
# Every Anthropic client (llm_client.make_client) is bounded. Incident 2026-09-11: with
# the SDK default (10 min × 2 retries) one hung call held a DB transaction that blocked a
# deploy's ALTER TABLE and, behind it, every users-table read. 120s covers a search turn
# (~30–60s) with room; one retry keeps the worst case under ~5 minutes.
ANTHROPIC_TIMEOUT_S = float(os.getenv("ANTHROPIC_TIMEOUT_S", "120"))
ANTHROPIC_MAX_RETRIES = int(os.getenv("ANTHROPIC_MAX_RETRIES", "1"))
PROFILE_BASE_URL = os.getenv("PROFILE_BASE_URL", "https://cued.fit/profile.html")
# The profile opens INSIDE the thread (2026-12-16; live that day: "Open up my profile inside this
# thread" → "I can't open it inside the chat"). On: the coach sends it with send_profile_link and
# profile_page.send_profile delivers it as a Spectrum extension card (tap → the page in the sheet
# over Messages, like the workout card) when the extension is confirmed (card_opened_at) on
# iMessage, else the plain link as before. Off: the coach pastes the URL from its context, as before.
PROFILE_CARD_ENABLED = os.getenv("PROFILE_CARD_ENABLED", "true").lower() == "true"
# The same for the pages the coach writes for them (handoffs.make_page: a study plan, a grocery list):
# with the extension confirmed on iMessage the page goes as a card after the reply and opens in the
# thread; everyone else keeps the link the coach pastes, as before (in_thread.py).
PAGE_CARDS_ENABLED = os.getenv("PAGE_CARDS_ENABLED", "true").lower() == "true"
# Signs the per-user profile link (see profile_page.py). Falls back to
# FLASK_SECRET_KEY so a deploy without the var still mints valid links; set a
# dedicated random value in prod so rotating one secret never touches the other.
PROFILE_TOKEN_SECRET = os.getenv("PROFILE_TOKEN_SECRET", "")
# Workout card (card_page.py): signed 24h links rendered inside the iMessage bubble.
# Falls back to PROFILE_TOKEN_SECRET then FLASK_SECRET_KEY; set its own value in prod.
CARD_TOKEN_SECRET = os.getenv("CARD_TOKEN_SECRET", "")
# The page itself lives on the site (cued-site card.html), like profile.html: the
# link users see is cued.fit; the page talks to this API with the token.
CARD_PAGE_URL = os.getenv("CARD_PAGE_URL", "https://cued.fit/card.html")

# CORS — comma-separated list of allowed frontend origins, e.g. "https://mycued.com,https://www.mycued.com"
ALLOWED_ORIGINS = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "*").split(",")]

# Coach settings
# All reasoning surfaces run on Opus 4.8 — the most capable production-tier
# model. Same request surface as Sonnet 5 (rejects temperature/top_p/top_k and
# manual budget_tokens; adaptive thinking supported). Env-overridable as the
# rollback lever, matching the flag culture elsewhere in this file.
COACH_MODEL = os.getenv("COACH_MODEL", "claude-opus-5-5")
# SMS conciseness is PROMPT-governed; this cap is truncation insurance, sized
# for richer outputs (macro breakdowns, multi-part replies, future features) —
# a hit cap means a reply cut mid-sentence, which is strictly worse than a long
# one. Env-overridable like the other ceilings.
MAX_RESPONSE_TOKENS = int(os.getenv("MAX_RESPONSE_TOKENS", "1000"))
CONVERSATION_HISTORY_LIMIT = 50  # last N messages to include in prompt context
# search_history (history_search.py): the coach can look back through this person's whole thread, beyond the
# window above, when they point at something said before. Off = the tool is not offered.
SEARCH_HISTORY_TOOL_ENABLED = os.getenv("SEARCH_HISTORY_TOOL_ENABLED", "false").lower() == "true"

# Phase A memory architecture — see plans/cued-memory-architecture-joyful-ullman.md
# 3x since 2026-12-16 (were 2000 / 400 / lessons 700). That night 51 people had memory, median 416 characters,
# and the 4 heaviest users sat at 90%+ of the 2000 cap, where every save evicts something. The block is in
# the prompt every turn, so the cost is at most ~1,000 more input tokens a turn, and only for those few.
USER_PROFILE_MEMORY_CHAR_LIMIT = int(os.getenv("USER_PROFILE_MEMORY_CHAR_LIMIT", "6000"))  # global hard cap; eviction trigger
USER_PROFILE_MEMORY_CATEGORY_SOFT_CAP = int(os.getenv("USER_PROFILE_MEMORY_CATEGORY_SOFT_CAP", "1000"))  # per-category soft cap so no bucket starves others
# delivered_coaching_points cap. 1000 held about a day of someone who logs a lot: production 2026-12-08 (user 110),
# "machine calorie numbers run high" was explained on Monday, pushed off the list by Tuesday's log lines, and
# explained again in full. The extractor no longer keeps log lines; the list holds lasting points for weeks.
COACHING_POINTS_CHAR_LIMIT = int(os.getenv("COACHING_POINTS_CHAR_LIMIT", "2400"))
# Coaching lessons (lessons.py): the coach's SELF-authored notes about its own past
# misses with a user ("verify the meat type in a photo before logging it"), stored in
# the `coaching_lessons` memory category and rendered as their own authoritative block.
# LESSONS_ENABLED gates category writes + rendering; LESSONS_EXTRACT_ENABLED gates the
# background Haiku extractor (runs only when a correction cue fires — a budget gate).
LESSONS_ENABLED = os.getenv("LESSONS_ENABLED", "false").lower() == "true"
LESSONS_EXTRACT_ENABLED = os.getenv("LESSONS_EXTRACT_ENABLED", "false").lower() == "true"
# The background lesson writer's model. Haiku 4.5 until 2026-12-23: replayed over 107 real exchanges that had
# produced a lesson, it wrote one after 43% of the texts that corrected nothing ("I wanna break a 6min mile"),
# and no rewording changed that; Haiku 5.5 with the same instruction wrote after 7%, and after 0 of 160 on
# random exchanges (4.5: 20 of 160).
LESSONS_MODEL = os.getenv("LESSONS_MODEL", "claude-haiku-5-5")
# Nightly, after consolidation: of the lessons written within the hour of one another, one that repeats another
# is archived (consolidation.merge_same_lessons; a model call only when two lessons are that close).
LESSONS_NIGHTLY_MERGE_ENABLED = os.getenv("LESSONS_NIGHTLY_MERGE_ENABLED", "true").lower() == "true"       # on for everyone (trial.ON_FOR_EVERYONE)
LESSONS_SOFT_CAP = int(os.getenv("LESSONS_SOFT_CAP", "1500"))     # chars; own cap, not the generic one
LESSONS_MAX_LEN = int(os.getenv("LESSONS_MAX_LEN", "160"))        # one lesson = one instruction
# Deferred tasks (agent_tasks.py): "i'll find out and text you" — a schedule_task row run
# later by a 60s sweep through a bounded READ-ONLY tool loop; code sends the result and
# applies the heartbeat's opt-out/onboarding/quiet-hours gates (defer, never drop).
TASKS_ENABLED = os.getenv("TASKS_ENABLED", "false").lower() == "true"
TASKS_MAX_ACTIVE_PER_USER = int(os.getenv("TASKS_MAX_ACTIVE_PER_USER", "5"))
TASKS_MAX_TOOL_ITERS = int(os.getenv("TASKS_MAX_TOOL_ITERS", "6"))
TASKS_MAX_TOKENS = int(os.getenv("TASKS_MAX_TOKENS", "6000"))
# An empty-handed lookup sends the run model's own honest line (nothing_to_report `message`); code's
# fallback names a short topic or nothing — never the model-written goal (live 2026-10-28, user 77:
# "couldn't find it — find short PT/coach reference videos for … text Alexey one link per move").
TASK_HONEST_FALLBACK_ENABLED = os.getenv("TASK_HONEST_FALLBACK_ENABLED", "true").lower() == "true"
# Sources on file (sources.py): the coach remembers WHERE their stuff is posted — the house
# menu page, a syllabus, a club calendar — as structured rows the fetch tools can open, and
# routines (agent_tasks kind "routine"): a recurring check of a source that fetches cheaply
# (fingerprint; no model call when nothing changed), and when something new is posted runs
# a bounded model turn that may SHOW (send_image) and STAGE (save_menu with source_url — the
# confirm gate holds it) and asks in one line; the user's yes in a normal turn does the write.
# A background run can never commit (handlers ignore confirmed=true under the background note).
# Founder 2026-11-02: routines may text the user unprompted ("more useful, will actually see
# the light of day"). ROUTINES_ENABLED needs TASKS_ENABLED (same sweep).
SOURCES_ENABLED = os.getenv("SOURCES_ENABLED", "false").lower() == "true"
ROUTINES_ENABLED = os.getenv("ROUTINES_ENABLED", "false").lower() == "true"
SOURCES_MAX_PER_USER = int(os.getenv("SOURCES_MAX_PER_USER", "12"))
ROUTINE_RUN_AT_LOCAL = os.getenv("ROUTINE_RUN_AT_LOCAL", "09:30")          # default local check time
ROUTINE_RETRY_HOURS = float(os.getenv("ROUTINE_RETRY_HOURS", "6"))          # re-look when nothing new yet
ROUTINE_CYCLE_WINDOW_HOURS = float(os.getenv("ROUTINE_CYCLE_WINDOW_HOURS", "30"))  # keep re-looking this long
# The coach's own computer (computer.py): `use_computer` hands a written job to a worker with its own
# cloud machine and browser (Anthropic Managed Agents hosts the worker and the sandbox). First version
# is public web + files only: no sign-ins, no payments, nothing sent as the person. Rides the tasks
# sweep (needs TASKS_ENABLED). COMPUTER_USER_IDS = optional allowlist (empty = everyone once enabled).
# COMPUTER_AGENT_ID / COMPUTER_ENVIRONMENT_ID are printed by scripts/computer_setup.py (run once).
COMPUTER_ENABLED = os.getenv("COMPUTER_ENABLED", "false").lower() == "true"
COMPUTER_USER_IDS = frozenset(
    int(x) for x in os.getenv("COMPUTER_USER_IDS", "").replace(" ", "").split(",") if x.isdigit())
COMPUTER_AGENT_ID = os.getenv("COMPUTER_AGENT_ID", "").strip()
COMPUTER_ENVIRONMENT_ID = os.getenv("COMPUTER_ENVIRONMENT_ID", "").strip()
# The worker's model. Sonnet 5.6, was Opus 5.5: on 2026-12-26 three made-up jobs were run on both (a printable
# schedule, a restaurant's nutrition calculator, gyms with day-pass prices); Sonnet's came back as good or better,
# for $0.57 against $1.46. The worker is stored on Anthropic's side, so this default reaches jobs only when
# `scripts/computer_setup.py --update` is run after the merge; until then jobs run on the stored worker and their
# cost is filed under the model they really ran on (computer._record_cost).
COMPUTER_MODEL = os.getenv("COMPUTER_MODEL", "claude-sonnet-5-6")
COMPUTER_JOB_BUDGET_CENTS = int(os.getenv("COMPUTER_JOB_BUDGET_CENTS", "150"))     # hard cap per job, platform-enforced
COMPUTER_MAX_JOBS_PER_DAY = int(os.getenv("COMPUTER_MAX_JOBS_PER_DAY", "5"))       # per person, rolling 24h
COMPUTER_MAX_ACTIVE_PER_USER = int(os.getenv("COMPUTER_MAX_ACTIVE_PER_USER", "1"))
COMPUTER_MAX_MINUTES = int(os.getenv("COMPUTER_MAX_MINUTES", "15"))                 # then it is stopped and we read what it has
# How often a running job is looked in on, and how often the computer's own sweep runs (agent_tasks.fire_computer).
# Both were a minute in practice: the look was set to 20s, but the sweep that does the looking ran every 60s.
COMPUTER_POLL_SECONDS = int(os.getenv("COMPUTER_POLL_SECONDS", "5"))
COMPUTER_SWEEP_SECONDS = int(os.getenv("COMPUTER_SWEEP_SECONDS", "5"))
COMPUTER_MAX_FILES = int(os.getenv("COMPUTER_MAX_FILES", "3"))
COMPUTER_MAX_FILE_BYTES = int(os.getenv("COMPUTER_MAX_FILE_BYTES", str(8 * 1024 * 1024)))
COMPUTER_FILE_TTL_DAYS = int(os.getenv("COMPUTER_FILE_TTL_DAYS", "30"))
COMPUTER_CONTINUE_HOURS = int(os.getenv("COMPUTER_CONTINUE_HOURS", "48"))           # how long a finished job can be picked up
# Feature flag — when false, build_memory_block returns legacy user.memory blob for every agent_type.
# Extractions still WRITE to user_profile_memory so flipping back to true preserves data.
USER_PROFILE_MEMORY_ENABLED = os.getenv("USER_PROFILE_MEMORY_ENABLED", "true").lower() == "true"

# heartbeat-stale-thread Fixes 2+3 — category crowding. food_on_hand is transient
# INVENTORY: entries older than this many days are invalidated into history on the
# next write pass / nightly consolidation (0 = TTL off). Grocery bought Aug 6 is
# irrelevant by Aug 20; it must never live in the immortal constraints bucket.
FOOD_ON_HAND_TTL_DAYS = int(os.getenv("FOOD_ON_HAND_TTL_DAYS", "14"))
# food_preferences bucket (likes/dislikes/habits that aren't restrictions) + reclassification of
# food facts misfiled under training_preferences (live 2026-10-17, user 40: "no shakes" evicted
# his machines-over-barbell preference).
MEMORY_FOOD_PREFERENCES_ENABLED = os.getenv("MEMORY_FOOD_PREFERENCES_ENABLED", "true").lower() == "true"
# A fact that restates a typed column (steps, cooking situation, tracker, a food already in
# restrictions, weekly days, training time) is skipped at write time instead of spending cap room.
MEMORY_TYPED_DUP_SKIP_ENABLED = os.getenv("MEMORY_TYPED_DUP_SKIP_ENABLED", "true").lower() == "true"
# Nightly consolidation closes pre-existing entries that restate a typed column (backlog of the above).
MEMORY_TYPED_DUP_SWEEP_ENABLED = os.getenv("MEMORY_TYPED_DUP_SWEEP_ENABLED", "true").lower() == "true"
# Superseded safety states ("currently ill" after "fully recovered") close via the
# trigger-audited validity mechanism instead of coexisting immortally and crowding
# the category cap (the live cause of grocery/food evictions). Ship-on + instrumented
# (every closure logs at WARNING); the flag is the rollback lever.
MEMORY_SAFETY_SUPERSESSION_ENABLED = os.getenv("MEMORY_SAFETY_SUPERSESSION_ENABLED", "true").lower() == "true"
# A word in a text that can mean an injury, a condition, an allergy or a diet is no longer saved by code as a
# permanent safety note, a restriction or a diet (a joke about a dessert "giving me diabetes" became a medical
# note; "hurt my macros" an injury). The match is kept for the coach's next reply turn, and the coach saves what
# the person actually said about themselves (safety_mentions.py). A bug fix, on for everyone; off is the way back.
SAFETY_MENTIONS_TO_COACH_ENABLED = os.getenv("SAFETY_MENTIONS_TO_COACH_ENABLED", "true").lower() == "true"

# memory-update-recall — the `remember` tool recalled stated facts WORSE than legacy
# extraction (parity eval 40% vs 47%) because updates duplicated instead of replacing,
# then the fresh copy got evicted. These four flags gate the fixes; all default ON with
# the flag as the rollback lever (ship-on culture).
#
# Fix 1 — fuzzy update matching: when remember(action="update") passes a PARAPHRASED
# replaces_text that isn't a literal substring of any stored entry, fall back to a
# topic-token overlap match (unique non-safety entry only) and REPLACE it, instead of
# logging MEMORY_UPDATE_MISMATCH and adding a duplicate.
MEMORY_FUZZY_UPDATE_ENABLED = os.getenv("MEMORY_FUZZY_UPDATE_ENABLED", "true").lower() == "true"
# Fix 2 — expose short entry ids in the injected memory block so the model can target
# an existing fact precisely with update/invalidate (invalidate needs an entry_id; the
# render used to emit none, so the model could only use the fragile substring update).
MEMORY_ENTRY_IDS_IN_PROMPT_ENABLED = os.getenv("MEMORY_ENTRY_IDS_IN_PROMPT_ENABLED", "true").lower() == "true"
# Fix 3 — write-time dedup of a plain add that clearly contradicts/supersedes a unique
# same-topic non-safety entry (e.g. a changed preferred gym), so the two don't coexist.
# Conservative (high overlap + unique match required); never machine-closes safety.
MEMORY_WRITE_DEDUP_ENABLED = os.getenv("MEMORY_WRITE_DEDUP_ENABLED", "true").lower() == "true"
# Fix 4 — eviction protection: a just-added fact (esp. one that just superseded another,
# uses=0) must not be the first evicted while the stale entry it replaced (uses>0)
# survives. Protects freshly-written / just-superseding ids from the eviction pass.
MEMORY_EVICT_PROTECT_FRESH_ENABLED = os.getenv("MEMORY_EVICT_PROTECT_FRESH_ENABLED", "true").lower() == "true"
# The same protection, past the write pass (2026-12-16, user 51: a lesson saved at 05:50:37 was evicted at
# 05:51:49 by the next save, reason=global_hard_cap). `uses` is bumped every turn an entry is shown, so on a
# full profile "lowest uses" is always the NEWEST entry: each new fact was evicted by the one after it. An
# entry written within this many days is evicted only when nothing older is left. 0 = the old order.
MEMORY_EVICT_FRESH_GRACE_DAYS = float(os.getenv("MEMORY_EVICT_FRESH_GRACE_DAYS", "14"))
# Fix 6 — semantic update tier: the fuzzy matcher (Fix 1) is LEXICAL (topic-token
# overlap) so it still misses SYNONYM-level paraphrases ("Bedtime: 23:00" vs "going to
# sleep around 12am") that share no literal token. When BOTH the literal substring match
# AND the lexical fuzzy match miss AND the category has candidate entries, do ONE cheap
# Haiku call to pick the entry the new fact supersedes (or 'none'). Fail-open: any
# error/junk falls back to today's add. Never a call on an empty/one-off add; safety
# entries are never offered as candidates. Flag is the rollback lever.
MEMORY_SEMANTIC_UPDATE_ENABLED = os.getenv("MEMORY_SEMANTIC_UPDATE_ENABLED", "true").lower() == "true"

# Phase C1/C1.5 — prompt caching + cost telemetry.
# Anthropic API pricing, USD per 1M tokens. Verified Jun 2026 — update if rates change.
# Per-million list prices. "cache_read" is the per-model cached-input multiplier where it
# differs from CACHE_READ_MULTIPLIER (Opus 5.5 reads at $0.20/M = 0.05× its $4 input).
MODEL_PRICING = {
    "opus55": {"input": 4.00, "output": 20.00, "cache_read": 0.05},   # claude-opus-5-5
    "opus":   {"input": 5.00, "output": 25.00},                       # claude-opus-4-8 and older
    "sonnet": {"input": 2.00, "output": 10.00},   # claude-sonnet-5 list price (was the 4.6 rate)
    "sonnet55": {"input": 2.00, "output": 10.00, "cache_read": 0.05},   # claude-sonnet-5-5 and 5-6: reads at 5%
    "haiku":  {"input": 1.00, "output": 5.00},
    "haiku55": {"input": 0.10, "output": 0.50},                       # claude-haiku-5-5, prompts up to 100k tokens
    # OpenAI (openai_bridge.py), its price page 2026-12-24. A stored piece kept 30 minutes costs 1.25x like our
    # 5-minute one; kept 12 hours it costs 2.5x where our 1-hour one costs 2x ("cache_write_long").
    "sol":    {"input": 2.00, "output": 10.00, "cache_read": 0.05, "cache_write_long": 2.5},   # gpt-6.2-sol
}
# Which company each key above is billed by, and how the admin console names it.
MODEL_LABELS = {
    "opus55": ("Claude Opus 5.5", "Anthropic"), "opus": ("Claude Opus (older)", "Anthropic"),
    "sonnet": ("Claude Sonnet 5", "Anthropic"), "sonnet55": ("Claude Sonnet 5.5 / 5.6", "Anthropic"),
    "haiku": ("Claude Haiku 4.5", "Anthropic"), "haiku55": ("Claude Haiku 5.5", "Anthropic"),
    "sol": ("GPT-6.2 Sol", "OpenAI"),
}
CACHE_WRITE_MULTIPLIER = 1.25   # 5-min ephemeral cache write, on the input rate
CACHE_WRITE_MULTIPLIER_1H = 2.0 # 1-hour ephemeral cache write, on the input rate
CACHE_READ_MULTIPLIER  = 0.10   # cached-input read (90% off), on the input rate
# Prompt-cache TTL for the STABLE prefix blocks (the voice prompt, the meal-routing
# prompt, training knowledge, the onboarding head). 2026-10-26 spend read: cache WRITES
# were 61% of the Opus bill ($69 of $114/wk) — the ~33k-token voice prompt sat behind a
# 5-minute TTL while 34% of consecutive calls were >5 min apart (but only 1% >60 min),
# so it was re-written at 1.25× on 29% of heartbeat calls, 35% of replies and 100% of
# reminders. "1h" keeps it warm across those gaps (writes cost 2× but happen ~30× less).
# Rule: 1-hour entries must precede 5-minute ones in a request — every site puts the
# stable blocks first and leaves per-turn context uncached, so this holds. "5m" = old.
PROMPT_CACHE_TTL = os.getenv("PROMPT_CACHE_TTL", "1h")
# Keep-alive for those 1-hour entries (cache_keepalive.py): a prefix untouched for
# REFRESH_MIN gets a max_tokens=0 re-send (bills only the cache read, returns nothing),
# until IDLE_HOURS after its last real call. Live 2026-10-28: rewrites after 1.5–3h
# overnight gaps were 66% of the day. false = off (entries just lapse, as before).
CACHE_KEEPALIVE_ENABLED = os.getenv("CACHE_KEEPALIVE_ENABLED", "true").lower() == "true"
# Two billing-only caching changes (cost read 2026-12-17: $205/wk, 46% of it uncached input).
# TURN_TAIL: a reply is ~3 model calls and each re-sent the person's ~11k-token context plus the turn so far
# at full price. One moving 5-minute breakpoint on the newest message lets calls 2..n read it from cache
# (replayed on a week of token_usage: that line $38 → $19). HEARTBEAT_STATIC: the heartbeat's fixed
# instructions (~3k tokens, 916 decisions a week) become their own 1-hour block after the voice prompt
# instead of riding in the uncached per-person block. Neither changes a word the model reads.
# Check-in decisions are 38% of model spend (2026-12-17: 910 a week reach the model, 89 become texts).
# NIGHT GUARD: between NIGHT_START and NIGHT_END on the person's own clock (or their own wake time, if that
# is earlier) the model is only asked when they have texted in the last NIGHT_RECENT_TEXT_MIN minutes.
# Replayed on a week (scripts/heartbeat_replay.py): skips 76 decisions, silences 0 of 89 texts. These were
# night owls whose own quiet hours start at 3-4am. It gates the check-in DECISION only (heartbeat_tick), not
# the recap, promised follow-ups or offers that share guardrail_reason.
HEARTBEAT_NIGHT_GUARD_ENABLED = os.getenv("HEARTBEAT_NIGHT_GUARD_ENABLED", "true").lower() == "true"
HEARTBEAT_NIGHT_START_HOUR = int(os.getenv("HEARTBEAT_NIGHT_START_HOUR", "0"))
HEARTBEAT_NIGHT_END_HOUR = int(os.getenv("HEARTBEAT_NIGHT_END_HOUR", "6"))
HEARTBEAT_NIGHT_RECENT_TEXT_MIN = int(os.getenv("HEARTBEAT_NIGHT_RECENT_TEXT_MIN", "90"))
# SCREEN SHADOW: could a much cheaper model answer the speak / stay-silent question first and pass only the
# maybes to the coach? No code rule can (skipping "nothing new" moments would silence 23 of 89 texts). In
# shadow the cheap model is shown the same request before the real decision and its choice is recorded on
# the tick (heartbeat_ticks.screen_verdict); the real decision never reads it. ~$0.005 a decision. Pass mark
# agreed before the run: "silent" on almost none of the ticks where the coach really texted.
HEARTBEAT_SCREEN_SHADOW = os.getenv("HEARTBEAT_SCREEN_SHADOW", "true").lower() == "true"
HEARTBEAT_SCREEN_MODEL = os.getenv("HEARTBEAT_SCREEN_MODEL", "claude-haiku-5-5")
TURN_TAIL_CACHE_ENABLED = os.getenv("TURN_TAIL_CACHE_ENABLED", "true").lower() == "true"
# A reply restarted by a second text reuses the cached context (agent_loop.run_agent_loop). When a text lands before
# the first model call of a reply is back, the reply is thrown away and run again with both texts; about three
# quarters of each throwaway's cost was storing the ~17k-token per-person context again, because that block already
# held the new text (and a minute-old clock) and so its bytes differed. On: the texts the reply answers are left out
# of RECENT CONVERSATION (they are in the message it answers, once), a reply that can be thrown away builds its
# context against the arrival of its first text, and the block ends on a 5-minute breakpoint (a middle stable one
# gives way when the request would carry five). Off: the context as before, uncached until the turn's own tail.
RESTART_REUSES_CONTEXT_ENABLED = os.getenv("RESTART_REUSES_CONTEXT_ENABLED", "true").lower() == "true"
HEARTBEAT_STATIC_CACHE_ENABLED = os.getenv("HEARTBEAT_STATIC_CACHE_ENABLED", "true").lower() == "true"
# What causes the daily re-store just after 00:00 UTC: a forced look at every held prefix at 23:58, 00:02
# and 00:10 UTC, and a record whenever a site's cached prefix changes (cache_keepalive.probe / note →
# cache_events; scripts/cache_midnight_report.py reads them). About 25 cents a day of cache reads.
CACHE_MIDNIGHT_PROBE_ENABLED = os.getenv("CACHE_MIDNIGHT_PROBE_ENABLED", "true").lower() == "true"
# One tool list for everyone (shared_tools.py). The tool list is the front of the stored copy of the standing
# instructions, and it was built per person: 15 different lists on replies and 5 on check-ins in the week to
# 2026-12-24, each its own stored copy, 98 stores, $52 of that week's $210. With this on every reply is sent the
# same list and every check-in the same list; where a person's own list differs, one message after their text
# withdraws, adds or swaps tools for them (Anthropic's mid-conversation tool changes, beta inline-tools-2026-09-15,
# checked live on claude-opus-5-5 that day). The coach can call exactly the tools it could before. false = each
# request carries the person's own list again, as it did.
SHARED_TOOL_LIST_ENABLED = os.getenv("SHARED_TOOL_LIST_ENABLED", "true").lower() == "true"
CACHE_KEEPALIVE_REFRESH_MIN = int(os.getenv("CACHE_KEEPALIVE_REFRESH_MIN", "50"))
CACHE_KEEPALIVE_IDLE_HOURS = float(os.getenv("CACHE_KEEPALIVE_IDLE_HOURS", "6"))
CACHE_KEEPALIVE_MAX_ENTRIES = int(os.getenv("CACHE_KEEPALIVE_MAX_ENTRIES", "8"))
CACHE_KEEPALIVE_SWEEP_MINUTES = int(os.getenv("CACHE_KEEPALIVE_SWEEP_MINUTES", "5"))
TWILIO_COST_PER_SEGMENT = 0.015 # volume-based; keep separate from API cost
# Feature flag — when false, system prompts ship as a single string (no cache_control blocks).
# Lets us roll back the structural prompt-caching change without a redeploy if something breaks.
PROMPT_CACHING_ENABLED = os.getenv("PROMPT_CACHING_ENABLED", "true").lower() == "true"

# Part B — workout logging mode. State machine that puts the coach in silent
# set-by-set logging mode until the user texts an exit signal. See
# plans/cued-memory-architecture-joyful-ullman.md Part B.
HAIKU_MODEL = "claude-haiku-4-5-20251001"      # per-set parse uses Haiku (3x cheaper than Sonnet)
# Onboarding field extraction: Sonnet, not Haiku. Live (2026-09-11, user 27): Haiku
# inferred cooking_situation=mostly_eat_out from a malatang ANECDOTE and diet=omnivore
# from nothing — "only what the user clearly stated" needs a model that obeys it. A
# wrong field here steers every meal suggestion for the whole relationship; onboarding
# is one conversation per user, so the cost delta is noise.
ONBOARDING_EXTRACTOR_MODEL = os.getenv("ONBOARDING_EXTRACTOR_MODEL", "claude-sonnet-5")
# memory-update-recall Fix 5 — routine parse output ceiling. A long pasted split
# (six body-part days, every exercise) blew the old hardcoded 3000-token cap →
# stop_reason=max_tokens → the whole paste was dropped. Raised to 8000 (matching the
# PR #97 receipt-extractor precedent) so a full routine fits.
ROUTINE_PARSE_MAX_TOKENS = int(os.getenv("ROUTINE_PARSE_MAX_TOKENS", "8000"))
# Even 8000 can truncate a truly huge paste; when it does, salvage the day-objects that
# parsed fully instead of returning {} (all-or-nothing) and losing the whole routine.
ROUTINE_PARSE_SALVAGE_ENABLED = os.getenv("ROUTINE_PARSE_SALVAGE_ENABLED", "true").lower() == "true"
# routine-capture-fix (2026-09-27, live incident user 31): a dictated pull day saved WRONG —
# four bicep OPTIONS ("ez bar OR seated db OR cable bayesian OR two-hand") became four separate
# curl slots on every card, and the stated "pull ups to warm up" first slot was dropped.
# ROUTINE_ALTERNATIVES_ENABLED: "A or B or C" for one movement is ONE slot whose label carries
# the alternatives ("ez bar curl (or cable curl / two-hand cable curl)"), never N slots.
ROUTINE_ALTERNATIVES_ENABLED = os.getenv("ROUTINE_ALTERNATIVES_ENABLED", "true").lower() == "true"
# ROUTINE_DEFAULT_SETS_REPS_ENABLED: a dictated routine ("lat pulldown, seated rows, back
# extensions") often has no sets×reps — default a MISSING count to 3×10 so the movement is
# captured, not dropped. A present-but-unparseable count ("lots") stays malformed → dropped.
ROUTINE_DEFAULT_SETS_REPS_ENABLED = os.getenv("ROUTINE_DEFAULT_SETS_REPS_ENABLED", "true").lower() == "true"
ROUTINE_DEFAULT_SETS = int(os.getenv("ROUTINE_DEFAULT_SETS", "3"))
ROUTINE_DEFAULT_REPS = int(os.getenv("ROUTINE_DEFAULT_REPS", "10"))
# ROUTINE_CAPTURE_OFFER_ENABLED: when a card falls back to the GENERIC default for a day the
# user has no saved routine for, surface that state (loop context + start_workout_session tool
# result) so the coach labels it "starting defaults" and offers to capture their real exercises,
# instead of silently claiming the generic card is theirs.
ROUTINE_CAPTURE_OFFER_ENABLED = os.getenv("ROUTINE_CAPTURE_OFFER_ENABLED", "true").lower() == "true"
# Post-turn memory extraction (app.extract_and_store_memory): same story, same fix.
# Live 2026-09-11 (user 27) on Haiku: constraints=["messed up"] clipped from a sentence
# (constraints render into EVERY prompt), "Thursday, Sep 12, 2026" (a Saturday) for
# "yesterday", and "im cs" stored nowhere. memory.sanitize_facts is the deterministic
# backstop under whichever model runs here.
MEMORY_EXTRACTOR_MODEL = os.getenv("MEMORY_EXTRACTOR_MODEL", "claude-sonnet-5")

# Phase 2 — single agent loop (inbound). The loop runs on Opus 4.8, which REJECTS
# temperature/top_p/top_k and manual budget_tokens with a 400. Loop passes no sampling
# params; adaptive thinking + low effort held constant (see
# rewrite/phase-2/INVESTIGATION.md §5). Env-overridable.
# 2026-10-26: Opus 4.8 → Opus 5.5 (lever 4 of the cost pass). Same tokenizer, same request
# surface we already use (adaptive thinking, explicit effort, no forced tool_choice, no
# thinking replay across turns), $4/$20 vs $5/$25 and cache reads at $0.20/M vs $0.50/M.
# Rollback = AGENT_LOOP_MODEL=claude-opus-4-8 in Railway (no code change). Gate was the
# tier-2 anchors (heartbeat, daily rhythm, meal routing/estimation, voice, onboarding).
# Sonnet 5.6 for replies is tested (2026-12-24, PR #565: about half the cost, same speed, release check 128 of 129)
# and NOT approved. It went out by mistake in the 2026-12-27 1:11am ship and was undone nine minutes later, before
# anyone was answered on it. Founder, 2026-12-27: "i didnt approve this switch yet". Railway also pins
# AGENT_LOOP_MODEL and COACH_MODEL to claude-opus-5-5 since 1:19am that night: when the switch is approved, those two variables
# have to be removed as well, or this default changes nothing. The computer's own model is COMPUTER_MODEL, below.
AGENT_LOOP_MODEL = os.getenv("AGENT_LOOP_MODEL", "claude-opus-5-5")
# How hard the coach thinks before a reply (output_config.effort: low | medium | high). At low it writes with no
# thinking at all, and a text that carries a direct question plus something it could look up gets the question
# answered and the rest ignored (2026-12-17, user 110: asked for dinner portions and named the restaurant; replayed
# from the saved context it searched 0 of 66 times at low, whatever the prompt, the context or the tools said, and
# 11 of 12 at medium). Measured on 15 real turns: medium adds about 1.6s and 160 output tokens to a reply. It applies
# to every call of a reply turn, and the cached prefix (tools and standing prompt) does not depend on it.
AGENT_LOOP_EFFORT = os.getenv("AGENT_LOOP_EFFORT", "low").strip().lower()
if AGENT_LOOP_EFFORT not in ("low", "medium", "high"):
    AGENT_LOOP_EFFORT = "low"
# Phase 6 Commit C retired the legacy pipeline, so the loop is the sole responder.
# This flag is kept as a permanently-on lever (many tests toggle it, and turning it
# off is a deliberate kill-switch that now routes to the safe minimal error reply
# rather than any legacy path). Prod sets it true via env.
SINGLE_AGENT_LOOP_ENABLED = os.getenv("SINGLE_AGENT_LOOP_ENABLED", "false").lower() == "true"
# The loop's output ceiling is SEPARATE from MAX_RESPONSE_TOKENS (the SMS reply
# governor, used by legacy). A loop turn must fit adaptive-thinking tokens + one or
# more tool-call JSONs + the reply, all of which count against output — a tight cap
# truncates a multi-item turn (e.g. a calendar screenshot → several log_event calls),
# giving stop_reason=max_tokens with no text. Output is cheap relative to that
# failure, and max_tokens is a CEILING, not spend — only generated tokens bill.
# 8000 leaves room for future tools/features with heavier tool-JSON + reasoning
# turns while staying under the ~16k non-streaming SDK-timeout zone.
AGENT_LOOP_MAX_TOKENS = int(os.getenv("AGENT_LOOP_MAX_TOKENS", "8000"))

# Phase 3 tools — each behind its own flag, added one at a time.
# Bound the tool loop (unbounded agent loops = runaway bills). 8 comfortably fits the
# realistic worst case — a schedule dump wanting ~6 events plus a meal photo in one
# buffer flush — even if the model works through them across turns rather than batching.
# Inbound buffer bands, seconds (min, max), env-tunable without a deploy of code:
#   ONBOARDING_BUFFER_S  — one short answer at a time; 5–8 catches an immediate double-text.
#   REPLY_BUFFER_S       — every post-onboarding text. Founder 2026-09-23: the old
#                          "fresh thread 90–150s" band was dead code (the just-logged inbound
#                          always read as an active conversation) and 20–30 still felt long
#                          for direct asks ("send my card", "my link") — one short band now.
#   PHOTO_BUFFER_S       — a captionless photo: the caption usually follows the pic.
def _band(env, default):
    raw = os.getenv(env, default)
    try:
        lo, hi = [int(x) for x in raw.replace("-", ",").split(",")[:2]]
        return (max(1, lo), max(max(1, lo), hi))
    except Exception:
        lo, hi = [int(x) for x in default.split(",")]
        return (lo, hi)
ONBOARDING_BUFFER_S = _band("ONBOARDING_BUFFER_S", "5,8")
REPLY_BUFFER_S = _band("REPLY_BUFFER_S", "10,15")
PHOTO_BUFFER_S = _band("PHOTO_BUFFER_S", "45,60")
# A poll vote is a complete answer — nobody types a follow-up to a tap (founder 2026-11-14:
# "replies to a poll should be near instant… i wasn't gonna send a follow up"). The buffer
# machinery still runs (a tap + an immediate text still merge) but the wait is ~1s.
POLL_VOTE_BUFFER_S = _band("POLL_VOTE_BUFFER_S", "1,1")
# Keep every turn's reply time in turn_latencies (turn_latency.py, 2026-12-13) so the admin
# console can show how fast we reply, overall and per person. Telemetry only — written after
# the reply is sent. false = log line only, as before.
TURN_LATENCY_RECORD_ENABLED = os.getenv("TURN_LATENCY_RECORD_ENABLED", "true").lower() == "true"

# Reply latency (founder 2026-11-20: "takes forever to reply… but we don't want to miss
# texts"; prod p50 text→reply was 36s against the 10–15s band). Four knobs, none drops a text:
#   REPLY_BUFFER_COMPLETE_S — a post-onboarding text that READS COMPLETE (a question, a
#       direct ask, terminal punctuation; inbound_band.looks_complete) waits this shorter band.
#       Fragments ("did legs and", bare "yeah") keep REPLY_BUFFER_S. 45d of prod: a text
#       ending in ?/./! gets a follow-up 13–22% of the time vs 26–34% for unpunctuated ones.
#   ADAPTIVE_REPLY_BAND_ENABLED — off → every text takes REPLY_BUFFER_S, as before.
#   CONTINUATION_BUFFER_S — a text landing while a turn is IN FLIGHT (or within
#       BUFFER_JOIN_WINDOW_S of a flush) already waits for that reply; it no longer ALSO
#       pays the full band first. The buffer stays open during the in-flight wait, so a
#       further text joins the same turn (message_buffer._flush_buffer).
#   BUFFER_MIN_REMAINING_S — the band counts from webhook ARRIVAL (the pre-pass used to
#       add ~3s on top); this is the floor when the pre-pass ate the whole band.
REPLY_BUFFER_COMPLETE_S = _band("REPLY_BUFFER_COMPLETE_S", "6,8")
ADAPTIVE_REPLY_BAND_ENABLED = os.getenv("ADAPTIVE_REPLY_BAND_ENABLED", "true").lower() == "true"
CONTINUATION_BUFFER_S = _band("CONTINUATION_BUFFER_S", "2,2")
CONTINUATION_SHORT_BAND_ENABLED = os.getenv("CONTINUATION_SHORT_BAND_ENABLED", "true").lower() == "true"
BUFFER_MIN_REMAINING_S = float(os.getenv("BUFFER_MIN_REMAINING_S", "1.0"))
# Typing dots on arrival only when the wait is short; a 45–60s photo hold would leave
# dots up for a minute, so those get dots at flush (existing behaviour).
TYPING_ON_ARRIVAL_MAX_S = int(os.getenv("TYPING_ON_ARRIVAL_MAX_S", "20"))

# No-wait replies (turn_gate.py, message_buffer.Turn; founder 2026-12-12). Measured 12-06→12-12 over
# 293 coach turns: the median reply took 21.8s and 12.0s of that was the wait above, while 88% of
# turns were a single text. With this on, NO text is held — in setup or after it, words or a
# photo: the model starts NO_WAIT_START_DELAY_S after it arrives, and what the wait protected is
# kept another way —
# nothing is written or sent until the model's first call is back, and a text that lands before
# then throws that work away and the turn runs again with both texts. A text that lands after it
# is a continuation, as before.
#   NO_WAIT_REPLY_ENABLED     — the switch. Off = every band above applies, exactly as before.
#   NO_WAIT_USER_IDS          — when set, only these user ids get it (a trial on a few people).
#   NO_WAIT_START_DELAY_S     — how long after arrival the turn starts (parts of one message
#                               arrive as separate events a fraction of a second apart).
#   NO_WAIT_ACT_FLOOR_S       — the turn never acts sooner than this after the newest text, even
#                               when the model is ready earlier. 0 = act the moment it is ready.
#                               Of 28 follow-ups the old wait caught, 6 came within ~4s (the
#                               model's own time), 11 within 6s, 15 within 8s.
#   NO_WAIT_UNFINISHED_FLOOR_S — the floor for a text that plainly is not finished ("did legs
#                               and", "wait one more thing", a trailing "...").
#   NO_WAIT_PHOTO_FLOOR_S     — the floor for a photo sent without words (the caption usually
#                               follows). The model reads the photo DURING this time, so it is
#                               close to the whole wait, where PHOTO_BUFFER_S (45–60s) was a hold
#                               before the model even started. Of 13 captions measured after a
#                               bare photo: 7 came within 10s, 8 within 12s, 11 within 16s; a
#                               caption that misses is a continuation and corrects the log.
#                               Was 12; 9 since 2026-12-30 (founder: "why 12 seconds? should we
#                               lower that?", then "lets go with 9" over the 10 proposed below). Measured 12-09→12-30 on the 169 bare photos that were
#                               the last of their burst: the next text came <1s after in 63 (one send
#                               split in two), 1–3s 9, 3–6s 3, 6–9s 7, 9–12s 2, 12–16s 9, 16–25s 4,
#                               >25s 69, none 3 (the coach had already answered before 3 of the
#                               12–16s, all 16–25s and 68 of the >25s ones: a new message, not a
#                               caption). On 56 photo-alone turns (12-23→12-30 logs, AGENT_LOOP_TIMING)
#                               the first model call took 6.7s median and was back 8.6s median after
#                               the photo (p75 10.7s); with the photo start delay below that is
#                               ~11.1s, so at 12 the floor still held 33 of 56 turns by 1.6s on
#                               average (a photo-alone reply 0.6s slower than before), at 10 it holds
#                               24 by 0.6s (0.4s faster than before). A caption at 10–12s (1 in 21
#                               days) is still caught on 55% of turns because the call is still out;
#                               one that misses still joins the reply if it lands while that is being
#                               written (LATE_TEXT_FOLD_ENABLED). At 9 (the founder's pick) it holds
#                               11 of 56 by 0.3s (0.7s faster than before), at a cost of ~0.3 more
#                               late captions in 21 days than at 10.
#   NO_WAIT_PHOTO_START_DELAY_S — the start delay when the newest text is a photo with no words
#                               (NO_WAIT_START_DELAY_S for every other text). 13 of 59 thrown-away
#                               first calls (12-24→12-30, agent_loop.superseded, $0.13 each) were a
#                               bare photo whose caption landed after the model had started, 11 of
#                               them within 3s. 72 of the 84 captions that come within 12s come
#                               within 3s: they join before the model starts and it runs once. The
#                               photo cannot act before NO_WAIT_PHOTO_FLOOR_S, so starting later
#                               costs little reply time (see the floor's numbers above).
# A text that lands AFTER the turn has acted (a tool is running, the reply is being written). No-wait
# replies cover the text that lands before: the work is thrown away and redone with both. After, the
# first reply used to go out unchanged and the second text got a turn of its own (12-13 to 12-17: 18 of
# 306 turns, 12 of them two replies). With this on, when the coach has a reply ready it asks the buffer
# for anything that arrived meanwhile; the drafted reply is not sent, the new text goes to the model in
# the same turn beside what was already done, and one reply covers both (message_buffer.take_late_texts,
# the loop's `late_texts`). Plain texts only: a photo or a poll tap still gets its own turn.
#   LATE_TEXT_FOLD_ENABLED  — the switch. ON for everyone since 2026-12-18 (the founder tried it on his own
#                             number the night before). LATE_TEXT_FOLD_ENABLED=false puts it back as before.
#   LATE_TEXT_FOLD_USER_IDS — a trial list, when one is wanted again: only these user ids get it. The
#                             2026-12-17 trial read it from the environment; that variable is no longer read,
#                             so the value left on the server (51) does not hold everyone else back.
#   LATE_TEXT_FOLD_MAX      — how many times one turn can be folded into before its reply goes anyway.
LATE_TEXT_FOLD_ENABLED = os.getenv("LATE_TEXT_FOLD_ENABLED", "true").lower() == "true"
LATE_TEXT_FOLD_USER_IDS: frozenset = frozenset()
LATE_TEXT_FOLD_MAX = int(os.getenv("LATE_TEXT_FOLD_MAX", "2"))
NO_WAIT_REPLY_ENABLED = os.getenv("NO_WAIT_REPLY_ENABLED", "false").lower() == "true"
# A newer text landing while a no-wait turn's first model call is out stops that turn at once, so the restart with
# every text starts now instead of after the call (turn_gate.call_watching; founder 2026-12-22, a "!!" cost 15s).
SUPERSEDE_STOPS_FIRST_CALL_ENABLED = os.getenv("SUPERSEDE_STOPS_FIRST_CALL_ENABLED", "true").lower() == "true"       # on for everyone (trial.ON_FOR_EVERYONE)
NO_WAIT_USER_IDS = frozenset(
    int(x) for x in os.getenv("NO_WAIT_USER_IDS", "").replace(" ", "").split(",") if x.isdigit())
NO_WAIT_START_DELAY_S = float(os.getenv("NO_WAIT_START_DELAY_S", "0.5"))
NO_WAIT_ACT_FLOOR_S = float(os.getenv("NO_WAIT_ACT_FLOOR_S", "6"))
NO_WAIT_UNFINISHED_FLOOR_S = float(os.getenv("NO_WAIT_UNFINISHED_FLOOR_S", "10"))
NO_WAIT_PHOTO_FLOOR_S = float(os.getenv("NO_WAIT_PHOTO_FLOOR_S", "9"))
NO_WAIT_PHOTO_START_DELAY_S = float(os.getenv("NO_WAIT_PHOTO_START_DELAY_S", "3"))

# The pause between the bubbles of one reply (sms.bubble_delay): CHARS_PER_S characters of the
# bubble just sent per second, clamped to [MIN, MAX]. Was 25 chars/s in [1.0, 3.5] — measured
# 2026-12-13 (founder: "do the next steps to optimize"), bubbles of one reply landed 5.2s apart
# (a 3.3s pause + ~1.9s to send), so a three-bubble reply took 12s from first bubble to last.
# 2026-12-17 (founder, to pay for the reply thinking harder: "yeah do 1 and 2"): was 50 chars/s in [0.5, 1.75]. Measured
# on 120 bubble gaps over four days, bubbles landed 2.9s apart on average, 1.5s of it this pause (most bubbles are long
# enough to draw the 1.75 cap) and a median 0.6s the send itself. Now 150 chars/s in [0.25, 0.75]: about 0.85s less per
# extra bubble. Sends stay one after another, so the order they land in is unchanged.
# The most bubbles one message goes out as (sms.bubble_cap). Was a fixed 3 until 2026-12-27, which folded every
# part after the second into one long bubble without saying so. 8 is a ceiling for a broken reply, not a
# style rule: the coach writes more than three parts about once in 600 replies.
BUBBLE_CAP = int(os.getenv("BUBBLE_CAP", "8"))
BUBBLE_PAUSE_MIN_S = float(os.getenv("BUBBLE_PAUSE_MIN_S", "0.25"))
BUBBLE_PAUSE_MAX_S = float(os.getenv("BUBBLE_PAUSE_MAX_S", "0.75"))
BUBBLE_PAUSE_CHARS_PER_S = float(os.getenv("BUBBLE_PAUSE_CHARS_PER_S", "150"))
AGENT_LOOP_MAX_TOOL_ITERS = int(os.getenv("AGENT_LOOP_MAX_TOOL_ITERS", "8"))
# NARRATION_SALVAGE_ENABLED (2026-10-02, live incident founder msg 5656): the model sent
# two paragraphs of planning notes ("They're angry and venting… Best move: brief…") and
# then the real line ("Bad day. I'll back off.") as ONE text. Detection widened to a
# planning-marker cluster (agent_tools._PLANNING_MARKERS, >=2 distinct); when the flagged
# text ends in a short direct paragraph, send just that instead of a retry. Off → the
# pre-existing nudge-once-then-drop path, byte-identical.
NARRATION_SALVAGE_ENABLED = os.getenv("NARRATION_SALVAGE_ENABLED", "true").lower() == "true"
# A correction / callout never gets silence: when the inbound reads as "you got this wrong /
# i told you already" and the model answers with the reaction-only sentinel, ONE forced
# follow-up asks for a line that owns it. Live 2026-10-09 20:31 (user 48): "You should know
# about the project I have due today / I'm still working on it / It's the third time i tell
# you atp" → remember(lesson) + [silent] — nothing sent.
CORRECTION_SILENCE_NUDGE_ENABLED = os.getenv("CORRECTION_SILENCE_NUDGE_ENABLED", "true").lower() == "true"
# A bare [silent] with no tapback and no tool send this turn gets a 👍 in code (iMessage only; SMS stays silent).
# Live 2026-10-17 (user 40): "Okay thank youuu" → nothing at all.
SILENT_SENTINEL_BACKFILL_ENABLED = os.getenv("SILENT_SENTINEL_BACKFILL_ENABLED", "true").lower() == "true"
# A plan written as TEXT while a card is open → one forced follow-up to put it ON the card
# (start_workout_session with exercises=). Live 2026-10-08 02:14 (user 48, friend's gym): the
# coach typed a six-move plan and said "tap sets on the card" while the card still held the
# default exercises; the card was only rebuilt after "send it as a card then?".
PLAN_TEXT_RECARD_NUDGE_ENABLED = os.getenv("PLAN_TEXT_RECARD_NUDGE_ENABLED", "true").lower() == "true"
# The lowercase friend voice, in code (voice_norm.lowercase_lead): sentence-initial
# capitals and the pronoun I are lowered on every coach reply. Live 2026-10-05/06 (user 48):
# "What", "Nice. go film it", "Yeah, you're at 980 for the day, 35g protein."
LOWERCASE_REPLIES_ENABLED = os.getenv("LOWERCASE_REPLIES_ENABLED", "true").lower() == "true"
# Plain English for the people who don't text in slang (plain_voice.py). Founder 2026-11-09, user 94
# (67, met in person): "for older folks, like robert, we drop the whole slang spelling and all of
# that. we type out normally and text like a normal regular person." A hand-set users.plain_voice
# wins; otherwise a sign-up age at or past the floor. The model is told, and every send to them is
# re-spelled in code (u → you, ur → your / you're, sentences capitalized). 0 = age never decides.
PLAIN_VOICE_ENABLED = os.getenv("PLAIN_VOICE_ENABLED", "true").lower() == "true"
PLAIN_VOICE_MIN_AGE = int(os.getenv("PLAIN_VOICE_MIN_AGE", "40"))
# The slang register is retired (founder, 2026-12-04: "this whole thing of 'hit u later' is really
# embarrassing and not really working"). With this on, the plain-English mode above is the voice for
# EVERYONE: standard spelling and capitals, a few everyday abbreviations kept (idk, wbu, hbu, btw).
# Off = slang for the under-40s, as before. A hand-set users.plain_voice still wins either way.
STANDARD_VOICE_ENABLED = os.getenv("STANDARD_VOICE_ENABLED", "false").lower() == "true"
# "How you coach" (prompts/coaching.md), appended to the identity every surface loads: the plan fits
# the person, habits over a number, nobody "locks in", the scale lies daily, logging is the daily win,
# be straight, know what they have tried, a week is the unit. Taken from how one-on-one online coaches
# work (founder's notes, 2026-12-04). Off = the identity as it was, byte for byte.
COACHING_PRINCIPLES_ENABLED = os.getenv("COACHING_PRINCIPLES_ENABLED", "false").lower() == "true"
# The coach's core prompt rewritten for the new voice and stance (prompts/identity_v2.md): a coach, in
# standard English, with "how you coach" built in and no campus of its own; and voice.md with its quoted
# examples re-spelled (voice_v2.md, generated by scripts/respell_voice_prompt.py). Until this is on, the
# old identity teaches the slang register and a per-person block overrides it. Off = the old two files.
PROMPTS_V2_ENABLED = os.getenv("PROMPTS_V2_ENABLED", "false").lower() == "true"
# The read-back for moving or deleting a Google Calendar event says when other guests will be emailed about it
# (check 23, item 1). The guest count is kept by the sync either way; this gates only the sentence.
CALENDAR_GUESTS_NOTICE_ENABLED = os.getenv("CALENDAR_GUESTS_NOTICE_ENABLED", "false").lower() == "true"
# A wake time that varies ("7 or 3pm depending on how late I stayed up") is kept as a range, and the coach is
# given what it needs to reason about when to text (wake_varies.py; founder 2026-12-05). Off = nothing kept or shown.
WAKE_VARIES_ENABLED = os.getenv("WAKE_VARIES_ENABLED", "false").lower() == "true"
# Place facts out of the shared prompt (prompt_places.py, build plan step 1.4): everyone shares one tool-rules
# prompt that names no campus; someone at Berkeley also gets Berkeley's rules (dining menus, the gym line,
# study rooms) as their own block. Off = every surface gets the files it gets today.
PLACE_PROMPTS_ENABLED = os.getenv("PLACE_PROMPTS_ENABLED", "false").lower() == "true"
# The commitments ledger (commitments.py, build plan step 2.3): what they said they'd do and what the coach said
# it would come back to are rows; the coach sees the open ones and follows up when one comes due. Off = no tools,
# no context block, no sweep.
COMMITMENTS_ENABLED = os.getenv("COMMITMENTS_ENABLED", "false").lower() == "true"
# The look-back after a conversation goes quiet (lookback.py, build plan step 5.3): one cheap pass that keeps the
# commitments ledger true (open / close). It cannot send. Needs COMMITMENTS_ENABLED. Off = nothing runs.
LOOKBACK_ENABLED = os.getenv("LOOKBACK_ENABLED", "false").lower() == "true"
LOOKBACK_MODEL = os.getenv("LOOKBACK_MODEL", "")              # empty = MEMORY_EXTRACTOR_MODEL
LOOKBACK_SWEEP_MINUTES = int(os.getenv("LOOKBACK_SWEEP_MINUTES", "5"))
# Facts the coach worked out are unconfirmed until it has checked once (person_facts.py, build plan step 5.4).
# Off = the memory tool and the WHAT YOU REMEMBER block are exactly as before.
UNCONFIRMED_FACTS_ENABLED = os.getenv("UNCONFIRMED_FACTS_ENABLED", "false").lower() == "true"
# The capability index in the coach's context (capability_index.py, build plan steps 6.1 and 6.2): every
# capability by group, with this person's status where it is not "ready" (needs a connection, not ready yet,
# not available here). Off = no block; the table and its coverage test are always on.
CAPABILITY_INDEX_ENABLED = os.getenv("CAPABILITY_INDEX_ENABLED", "false").lower() == "true"
# The confirm gate reads what they actually replied (build plan step 6.3): confirmed=true is honoured only
# when their texts since the read-back read as a yes. Off = any later turn confirms, as before.
CONFIRM_READS_REPLY_ENABLED = os.getenv("CONFIRM_READS_REPLY_ENABLED", "false").lower() == "true"
# An explicit ask is already a yes (2026-12-16, user 51: "Delete it", 25s after the coach added an event, was
# refused for want of a yes after a read-back: 52s and five bubbles). On: delete_calendar_event skips the
# read-back when they asked for it gone in what they just sent AND it is either the coach's own event (one-off
# or repeating, no guests) or one of theirs that they NAMED, with exactly one match and nobody else on it.
# Guests, bulk deletes, their own repeating events and a bare "it" about their own event still wait for a yes.
# Off = every delete waits for a yes, as before.
DELETE_ON_ASK_ENABLED = os.getenv("DELETE_ON_ASK_ENABLED", "true").lower() == "true"
# What the school calendar says about this week, beside the day's events (school_week.py): reading week, finals,
# the break between terms. Founder's thread 2026-12-10: classes listed in a briefing during RRR week.
SCHOOL_WEEK_FACT_ENABLED = os.getenv("SCHOOL_WEEK_FACT_ENABLED", "false").lower() == "true"

# Term dates for schools other than Berkeley (school_calendar.py, build plan step 6.5): the coach looks them up
# once, the person confirms, they are stored and the goal date helper reads them. Off = no tool, nothing read.
# A standing reminder stops when the reason it was set is over (a school routine after the term), and they are
# told once (reminder_season.py). It comes back on the next term's first day, or when they ask.
REMINDER_SEASON_HOLD_ENABLED = os.getenv("REMINDER_SEASON_HOLD_ENABLED", "true").lower() == "true"
# A school's term dates read once on its own site and shared by its students (school_terms.py): a daily lookup of a
# few schools with none on file, read by goal_horizon._calendar after the place profile and their own confirmed dates.
SCHOOL_TERMS_ENABLED = os.getenv("SCHOOL_TERMS_ENABLED", "true").lower() == "true"
SCHOOL_CALENDAR_ENABLED = os.getenv("SCHOOL_CALENDAR_ENABLED", "false").lower() == "true"
REMEMBER_TOOL_ENABLED = os.getenv("REMEMBER_TOOL_ENABLED", "false").lower() == "true"
LOG_WORKOUT_TOOL_ENABLED = os.getenv("LOG_WORKOUT_TOOL_ENABLED", "false").lower() == "true"
MANAGE_LOG_TOOL_ENABLED = os.getenv("MANAGE_LOG_TOOL_ENABLED", "false").lower() == "true"
LOG_MEAL_TOOL_ENABLED = os.getenv("LOG_MEAL_TOOL_ENABLED", "false").lower() == "true"
# A logged description that names TWO amounts ('chimichurri ~1 cup used (~2 tbsp)', live 2026-10-28 user
# 51 → readback '1 cup', 150 cal) is flagged in the tool result so the readback says one.
LOG_MEAL_TWO_AMOUNTS_HINT_ENABLED = os.getenv("LOG_MEAL_TWO_AMOUNTS_HINT_ENABLED", "true").lower() == "true"
# A logged description that names a BRAND / chain / venue with published nutrition
# (named_brands.py) and arrived with no search this turn and no source in its text is
# flagged in the tool result: search the official numbers now and manage_log-edit the row
# (live 2026-11-20 user 51: "insomnia cc cookie" logged as a 370-cal estimate; posted 250).
# LOG_MEAL_BRAND_SOURCED / LOG_MEAL_BRAND_UNSOURCED log lines are the offered-vs-used count.
LOG_MEAL_BRAND_HINT_ENABLED = os.getenv("LOG_MEAL_BRAND_HINT_ENABLED", "true").lower() == "true"
GET_DINING_MENU_TOOL_ENABLED = os.getenv("GET_DINING_MENU_TOOL_ENABLED", "false").lower() == "true"
# web_search is Anthropic's SERVER-SIDE tool — runs inline, no client handler. Adds
# per-search billing on top of tokens.
WEB_SEARCH_TOOL_ENABLED = os.getenv("WEB_SEARCH_TOOL_ENABLED", "false").lower() == "true"
# The tool version. web_search_20260209 runs a code filter over the results first; at effort
# low the coach's filter code read the results as dicts (they arrive as a JSON string), crashed
# (return_code=1), and the retry spent the second of WEB_SEARCH_MAX_USES — "my search didn't
# come back with anything" to a plain ask for clips (live 2026-10-28, user 77; reproduced from
# the prod container). web_search_20250305 hands the results straight to the model: no filter
# step to break, more input tokens per search (searches are rare). Env-set back to 20260209.
WEB_SEARCH_TOOL_TYPE = os.getenv("WEB_SEARCH_TOOL_TYPE", "web_search_20250305")
# Cap per REPLY (founder, 2026-09-11): a friend checks one thing, maybe two — a
# search-every-turn coach feels slow (each search adds seconds). The WEB_SEARCH_QUERY
# log line (agent_tools.log_web_search_queries) is how we see what it reaches for.
WEB_SEARCH_MAX_USES = 2
# Hosts the web_search tool must never return (SEO-spam / content-farm / hijacked
# proxy mirrors). The general fix for source quality is the voice.md rule (trust the
# OFFICIAL source); this hard-blocks the specific offenders. The two proxy hosts fed a
# WRONG "RSF closes at 8pm" on 2026-09-18. Extend via env (comma-separated) without a
# code change. Base list = known content-farm patterns + those two offenders.
WEB_SEARCH_BLOCKED_DOMAINS = [d for d in ([
    "phplive-aws.uccs.edu",       # "CodeForge Hub" spam mirror (wrong RSF hours)
    "sbc-hc-proxy.stanford.edu",  # proxy gateway serving the same spam
] + [x.strip() for x in os.getenv("WEB_SEARCH_BLOCKED_DOMAINS_EXTRA", "").split(",")]) if d]
# fetch_page — READ one public web page as text (webfetch.py). web_search can only FIND
# pages; this is how the coach reads a course site / syllabus / hours page / a link the
# user texted. Client-side tool, no per-call vendor fee. Public http(s) only with an SSRF
# guard (private/loopback hosts refused, redirects re-checked), the web_search denylist
# applies, bounded by timeout + byte cap + char cap (honest "[truncated]" marker). The
# per-turn cap keeps a reply from turning into a crawl.
FETCH_PAGE_TOOL_ENABLED = os.getenv("FETCH_PAGE_TOOL_ENABLED", "false").lower() == "true"
FETCH_PAGE_TIMEOUT_S = float(os.getenv("FETCH_PAGE_TIMEOUT_S", "8"))
FETCH_PAGE_MAX_BYTES = int(os.getenv("FETCH_PAGE_MAX_BYTES", str(2_000_000)))
FETCH_PAGE_MAX_CHARS = int(os.getenv("FETCH_PAGE_MAX_CHARS", "12000"))
FETCH_PAGE_MAX_REDIRECTS = int(os.getenv("FETCH_PAGE_MAX_REDIRECTS", "5"))
FETCH_PAGE_CACHE_TTL_S = int(os.getenv("FETCH_PAGE_CACHE_TTL_S", "600"))     # 10 min per-process cache
FETCH_PAGE_MAX_PER_TURN = int(os.getenv("FETCH_PAGE_MAX_PER_TURN", "3"))
# fetch_page media: the page the coach needs is often a PICTURE or a PDF, not text — a
# house menu posted as a PNG (Grizzly Chefs, 2026-11-02), a flyer, a schedule screenshot,
# a syllabus PDF. With this on, an image / PDF url comes back to the model as an image /
# document block it can actually look at, and an HTML page lists the content images and
# PDF links it carries so the coach can open the right one. Bounded: download caps, a
# long-edge downscale (token cost), a send-size cap, a short list. Off = the old text-only
# behaviour (images and PDFs refused with a plain reason).
FETCH_PAGE_MEDIA_ENABLED = os.getenv("FETCH_PAGE_MEDIA_ENABLED", "true").lower() == "true"
FETCH_PAGE_IMAGE_MAX_BYTES = int(os.getenv("FETCH_PAGE_IMAGE_MAX_BYTES", str(15_000_000)))     # download cap
FETCH_PAGE_IMAGE_MAX_EDGE = int(os.getenv("FETCH_PAGE_IMAGE_MAX_EDGE", "1568"))                # px, long edge
FETCH_PAGE_IMAGE_MAX_SEND_BYTES = int(os.getenv("FETCH_PAGE_IMAGE_MAX_SEND_BYTES", str(3_500_000)))
FETCH_PAGE_PDF_MAX_BYTES = int(os.getenv("FETCH_PAGE_PDF_MAX_BYTES", str(10_000_000)))
FETCH_PAGE_MAX_MEDIA_LISTED = int(os.getenv("FETCH_PAGE_MAX_MEDIA_LISTED", "8"))               # images + pdf links on a page
# send_image — the coach puts a PICTURE from a public url in the thread (outbound_images.py):
# the house menu PNG it just read, a flyer, a map, a posted schedule. Same fetch envelope
# as reading; iMessage attachment / SMS MMS; per-turn cap + repeat guard; a refused
# attachment degrades to the link as text, never to a claim.
SEND_IMAGE_TOOL_ENABLED = os.getenv("SEND_IMAGE_TOOL_ENABLED", "false").lower() == "true"
SEND_IMAGE_MAX_PER_TURN = int(os.getenv("SEND_IMAGE_MAX_PER_TURN", "2"))
SEND_IMAGE_REPEAT_MIN = int(os.getenv("SEND_IMAGE_REPEAT_MIN", "30"))
# send_poll — inbound kinds steps 7+8 (2026-11-14): the coach puts an iMessage poll (iOS 26) in
# the thread via the sidecar's /poll (polls.py); SMS users get the same ask as a numbered list.
# Logistics / self-report only (imessage_guide.py: "you prescribe; you don't poll"), never mid-setup. The
# gate keys on the QUESTION, not on "a poll exists" (founder 2026-11-14: an unanswered poll must
# not block unrelated ones): a poll carries a free-form `topic` (defaults to its title); the same
# topic still open → blocked; POLL_MAX_OUTSTANDING unanswered polls → ask in words; every poll
# ages out after POLL_LIFETIME_HOURS. A vote comes back through /internal/inbound as text naming
# the pick + a `poll` field (sidecar INBOUND_EXTRA_KINDS=poll_option). Off by default.
SEND_POLL_TOOL_ENABLED = os.getenv("SEND_POLL_TOOL_ENABLED", "false").lower() == "true"
# Staged rollout (founder 2026-11-14: "turn it on only for me and see how the coach handles it"):
# when set, the coach gets send_poll ONLY for these user ids; empty = everyone the flag covers.
SEND_POLL_USER_IDS = frozenset(
    int(x) for x in os.getenv("SEND_POLL_USER_IDS", "").replace(" ", "").split(",") if x.isdigit())
POLL_LIFETIME_HOURS = int(os.getenv("POLL_LIFETIME_HOURS", "4"))
POLL_MAX_OUTSTANDING = int(os.getenv("POLL_MAX_OUTSTANDING", "2"))
POLL_MAX_OPTIONS = int(os.getenv("POLL_MAX_OPTIONS", "4"))
# Before polls open to everyone (2026-11-26, from the 11-14→11-26 read: 6 polls, 6 taps, one user):
# - A phone below iOS 26 can't show a poll and nothing tells us a recipient's iOS version, so a
#   run of real polls with no tap — POLL_UNTAPPED_STREAK different questions, or twice that many
#   polls of any question (2026-12-01: one recurring question is one signal) — stops polls for
#   that person for POLL_UNTAPPED_RETRY_DAYS (polls.untapped_streak; 0 turns the check off).
# - HEARTBEAT_POLL_NUDGE_ENABLED: a heartbeat send_text that is one lone short question
#   (<= POLL_NUDGE_MAX_WORDS words; with a "?" or, since 2026-12-01, opening like one) goes back to the model ONCE — "lab get in?" went out in words
#   on 11-25, after did-you checks became polls in the prompt. The model re-decides: send_poll, or
#   the same send_text again when it isn't a pick.
# - REMINDER_POLL_ENABLED: a reminder whose line IS a yes/no or pick question goes out as a poll
#   (user 42: "got time for internship or research apps rn?" x3, the reminder path had no poll).
# All three only bite for users send_poll already covers (SEND_POLL_TOOL_ENABLED / _USER_IDS).
# Polls where they fit (founder, 2026-12-07). Three weeks of production: 30 polls, 17 tapped, usually within
# minutes; 19 coach-started questions in words, 6 answered. After the 12-05 ship no poll went out at all.
#  - a follow-up on something concrete they had on ("How'd the deliverable go?") is a pick, not an open question
#  - the setup menu (calendar / course site / water reminders) goes out as a poll on iMessage
#  - a run of untapped polls silences polls for POLL_UNTAPPED_RETRY_DAYS_FIT days, not 14
# Off = as before.
POLLS_WHERE_THEY_FIT_ENABLED = os.getenv("POLLS_WHERE_THEY_FIT_ENABLED", "false").lower() == "true"
POLL_UNTAPPED_RETRY_DAYS_FIT = float(os.getenv("POLL_UNTAPPED_RETRY_DAYS_FIT", "5"))
POLL_UNTAPPED_STREAK = int(os.getenv("POLL_UNTAPPED_STREAK", "3"))
POLL_UNTAPPED_RETRY_DAYS = float(os.getenv("POLL_UNTAPPED_RETRY_DAYS", "14"))
POLL_NUDGE_MAX_WORDS = int(os.getenv("POLL_NUDGE_MAX_WORDS", "12"))
HEARTBEAT_POLL_NUDGE_ENABLED = os.getenv("HEARTBEAT_POLL_NUDGE_ENABLED", "true").lower() == "true"
REMINDER_POLL_ENABLED = os.getenv("REMINDER_POLL_ENABLED", "true").lower() == "true"
# read_image: send inbound MMS to the model's vision so IT routes food/calendar/
# whiteboard/other in-call (no pre-classifier). Non-food schema is PROVISIONAL until
# real screenshots refine it (see voice.md).
READ_IMAGE_ENABLED = os.getenv("READ_IMAGE_ENABLED", "false").lower() == "true"
# Macro-accuracy Phase A — portion sizing via in-frame reference objects + reading
# visible labels. A SEPARATE system block injected only on reactive image turns:
# voice.md is the heartbeat's shared cached prefix and stays untouched (see
# rewrite/macro-accuracy/INVESTIGATION.md §1.3).
MEAL_ESTIMATION_PROMPT_ENABLED = os.getenv("MEAL_ESTIMATION_PROMPT_ENABLED", "false").lower() == "true"
# Macro-accuracy Phase B — match_meal_history tool: a repeat meal uses the user's OWN
# logged macros (their portions, their prep) as the prior instead of a generic guess.
# Deterministic matcher in meal_history.py; the model judges fit and says "using your
# usual" only when true.
MEAL_HISTORY_TOOL_ENABLED = os.getenv("MEAL_HISTORY_TOOL_ENABLED", "false").lower() == "true"
# Macro-accuracy Phase C — match_dining_item tool: campus food is LOOKED UP in the
# scraped dining menu (estimation direction), not eyeballed. get_dining_menu stays the
# recommendation direction.
DINING_MATCH_TOOL_ENABLED = os.getenv("DINING_MATCH_TOOL_ENABLED", "false").lower() == "true"
# Dining-photo refine: when a user NAMES a scraped dining hall AND logs food (esp. a
# plate PHOTO), the model eyeballs the items and — the 2026-09-28 live nit — often does
# NOT look them up against that hall's scraped menu (mexican rice logged 210 cal vs the
# menu's 120). After log_meal writes the eyeballed rows, this runs a PRECISION-FIRST
# menu-match pass (dining_scraper.confident_menu_match) and replaces macros/label ONLY on
# an unmistakable match; a weak/ambiguous match keeps the eyeball. Fails open: no hall
# named / no menu data / no confident match → today's eyeball behavior unchanged.
DINING_PHOTO_REFINE_ENABLED = os.getenv("DINING_PHOTO_REFINE_ENABLED", "true").lower() == "true"
# Macro-accuracy Phase D — usda_food_lookup tool: per-100g reference macros for
# identifiable-but-generic foods (USDA FoodData Central; free data.gov key). Empty key
# means the tool answers "not configured" and the coach estimates normally — fails safe
# even if the flag is on. ~1.0s measured latency (see rewrite/macro-accuracy §4).
USDA_LOOKUP_TOOL_ENABLED = os.getenv("USDA_LOOKUP_TOOL_ENABLED", "false").lower() == "true"
USDA_API_KEY = os.getenv("USDA_API_KEY", "")
USDA_TIMEOUT_S = 5
# Macro-accuracy Phase E — the escalation-routing prompt (label → history → dining →
# USDA → web → ask, by type-of-uncertainty; confidence is communication, not control).
# Rides EVERY reactive turn as a second CACHED stable system block (meals are mostly
# text; no pre-classifier exists on purpose). Heartbeat surface untouched.
MEAL_ROUTING_PROMPT_ENABLED = os.getenv("MEAL_ROUTING_PROMPT_ENABLED", "false").lower() == "true"
# log_event: the agent's write path for DATED, day-scoped calendar items (a
# calendar screenshot, "lab till 2 today"). These are Events — dated, auto-expiring,
# local-day windowed — NOT semantic memory facts. Without this the model had no way
# to persist schedule items; they fell to legacy extraction into the `schedule`
# memory category and got evicted by the per-category soft cap (burn-in finding).
LOG_EVENT_TOOL_ENABLED = os.getenv("LOG_EVENT_TOOL_ENABLED", "false").lower() == "true"
# lookup_events: query the FULL synced Event table (bcourses/gcal/log_event) by keyword +
# date-range, so "when is HW4 due" / "what's due in October" works past the 7-day UPCOMING
# context window (a due date weeks out is synced but not in the prompt). Read-only.
LOOKUP_EVENTS_TOOL_ENABLED = os.getenv("LOOKUP_EVENTS_TOOL_ENABLED", "true").lower() == "true"
LOOKUP_EVENTS_MAX_DAYS = int(os.getenv("LOOKUP_EVENTS_MAX_DAYS", "120"))
# schedule_rundown: a DETERMINISTIC, complete, day-grouped rundown for range questions
# ("what's my week", "rest of the week", "what's due"). Completeness — especially
# deadlines — is computed in code and relayed as finished text, so the model can't
# truncate the week and drop a Friday deadline (live 2026-09-28, user 31). Read-only.
SCHEDULE_RUNDOWN_ENABLED = os.getenv("SCHEDULE_RUNDOWN_ENABLED", "true").lower() == "true"
# When the inbound IS a schedule question ("what's my week", "rest of the week", "what do i
# have friday", "what's due"), the rundown is built in code BEFORE the model turn and rides
# the context — the answer's completeness no longer depends on the model remembering to
# call schedule_rundown. Live 2026-10-06 05:44 (user 48): "Send me my week" → only the two
# deadlines, while the events table held 10 classes/meetings that week.
WEEK_ASK_RUNDOWN_IN_CONTEXT_ENABLED = os.getenv("WEEK_ASK_RUNDOWN_IN_CONTEXT_ENABLED", "true").lower() == "true"
# WHICH CLASS?: an academic task mentioned WITHOUT a course ("readings for the weekly warmup
# quiz") gets a context block with this week's classes and the code's own match when they
# pointed at one ("discussion today" → the one discussion on today's calendar). Live
# 2026-10-08 (user 48): the warmup-quiz readings were pinned to the CS70 Friday quiz; they
# were for the Data C104 discussion that was on the calendar at 12:30 the same day.
ACADEMIC_COURSE_MATCH_ENABLED = os.getenv("ACADEMIC_COURSE_MATCH_ENABLED", "true").lower() == "true"
# DELIVERABLE CAPTURE: a deliverable they name ("finish project 2b for 61c", "pset due
# friday", "haven't started the essay") that matches nothing on their calendar gets a
# context block telling the coach to log_event it (or ask the due date), and ONE forced
# follow-up if the reply skips the write when they said WHEN. Live 2026-10-09 (user 48):
# "finish project 2b for 61c" at 2pm vanished; at 5:49pm the coach said "nothing left
# today tho right?" — "I literally told you earlier".
DELIVERABLE_CAPTURE_ENABLED = os.getenv("DELIVERABLE_CAPTURE_ENABLED", "true").lower() == "true"
DELIVERABLE_CAPTURE_NUDGE_ENABLED = os.getenv("DELIVERABLE_CAPTURE_NUDGE_ENABLED", "true").lower() == "true"
SCHEDULE_RUNDOWN_DEFAULT_DAYS = int(os.getenv("SCHEDULE_RUNDOWN_DEFAULT_DAYS", "7"))
# Message-length guard for very large calendars: cap the *routine one-off* events listed
# per rundown. Deadlines and recurring-class summaries are NEVER capped by this.
SCHEDULE_RUNDOWN_MAX_EVENTS = int(os.getenv("SCHEDULE_RUNDOWN_MAX_EVENTS", "40"))
# Reminders (reminders.py): set_reminder/cancel_reminder tools, onboarding capture, and the
# 60s firing sweep. Ships ON (founder rule: capabilities ship on + budgeted + instrumented);
# one flag covers all three so a revert is one var.
REMINDERS_ENABLED = os.getenv("REMINDERS_ENABLED", "true").lower() == "true"
# The coach is told what the program's gym ping is (a text; the card goes when they say they are going), so it
# does not promise a workout at a time. On by default: it is a fact about what the code does.
GYM_PING_FACT_ENABLED = os.getenv("GYM_PING_FACT_ENABLED", "true").lower() == "true"
# update_reminder: rewrite what a reminder SAYS, keeping its schedule — a swapped move or a changed dose
# reaches the standing reminder in the same turn (live 2026-10-28, user 77: the coach swapped "lean back
# over chair" and both daily posture reminders kept prescribing it).
UPDATE_REMINDER_TOOL_ENABLED = os.getenv("UPDATE_REMINDER_TOOL_ENABLED", "true").lower() == "true"
# A fired one-off gym reminder with no session started within N hours re-arms once for
# tomorrow (source='rearm'), so "go tomorrow" is a row, not a sentence (live 2026-10-17, u40).
REMINDER_GYM_REARM_ENABLED = os.getenv("REMINDER_GYM_REARM_ENABLED", "true").lower() == "true"
REMINDER_GYM_REARM_AFTER_H = float(os.getenv("REMINDER_GYM_REARM_AFTER_H", "3"))
# Standing reminders (weekly / interval water / program) never pause on silence — the person may be
# using the pings without replying (founder 2026-11-04). Past REMINDER_MAX_QUIET_DAYS of silence ONE
# occurrence becomes an ask ("still want the water pings? 👍 and they stay, say stop…"), repeated
# only after REMINDER_QUIET_CHECKIN_EVERY_DAYS more silent days; a 'stop' goes through the coach.
# 3 days since 2026-12-12 (founder: "5 days is too long, make it 3 days"); it was 5.
REMINDER_MAX_QUIET_DAYS = float(os.getenv("REMINDER_MAX_QUIET_DAYS", "3"))
REMINDER_QUIET_CHECKIN_ENABLED = os.getenv("REMINDER_QUIET_CHECKIN_ENABLED", "true").lower() == "true"
# The coach writes each reminder with their day in front of it (reminders._day_context): what they said and logged
# today. It can name what they told it ("eat the pork and beans you packed") and skip ONE occurrence of a repeating
# reminder that is plainly moot today. One-offs always go. Production 2026-12-09 (user 110): "Lunch time: eggs or
# chicken, broccoli, rice or potato" right after she had told the coach the food she packed for the day.
REMINDER_SEES_THE_DAY_ENABLED = os.getenv("REMINDER_SEES_THE_DAY_ENABLED", "false").lower() == "true"
REMINDER_QUIET_CHECKIN_EVERY_DAYS = float(os.getenv("REMINDER_QUIET_CHECKIN_EVERY_DAYS", "14"))
# A reminder can follow something they do instead of a clock time (reminders.follow_logged). Production 2026-12-27
# (user 110): "would you mind remind me of that intuitive eating after dessert of a meal". The only tool took a clock
# time, so the coach guessed 1:30pm and 7:45pm every day, next to her 12:00 lunch and 7:00pm dinner reminders: five a
# day. With this, set_reminder takes `after` (a meal or a workout, a delay, the time of day from which one counts) and
# `time` becomes the time it goes on a day nothing is logged. The 60s sweep moves that day's one to the delay after
# the meal or workout is logged. Off: the tool has no `after`, and a row that has one goes at its clock time.
REMINDER_FOLLOWS_ENABLED = os.getenv("REMINDER_FOLLOWS_ENABLED", "true").lower() == "true"   # on for everyone since 2026-12-28 (trial.ON_FOR_EVERYONE)
REMINDER_FOLLOW_DEFAULT_DELAY_MIN = int(os.getenv("REMINDER_FOLLOW_DEFAULT_DELAY_MIN", "30"))
# With no `from` given: a meal or workout logged within this long before the fallback time is the one it follows.
REMINDER_FOLLOW_WINDOW_MIN = int(os.getenv("REMINDER_FOLLOW_WINDOW_MIN", "180"))
# On a reply turn the coach is told which reminder is due within this many minutes, so it can say it in the reply
# and drop that one occurrence instead of a second text landing a few minutes later. Part of the build above.
REMINDER_IN_REPLY_MIN = int(os.getenv("REMINDER_IN_REPLY_MIN", "20"))
# One text per moment (reminders._companions): reminders for one person due within REMINDERS_ONE_TEXT_WINDOW_MIN of
# each other go out as one text, written once from all of them, at the time of the first. And when the coach sets a
# reminder within REMINDER_NEAR_MIN of one they already have, the tool result says which, when, and how many a day
# that makes, so it can put the line on that one instead. Water rhythms and the program's gym ping are never folded
# into another text. Off: every reminder goes alone, as before.
REMINDERS_ONE_TEXT_ENABLED = os.getenv("REMINDERS_ONE_TEXT_ENABLED", "true").lower() == "true"   # on for everyone since 2026-12-28 (trial.ON_FOR_EVERYONE)
REMINDERS_ONE_TEXT_WINDOW_MIN = int(os.getenv("REMINDERS_ONE_TEXT_WINDOW_MIN", "45"))
REMINDER_NEAR_MIN = int(os.getenv("REMINDER_NEAR_MIN", "120"))
# First text back after a long gap is a door, not an ack (founder 2026-11-04; live u33: 26 days
# dark, 👍 to the water-ping check-in, coach answered with a bare tapback). When the latest inbound
# is the first in REENGAGE_REPLY_GAP_DAYS+ days the reply context carries a cue: react AND one
# bubble of concrete offers ("ok they stay. how u been? meals from today to log? study room link?
# i got you") — never the training gap, never a second nudge.
REENGAGE_REPLY_ENABLED = os.getenv("REENGAGE_REPLY_ENABLED", "true").lower() == "true"
REENGAGE_REPLY_GAP_DAYS = float(os.getenv("REENGAGE_REPLY_GAP_DAYS", "7"))
# The heartbeat reads the same return for this many hours: a coach text since the return = the open
# thread, don't stack on it ("u eat yet today" 44 min after u33's 👍); only a tapback back = this
# tick sends the one offers bubble.
REENGAGE_HEARTBEAT_HOLD_HOURS = float(os.getenv("REENGAGE_HEARTBEAT_HOLD_HOURS", "18"))
# The program's 'gym' ping still goes out inside a saved class / work block (founder 2026-11-04:
# "even in class it's nice to get reminders") — phrased as a heads-up for after, never a nag.
PROGRAM_REMINDER_CLASS_NOTE_ENABLED = os.getenv("PROGRAM_REMINDER_CLASS_NOTE_ENABLED", "true").lower() == "true"
# log_event repeat_days: how many weeks of dated rows a weekly block writes (default / cap).
LOG_EVENT_REPEAT_WEEKS_DEFAULT = int(os.getenv("LOG_EVENT_REPEAT_WEEKS_DEFAULT", "8"))
LOG_EVENT_REPEAT_WEEKS_MAX = int(os.getenv("LOG_EVENT_REPEAT_WEEKS_MAX", "16"))
# A session they only SAID ("hitting the gym now, just doing upper", card declined, no sets) is
# written as a completed workouts row once it has clearly happened (at_gym state older than
# SETTLE_MIN, no row and no card session that local day) — the briefings count from that table.
# Live 2026-10-30 (user 51): Friday's upper never logged → "pull's been 8 days" on Monday.
SAID_SESSION_SETTLE_ENABLED = os.getenv("SAID_SESSION_SETTLE_ENABLED", "true").lower() == "true"
SAID_SESSION_SETTLE_MIN = int(os.getenv("SAID_SESSION_SETTLE_MIN", "90"))
SAID_SESSION_SWEEP_MINUTES = int(os.getenv("SAID_SESSION_SWEEP_MINUTES", "15"))
# What they said is READ before it becomes a session (workouts/said_sessions.read_said, one small-model call per
# candidate, in the sweep and never on the reply path). The texts that reach the sweep were picked by keywords, and
# of the 13 rows it had written by 2026-12-26 ten were not sessions: "Why squat racks", "Probably wont be working out
# today", "i am looking around for a gym", a poll answer of "I'll run". Off = every candidate is written, as before.
SAID_SESSION_READ_ENABLED = os.getenv("SAID_SESSION_READ_ENABLED", "true").lower() == "true"
SAID_SESSION_READ_MODEL = os.getenv("SAID_SESSION_READ_MODEL", "claude-haiku-5-5")
# Logger bridge (rewrite/logger-bridge): a user still logging food in another app.
# Gates the OTHER FOOD LOGGER context block, the diary-screenshot rules, parity
# lines and nightly graduation. Live 2026-09-19: user 32's MyNetDiary screenshot
# was double-logged beside its photo estimate. Off until flipped for the founder.
FOOD_LOGGER_BRIDGE_ENABLED = os.getenv("FOOD_LOGGER_BRIDGE_ENABLED", "false").lower() == "true"
SET_FOOD_LOGGER_TOOL_ENABLED = os.getenv("SET_FOOD_LOGGER_TOOL_ENABLED", "false").lower() == "true"
# Targets that fit the person (founder, 2026-12-07, from two new sign-ups whose first number ran high):
#  - sex not given: the formulas are averaged instead of using the male one; the coach says once why it matters
#    for the number and, if they still would rather not say, tells them the number sits between the two
#  - "most days" / "depends on the day" is not seven training days: four are assumed, said out loud, and asked about
#  - on a cut, the first calorie number starts at what they say they eat now when that sits between a safe floor
#    and the formula's number
#  - a protein target they ask for is bounded by their size and goal, not by 15% of the computed number, and the
#    two-week review offers once to raise their pick when they are already eating more
# Off = everything as before.
TARGETS_FIT_PERSON_ENABLED = os.getenv("TARGETS_FIT_PERSON_ENABLED", "false").lower() == "true"
# Bounded target override on the coach loop (set_targets: ±15% of computed). Defaults ON —
# the same rule runs deterministically in onboarding; this just extends it past day one.
SET_TARGETS_TOOL_ENABLED = os.getenv("SET_TARGETS_TOOL_ENABLED", "true").lower() == "true"
# Post-onboarding rundown: a second bubble after the kickoff, written from
# capabilities.py for THIS user (top 3 + their obstacle). Never a feature list.
ONBOARDING_RUNDOWN_ENABLED = os.getenv("ONBOARDING_RUNDOWN_ENABLED", "true").lower() == "true"
ONBOARDING_RUNDOWN_DELAY_S = float(os.getenv("ONBOARDING_RUNDOWN_DELAY_S", "4"))
# The completion sequence, shortened (founder, 2026-10-10 after his from-zero run: seven
# bubbles / 2064 chars in 53s at 2:34am — "wayyyy too long and tedious"; the tiered rundown
# was 61% of it and repeats what the setup steps are about to show one at a time).
#   ONBOARDING_RUNDOWN_STYLE — "short": ONE bubble, the three things that matter (food, the
#   card, the connects) + the obstacle line; everything else is revealed in the moment via
#   the registry's reveal_when. "tiered": the 2026-10-09 numbered two-bubble version.
#   ONBOARDING_SUMMARY_ONE_BUBBLE — the summary and the numbers in ONE bubble (+ the link).
ONBOARDING_RUNDOWN_STYLE = os.getenv("ONBOARDING_RUNDOWN_STYLE", "short").strip().lower()
ONBOARDING_SUMMARY_ONE_BUBBLE = os.getenv("ONBOARDING_SUMMARY_ONE_BUBBLE", "true").lower() == "true"
# Adaptive targets (adaptive_targets.py): log_weight tool + daily cycle sweep.
LOG_WEIGHT_TOOL_ENABLED = os.getenv("LOG_WEIGHT_TOOL_ENABLED", "true").lower() == "true"
# Lets the coach shift a user's nutrition-day rollover hour when they explicitly ask
# (default day stays midnight for everyone). On — it only acts on an explicit request.
SET_DAY_RESET_TOOL_ENABLED = os.getenv("SET_DAY_RESET_TOOL_ENABLED", "true").lower() == "true"
# Auto day boundary (timefmt.auto_day_reset_hour): a user whose profile bedtime is AFTER
# midnight (sleep_time 03:00) gets their nutrition day rolling one hour past it (4am)
# without asking — a 12:10am meal counts for the evening it belongs to. Evening bedtimes
# keep the standard midnight day; an explicit set_day_reset always wins. Live 2026-10-06
# (user 48): "980 for the day" at 12:22am → "no add it to yesterday".
NUTRITION_DAY_AUTO_RESET_ENABLED = os.getenv("NUTRITION_DAY_AUTO_RESET_ENABLED", "true").lower() == "true"
# save_menu: persist a menu / meal-plan / list of options a user sends "so you can log
# accurately later" (a dining-hall, frat-house, or meal-prep menu) into a per-user
# saved_menus JSON, surfaced every turn so "I ate the Wednesday burrito" logs from the
# saved macros instead of being read once and lost. TTL-aged (menus go stale), capped.
SAVE_MENU_TOOL_ENABLED = os.getenv("SAVE_MENU_TOOL_ENABLED", "true").lower() == "true"
SAVED_MENU_TTL_DAYS = int(os.getenv("SAVED_MENU_TTL_DAYS", "14"))
SAVED_MENU_MAX = int(os.getenv("SAVED_MENU_MAX", "5"))            # most-recent N kept
SAVED_MENU_MAX_ITEMS = int(os.getenv("SAVED_MENU_MAX_ITEMS", "40"))
# A menu the COACH found (a public page / picture, source_url set) is saved only after the
# user confirms it's theirs — the same code-enforced confirm gate the calendar writes use
# (live 2026-11-02, user 77: the public Grizzly Chefs page shows lunch + dinner; his house
# gets breakfast + dinner — an unconfirmed save would have been wrong food with confidence).
# A menu THEY sent still saves on the spot.
SAVE_MENU_CONFIRM_WEB_ENABLED = os.getenv("SAVE_MENU_CONFIRM_WEB_ENABLED", "true").lower() == "true"
# Weather (open-meteo — FREE, NO API KEY): a concise weather line in the morning brief
# plus a reactive get_weather answer + a correctable set_weather_location. Location
# resolves per-user (weather_lat/lng/place) else the Berkeley default. Short HTTP timeout,
# per-process TTL cache, fail-open (no line / honest "can't pull it" when the API is down).
WEATHER_ENABLED = os.getenv("WEATHER_ENABLED", "true").lower() == "true"
WEATHER_TIMEOUT_S = float(os.getenv("WEATHER_TIMEOUT_S", "4"))

# Exercise demo video library (exercise_demos.py). One-time per-movement form link the
# coach can drop inline when programming / discussing an exercise the user hasn't been
# shown yet; marked seen (users.seen_exercise_demos) so it never repeats. Default ON;
# set EXERCISE_DEMOS_ENABLED=false to disable (context injection goes inert, fail-open).
EXERCISE_DEMOS_ENABLED = os.getenv("EXERCISE_DEMOS_ENABLED", "true").lower() == "true"
# The first fire of a reminder that names library movements ("posture break: chin tucks x10, doorway
# chest stretch…") carries the verified how-to clips as a second bubble, once (live 2026-10-27, user 77).
REMINDER_DEMO_LINKS_ENABLED = os.getenv("REMINDER_DEMO_LINKS_ENABLED", "true").lower() == "true"
# An explicit ask for a video ("reference vids pls") puts the library clips for the moves named in
# the ask or the coach's last texts into context, sent as-is (live 2026-10-28, user 77: wall angels
# was in the library; the coach searched, the search broke, he got nothing).
DEMO_ASK_CONTEXT_ENABLED = os.getenv("DEMO_ASK_CONTEXT_ENABLED", "true").lower() == "true"
WEATHER_CACHE_TTL_S = int(os.getenv("WEATHER_CACHE_TTL_S", "900"))   # 15 min per-process cache
WEATHER_DEFAULT_LAT = float(os.getenv("WEATHER_DEFAULT_LAT", "37.8715"))    # Berkeley
WEATHER_DEFAULT_LNG = float(os.getenv("WEATHER_DEFAULT_LNG", "-122.2730"))
WEATHER_DEFAULT_PLACE = os.getenv("WEATHER_DEFAULT_PLACE", "Berkeley")
ADAPTIVE_TARGETS_ENABLED = os.getenv("ADAPTIVE_TARGETS_ENABLED", "true").lower() == "true"
# Workout logger card (workouts/): the coach tool that sends today's session.
START_WORKOUT_TOOL_ENABLED = os.getenv("START_WORKOUT_TOOL_ENABLED", "true").lower() == "true"
# A text log within this many minutes of closing a card lands in THAT session (0 = off).
WORKOUT_STRAGGLER_WINDOW_MIN = int(os.getenv("WORKOUT_STRAGGLER_WINDOW_MIN", "20"))
# One code line after the summary on a user's first-ever completed session.
FIRST_WORKOUT_LINE_ENABLED = os.getenv("FIRST_WORKOUT_LINE_ENABLED", "true").lower() == "true"
# The code-built, tailored program (workouts/program.py): split by days+level, weekdays, times,
# machine/bodyweight variants, cardio finisher, rationale — stored on users.program and mirrored
# into current_split / confirmed_training_days / workout_times.
PROGRAM_BUILDER_ENABLED = os.getenv("PROGRAM_BUILDER_ENABLED", "true").lower() == "true"
# The brief at onboarding completion (3 bubbles ending on "those days work?"), its code-handled answer,
# and the standing gym reminder on the program's days once they confirm.
PROGRAM_BRIEF_ENABLED = os.getenv("PROGRAM_BRIEF_ENABLED", "true").lower() == "true"
PROGRAM_REMINDER_ENABLED = os.getenv("PROGRAM_REMINDER_ENABLED", "true").lower() == "true"
# The coach's reasoning around a session (workouts/review.py, prompts/training_knowledge.md):
# a model-written review after the code summary (next targets bounded + stored) and a
# model-written plan with the card (replaces the generic intro). Founder 2026-10-18.
SESSION_REVIEW_ENABLED = os.getenv("SESSION_REVIEW_ENABLED", "true").lower() == "true"
PRE_SESSION_PLAN_ENABLED = os.getenv("PRE_SESSION_PLAN_ENABLED", "true").lower() == "true"
# Workout-session lifecycle (the gym deadlock fix, 2026-09-27): reset_workout_session — an
# on-demand tool that CLEARS the user's active session so a fresh card can go out (finalizes
# it if sets are logged so work is never lost, else abandons it). Also lets start_workout_session
# REPLACE an active-but-empty session instead of dead-ending on the open-session guard.
RESET_SESSION_TOOL_ENABLED = os.getenv("RESET_SESSION_TOOL_ENABLED", "true").lower() == "true"
# swap_card_exercise: swap ONE lift on the open card in place (done sets kept) — the card's own swap.
# Live 2026-10-28 (user 77): "Can u swap it for me" → the coach finalized the card (a 3-set summary
# went out) and built new ones, twice, because nothing else could change a lift.
SWAP_CARD_EXERCISE_TOOL_ENABLED = os.getenv("SWAP_CARD_EXERCISE_TOOL_ENABLED", "true").lower() == "true"
# fix_exercise_match: the coach fixes which exercise a name is, for one person (link to a built-in lift, unlink,
# rename, merge), and code moves their history with it (workouts/exercise_links.py, 2026-12-30). Code links a name to
# a built-in lift only when it is exactly that lift; this is the coach's word where that is wrong for someone. A
# change to the tools sent: it ships in the daily batch.
FIX_EXERCISE_MATCH_TOOL_ENABLED = os.getenv("FIX_EXERCISE_MATCH_TOOL_ENABLED", "true").lower() == "true"
# The workout summary as a picture card on iMessage and a cleaner text on SMS (workouts/summary_card.py; founder
# 2026-12-09). Off: the plain "Lower · wed · 38 min / Squat — 35×12 · …" text, as before.
WORKOUT_SUMMARY_CARD_ENABLED = os.getenv("WORKOUT_SUMMARY_CARD_ENABLED", "false").lower() == "true"
# Active-session visibility in the loop context: inject the in-progress session's REAL
# template_key + start + logged-set count so the coach stops confabulating the day (it called
# a pull session "push"). Inert with no open session.
ACTIVE_SESSION_CONTEXT_ENABLED = os.getenv("ACTIVE_SESSION_CONTEXT_ENABLED", "true").lower() == "true"
# Card web-link fallback: some users don't want the Spectrum iMessage extension (needed to
# tap sets in-thread). When a user prefers it, send the card as a plain browser link (the
# card_page web app works extension-free) instead of the Photon extension card. set_card_delivery
# flips users.prefers_card_link; send_workout_card honors it.
CARD_LINK_FALLBACK_ENABLED = os.getenv("CARD_LINK_FALLBACK_ENABLED", "true").lower() == "true"
# Receipts → pantry (receipts.py). Off by default: the image pre-classifier adds
# one haiku call to every photo turn; flip after GATE 1 on the founder's phone.
RECEIPTS_ENABLED = os.getenv("RECEIPTS_ENABLED", "false").lower() == "true"
# stock_pantry: the coach's tool for food ON HAND that was NOT eaten (a package / groceries /
# meal prep in a photo or text) — a pantry row with the estimate attached, so "ate the
# steak" tomorrow logs from it instead of re-estimating from scratch. Live 2026-10-05
# (user 48): a NY strip + raspberries package were read ("~750 cal, 80g protein… lmk when u
# eat it") and written NOWHERE. Needs RECEIPTS_ENABLED for the PANTRY block.
STOCK_PANTRY_TOOL_ENABLED = os.getenv("STOCK_PANTRY_TOOL_ENABLED", "true").lower() == "true"
RECEIPT_CLASSIFIER_MODEL = os.getenv("RECEIPT_CLASSIFIER_MODEL", "claude-haiku-4-5-20251001")
# What a photo showed stays in the thread (photo_notes.py): after a turn that read a photo, one line saying what was
# in it is saved on their message, so a later turn reads "[image attached]" with the note on a line of its own under
# it, marked as the coach's own look at the photo, not their words. Production 2026-12-26: asked three minutes later
# about the photo just sent, the coach could no longer see it, guessed there was a newer one and asked for a resend.
# One small-model call per photo turn, after the reply. Off = the marker alone, as before.
PHOTO_NOTES_ENABLED = os.getenv("PHOTO_NOTES_ENABLED", "true").lower() == "true"
PHOTO_NOTE_MODEL = os.getenv("PHOTO_NOTE_MODEL", "claude-haiku-5-5")
PHOTO_NOTE_WINDOW_MINUTES = int(os.getenv("PHOTO_NOTE_WINDOW_MINUTES", "10"))
RECEIPT_EXTRACTOR_MODEL = os.getenv("RECEIPT_EXTRACTOR_MODEL", "claude-sonnet-5")
# A full week's grocery receipt itemizes to a long JSON list; the old 1500 cap
# truncated it mid-string (stop=max_tokens) → unparseable JSON → the misleading
# "couldn't read the photo" reply looped. Give it real headroom; on truncation we
# now detect stop_reason and ask for the items instead of blaming the photo.
RECEIPT_EXTRACTOR_MAX_TOKENS = int(os.getenv("RECEIPT_EXTRACTOR_MAX_TOKENS", "8000"))
# A restaurant / fast-food receipt is ONE grouped meal eaten now (never pantry stock);
# an unsure one asks "meal or groceries?" and resolves in code. Off → every receipt is
# stocked (the pre-2026-10-03 behaviour, minus the USDA garbage).
RECEIPT_RESTAURANT_MEAL_ENABLED = os.getenv("RECEIPT_RESTAURANT_MEAL_ENABLED", "true").lower() == "true"
# A receipt is READ in code and handed to the coach, who decides what to do with it. Production 2026-12-07
# (user 56): "ok i also had chipotle for dinner" was logged from her words; 50 seconds later her receipt photo was
# logged again by code, as two more rows, with a canned "logged it as dinner (~1830 cal)". One bowl, three rows.
# Code could not know the meal was already there; the coach could. On: only a plain grocery receipt sent with no
# words is still stocked in code. Everything else reaches the coach with the lines read off it, nothing logged.
RECEIPT_TO_COACH_ENABLED = os.getenv("RECEIPT_TO_COACH_ENABLED", "false").lower() == "true"
# How long a "meal or groceries?" question stays answerable before the extraction is dropped.
RECEIPT_PENDING_TTL_MIN = int(os.getenv("RECEIPT_PENDING_TTL_MIN", "30"))
# USDA canonicalization floor (receipts.score_hit — token containment + head-noun check).
# Below it the printed line is kept as the item with protein_per_100g=None (ranks last).
RECEIPT_USDA_MIN_SCORE = float(os.getenv("RECEIPT_USDA_MIN_SCORE", "0.6"))
# Multi-image inbound: a user can send several photos at once (a product front +
# its nutrition label, or a few dishes) — the model should see ALL of them, not
# just the first. image_data stays the PRIMARY (first) image for single-image
# signals/paths; a parallel list carries the rest to the vision call. Capped to
# bound tokens/cost (~1–1.5k tokens/image). Flag off = first-image-only (legacy).
MULTI_IMAGE_ENABLED = os.getenv("MULTI_IMAGE_ENABLED", "true").lower() == "true"
MAX_INBOUND_IMAGES = int(os.getenv("MAX_INBOUND_IMAGES", "5"))
# Inbound PDFs (inbound_files.py): a PDF texted into the thread rides the turn as a
# document block the model reads — the same block fetch_page hands back for a PDF url.
# Live 2026-11-28 (user 51): a 268 KB academic summary went to the IMAGE normalizer,
# the coach said "your pic didn't come through", and the resend with no words was an
# empty user message the API refused. Caps bound the cost: a page is ~1.5–3k tokens and
# the loop re-reads the turn on every tool iteration. Off by default and asked through
# trial.on (the founder's account first): off, every attachment goes where it went before.
INBOUND_PDF_ENABLED = os.getenv("INBOUND_PDF_ENABLED", "false").lower() == "true"
INBOUND_PDF_MAX_BYTES = int(os.getenv("INBOUND_PDF_MAX_BYTES", str(10_000_000)))
INBOUND_PDF_MAX_PAGES = int(os.getenv("INBOUND_PDF_MAX_PAGES", "20"))
MAX_INBOUND_PDFS = int(os.getenv("MAX_INBOUND_PDFS", "2"))
# The most one inbound request from the sidecar may weigh before Flask reads any of it
# (/internal/inbound). The sidecar holds each attachment to INBOUND_ATTACHMENT_MAX_BYTES
# (25 MB) and a whole message to INBOUND_MESSAGE_MAX_BYTES (60 MB) and forwards the rest as
# "unavailable", so a request over this is not one the sidecar builds. For everyone.
INTERNAL_INBOUND_MAX_BYTES = int(os.getenv("INTERNAL_INBOUND_MAX_BYTES", str(80_000_000)))
# Cross-turn image persistence (recent_media.py): the image itself is gone next turn,
# so a compact "you were sent a photo, here's what you read off it" note is persisted
# per user (users.recent_photos JSON) and injected into the loop context. Fixes the
# 2026-09-26 incident where the coach lost a photo across turns, mislabeled it ("the
# banana pic"), denied a pic was sent, and re-asked answered questions. Capped + TTL'd.
RECENT_MEDIA_ENABLED = os.getenv("RECENT_MEDIA_ENABLED", "true").lower() == "true"
RECENT_MEDIA_MAX = int(os.getenv("RECENT_MEDIA_MAX", "3"))           # most-recent N kept
RECENT_MEDIA_TTL_HOURS = int(os.getenv("RECENT_MEDIA_TTL_HOURS", "24"))
# Inline-image failed-send guard: images intermittently arrive as text containing only
# the ￼ (U+FFFC) object-replacement char with attachments=0 (stripped upstream by
# Photon). Without a guard the coach confabulates the "image" contents. When on, a
# message that is essentially just ￼ placeholders with no real attachment is treated as
# "an image didn't come through" — the coach says so and asks for a resend, never guesses.
INLINE_IMAGE_PLACEHOLDER_GUARD_ENABLED = os.getenv(
    "INLINE_IMAGE_PLACEHOLDER_GUARD_ENABLED", "true").lower() == "true"
# Neutral inbound image type: classify_message used to DEFAULT every captionless /
# non-food-keyword image to "food_photo" (live 2026-09-27: a photo of an EZ curl bar
# was tagged food_photo). That label is cosmetic — it only stamps the outbound reply
# row (admin view + analytics); no food/meal path gates on it (meal logging, the meal
# estimation prompt, the receipt pre-classifier and the photo buffer band all key on
# image PRESENCE + the in-loop vision model, never on message_type). When on, an image
# with no explicit food caption is labeled neutral "image" and the agent loop — which
# actually sees the photo — decides if it's food and logs it via log_meal. A caption
# with real food words still labels food_photo. Fail-safe: off = the old food_photo
# default.
NEUTRAL_IMAGE_TYPE_ENABLED = os.getenv(
    "NEUTRAL_IMAGE_TYPE_ENABLED", "true").lower() == "true"
# Photo-reread delete guard: deleting/replacing an already-logged meal must be an
# intentional action, never a side-effect of re-interpreting a NEW photo. When on, a
# manage_log delete of a meal on a turn that carries an image is refused unless the
# user's caption expresses delete intent — the coach is steered to ADD the new food as a
# separate item instead. Fixes the 2026-09-26 incident (a yogurt photo deleted the
# correct banana entry to "replace" it).
PHOTO_REREAD_DELETE_GUARD_ENABLED = os.getenv(
    "PHOTO_REREAD_DELETE_GUARD_ENABLED", "true").lower() == "true"
# Meal day-move (2026-09-27): move a logged meal to another day by EDITING eaten_at's
# local date on the EXISTING row(s) — a one-op move, never add-new-then-delete-old (which
# double-logged). Also broadens the photo-reread guard so an explicit move/switch/reassign
# directive is never blocked on a photo turn (the eggs-move incident).
MEAL_DAY_MOVE_ENABLED = os.getenv("MEAL_DAY_MOVE_ENABLED", "true").lower() == "true"
# Meal grouping (2026-09-27): items logged in one log_meal batch share a meal_group_id so
# "move the eggs meal to yesterday" moves ALL of them atomically, not item-by-item.
MEAL_GROUP_ENABLED = os.getenv("MEAL_GROUP_ENABLED", "true").lower() == "true"
# Meal eaten_at hints (2026-10-03): "ate a Rice Krispie before my run earlier" logged at
# NOW with the timing baked into the description. The model now passes the user's time cue
# verbatim as `eaten_at_hint`; meal_time.py resolves it in code (clock forms, 'before/after
# my run' anchored to the most recent workout, 'an hour ago', 'this morning', 'last night').
MEAL_EATEN_AT_HINT_ENABLED = os.getenv("MEAL_EATEN_AT_HINT_ENABLED", "true").lower() == "true"
MEAL_PRE_WORKOUT_OFFSET_MIN = int(os.getenv("MEAL_PRE_WORKOUT_OFFSET_MIN", "30"))   # 'before my run' → start − 30
MEAL_POST_WORKOUT_OFFSET_MIN = int(os.getenv("MEAL_POST_WORKOUT_OFFSET_MIN", "15"))  # 'after my run' → finish + 15
MEAL_WORKOUT_ANCHOR_LOOKBACK_HOURS = int(os.getenv("MEAL_WORKOUT_ANCHOR_LOOKBACK_HOURS", "6"))
PANTRY_MAX_STOCKED_DAYS = 7
# Food leaves the pantry list (pantry_keeps.py): the heading above the list says a line can outlive the food, each
# line for food that does not keep says how long that kind of food keeps (read once per line by PANTRY_KEEPS_MODEL),
# and a nightly pass takes off food that has been there twice as long as it keeps. Off: the list as it was.
PANTRY_KEEPS_ENABLED = os.getenv("PANTRY_KEEPS_ENABLED", "true").lower() == "true"
PANTRY_KEEPS_MODEL = os.getenv("PANTRY_KEEPS_MODEL", "claude-haiku-5-5")
# Their language (language.py, 2026-12-30): users.language, set by the coach's set_language tool when someone asks to be
# texted in another language (or back in English). The coach's context says it in one line, and a text the CODE wrote
# (a fixed poll, a setup text, a card link line, a fallback) is translated at the door by LANGUAGE_TRANSLATE_MODEL.
# Nobody with no language set is touched: no call, the same bytes. Off: no tool, no line, nothing translated.
LANGUAGE_SETTING_ENABLED = os.getenv("LANGUAGE_SETTING_ENABLED", "true").lower() == "true"
LANGUAGE_TRANSLATE_MODEL = os.getenv("LANGUAGE_TRANSLATE_MODEL", "claude-haiku-5-5")
LANGUAGE_TRANSLATE_TIMEOUT_S = float(os.getenv("LANGUAGE_TRANSLATE_TIMEOUT_S", "20"))
# RSF crowd meter + virtual line (integrations/rsf.py, occupancy.py, gym_beats.py,
# integrations/waitwell/). All default off. The Density share token is the public
# one embedded in recwell's crowd-meter page (see INVESTIGATION.md).
RSF_METER_ENABLED = os.getenv("RSF_METER_ENABLED", "false").lower() == "true"
RSF_BEATS_ENABLED = os.getenv("RSF_BEATS_ENABLED", "false").lower() == "true"
RSF_QUEUE_ENABLED = os.getenv("RSF_QUEUE_ENABLED", "false").lower() == "true"
DENSITY_SHARE_TOKEN = os.getenv("DENSITY_SHARE_TOKEN", "shr_o69HxjQ0BYrY2FPD9HxdirhJYcFDCeRolEd744Uj88e")
DENSITY_DISPLAY_ID = os.getenv("DENSITY_DISPLAY_ID", "dsp_956223069054042646")
RSF_CONTACT_EMAIL = os.getenv("RSF_CONTACT_EMAIL", "enrr865@gmail.com")
RSF_TIMEOUT_S = int(os.getenv("RSF_TIMEOUT_S", "10"))
RSF_POLL_MINUTES = int(os.getenv("RSF_POLL_MINUTES", "5"))
# On-demand coach tool that texts the RSF virtual-line JOIN link (agent_tools.
# SEND_GYM_LINE_LINK_TOOL → gym_beats.send_line_link). The real capability behind
# "here's the line link" so the coach never fakes the offer. Default ON.
SEND_GYM_LINE_LINK_TOOL_ENABLED = os.getenv("SEND_GYM_LINE_LINK_TOOL_ENABLED", "true").lower() == "true"
# Referral codes (referrals.py, founder 2026-10-27 — the frat sign-up challenge): the
# get_referral_code tool, the code line in the onboarding prompt, and crediting the code a
# new sign-up typed on the site (/waitlist). Default ON.
REFERRALS_ENABLED = os.getenv("REFERRALS_ENABLED", "true").lower() == "true"
# The invite flow (invites.py, spec 2026-12-11): a personal link that carries the code
# (app.cued.fit/i/KATE1263) with its own preview card, sent by the send_invite_link tool; the
# inviter's first name in the friend's first text and setup context; and one line to the inviter
# when the friend finishes setup. An invite is a nicer way in, nothing more: no cap, no count, no
# reward (those wait for pricing). The /i/ route, the card image and the name lookup are always
# served (a link already sent must keep working); this flag is what the coach does. Default OFF
# until the site's /invite page is live: a link sent before then lands on a 404.
INVITE_FLOW_ENABLED = os.getenv("INVITE_FLOW_ENABLED", "false").lower() == "true"
# Where the link lives (empty -> CONNECT_LINK_BASE_URL -> INTEGRATIONS_BASE_URL) and the site
# page it forwards to (gets ?ref=CODE).
INVITE_LINK_BASE_URL = os.getenv("INVITE_LINK_BASE_URL", "")
INVITE_SITE_URL = os.getenv("INVITE_SITE_URL", "https://cued.fit/invite")
# The join notice: how often the sweep looks, and how long after a friend finishes setup the
# inviter can still be told (quiet hours and a workout only delay it; past this it is dropped,
# and nobody who finished before the flag went on is announced late).
INVITE_JOIN_SWEEP_MINUTES = int(os.getenv("INVITE_JOIN_SWEEP_MINUTES", "5"))
INVITE_JOIN_NOTICE_MAX_AGE_HOURS = int(os.getenv("INVITE_JOIN_NOTICE_MAX_AGE_HOURS", "36"))
# Live 2026-10-17 16:48 PT: the coach put a 👎 tapback on the founder's "I had to get here to
# find out bruh". Meant as sympathy; on iMessage a thumbs-down on someone's complaint reads
# as disagreeing with them. The tool refuses 'dislike' and asks for a line of text instead.
REACTION_DISLIKE_BLOCKED = os.getenv("REACTION_DISLIKE_BLOCKED", "true").lower() == "true"
# Campus libraries (integrations/campus_libraries.py): bookable study rooms from the
# UC Berkeley LibCal grid (Moffitt first) + every library's hours/feature tags from
# lib.berkeley.edu/hours. CAMPUS_LIBRARIES_ENABLED gates every fetch + the weekly room
# directory refresh; FIND_STUDY_SPACE_TOOL_ENABLED offers the coach find_study_space +
# send_study_room_link (the booking link as its own bubble — booking needs CalNet).
# Both default OFF. Unofficial endpoints: TTL caches, 5 failures → stop for the day,
# every failure fails open to an honest "couldn't reach it".
CAMPUS_LIBRARIES_ENABLED = os.getenv("CAMPUS_LIBRARIES_ENABLED", "false").lower() == "true"
FIND_STUDY_SPACE_TOOL_ENABLED = os.getenv("FIND_STUDY_SPACE_TOOL_ENABLED", "false").lower() == "true"
CAMPUS_LIBRARIES_TIMEOUT_S = float(os.getenv("CAMPUS_LIBRARIES_TIMEOUT_S", "10"))
CAMPUS_LIBRARIES_GRID_TTL_S = int(os.getenv("CAMPUS_LIBRARIES_GRID_TTL_S", "900"))       # 15 min
CAMPUS_LIBRARIES_HOURS_TTL_S = int(os.getenv("CAMPUS_LIBRARIES_HOURS_TTL_S", "21600"))   # 6 h
# Below this occupancy a proactive gym beat may call the weight room quiet enough for
# a quick session. Sits below the light/busy midpoint so ~45% (the "light" band tops
# out at 49%) is NEVER called "dead" (2026-09-26 incident: a "gym's dead, quick pull?"
# beat fired at 45%). Labels: dead <25 · light <50 · busy <75 · packed <95 · line ≥95.
GYM_DEAD_MAX_PCT = int(os.getenv("GYM_DEAD_MAX_PCT", "35"))
# No "gym's dead, quick push?" inside the last hour before RSF closes: the closing-hour
# emptying (Sun 2026-10-05 22:25→22:55 PT: 59→0%) read as "dead" at 22:51 for a 23:00 close
# — users 42 and 47 got a nudge nobody could act on. Line beats are unaffected.
GYM_DEAD_MIN_MINUTES_TO_CLOSE = int(os.getenv("GYM_DEAD_MIN_MINUTES_TO_CLOSE", "60"))
# A session needs this long before the RSF closes: the coach's context carries today's + tomorrow's
# hours and the briefing's suggested gym window is clipped to them. (Gym reminders were also pulled
# inside the hours by code until 2026-12-28; the founder had that deleted, reminders.create_reminder.) Live Sat 2026-10-31
# (user 51): "6pm still the plan?" for a pull, re-armed Sun 6pm — the RSF closes at 6 on Saturdays.
GYM_SESSION_MIN_BEFORE_CLOSE_MIN = int(os.getenv("GYM_SESSION_MIN_BEFORE_CLOSE_MIN", "90"))
RSF_HOURS_CONTEXT_ENABLED = os.getenv("RSF_HOURS_CONTEXT_ENABLED", "true").lower() == "true"
# users.which_gym had no writer (all live rows empty, 2026-11-02). Their own text naming the RSF
# puts 'rsf' on file once; the hours fit / hours context / briefing clip apply ONLY to those users.
GYM_ON_FILE_FROM_TEXT_ENABLED = os.getenv("GYM_ON_FILE_FROM_TEXT_ENABLED", "true").lower() == "true"
# Who a campus-gym beat is FOR (live 2026-10-28 20:05: a home-gym desk worker with a chest cough and a
# user silent 36 days both got "gym's quiet right now. quick push?"): home_gym / bodyweight equipment,
# a known non-student, a user quiet longer than MAX_QUIET_DAYS, or a training pause → no beat.
RSF_BEAT_AUDIENCE_GATE_ENABLED = os.getenv("RSF_BEAT_AUDIENCE_GATE_ENABLED", "true").lower() == "true"
# The "gym's quiet" beat waits while the morning briefing is still owed (gym_beats.propose). Off = it can go first.
GYM_BEAT_YIELDS_TO_BRIEFING = os.getenv("GYM_BEAT_YIELDS_TO_BRIEFING", "true").lower() == "true"
RSF_BEAT_MAX_QUIET_DAYS = float(os.getenv("RSF_BEAT_MAX_QUIET_DAYS", "7"))

# ─── Integrations (OAuth: Google Calendar, Strava, bCourses) ──────────────────
# Shared plumbing (integrations/ package). Every flag defaults OFF; the whole
# surface ships dark and is flipped for Nau's number first. See the spec.
#
# Tokens are encrypted at rest with Fernet — INTEGRATION_TOKEN_ENC_KEY is REQUIRED
# to store or read any third-party token; without it integrations.crypto refuses
# rather than persist plaintext. Generate with:
#     python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
INTEGRATION_TOKEN_ENC_KEY = os.getenv("INTEGRATION_TOKEN_ENC_KEY", "")
# Signs the single-use connect-link token (integrations/tokens.py). Same fallback
# chain as the card token so a deploy without the var still mints valid links.
CONNECT_TOKEN_SECRET = os.getenv("CONNECT_TOKEN_SECRET", "")
# The host that serves /c/<provider> (connect link) and /oauth/<provider>/callback.
# This is the FLASK app's own public URL, NOT the cued.fit static site — a static
# host can't 302 into an OAuth flow. The OAuth redirect_uri registered with Google
# and Strava must exactly match "<INTEGRATIONS_BASE_URL>/oauth/<provider>/callback".
INTEGRATIONS_BASE_URL = os.getenv("INTEGRATIONS_BASE_URL", "https://web-production-90171c.up.railway.app")
# The host users SEE in a connect link ("app.cued.fit/c/gcal/<code>"): a custom domain
# pointed at this same Flask app. Empty → INTEGRATIONS_BASE_URL. Only the link moves;
# the OAuth redirect_uri stays on INTEGRATIONS_BASE_URL, so no Google/Canvas console change.
CONNECT_LINK_BASE_URL = os.getenv("CONNECT_LINK_BASE_URL", "")
# The link preview picture on the connect links (founder, 2026-10-12): the "your week" card
# art, served by this app from static/og/connect.png. Override with a full URL.
CONNECT_OG_IMAGE_URL = os.getenv("CONNECT_OG_IMAGE_URL", "")
# Setup steps are DIRECTIVE (founder, 2026-10-12): no separate "quick version" rundown and
# no "want me on ur calendar? … or ignore this" offer — right after the summary the first
# step goes out as a thing to do ("first thing: connect ur google calendar … tap this" +
# the link), then "next:" steps one per text. Food logging rides on the summary tail.
SETUP_STEPS_DIRECTIVE_ENABLED = os.getenv("SETUP_STEPS_DIRECTIVE_ENABLED", "true").lower() == "true"
# A KNOWN non-student (occupation on file, not a college student) gets gcal copy about their week, not
# "ur classes and due dates" (live 2026-10-28 user 80: 26, desk job).
GCAL_OFFER_NONSTUDENT_COPY_ENABLED = os.getenv("GCAL_OFFER_NONSTUDENT_COPY_ENABLED", "true").lower() == "true"
# Stat cards (stat_cards.py): the small fixed-height "rsf right now" / "today" / "this
# week" bubbles. The page is server-rendered by THIS app (/card/stat/<kind>), so the
# base is the Flask host, same as the connect links. STAT_CARDS_MODE: live = the page
# renders inline (the extension fixes the frame ~268×292pt); image = a static card
# showing the card as a 2.5:1 picture (about half the height, dark only, not live;
# falls back to static if Photon refuses the picture); static = captions only. Tap always
# opens the page. STAT_CARDS_LIVE=false (legacy) = static.
STAT_CARD_BASE_URL = os.getenv("STAT_CARD_BASE_URL", "") or INTEGRATIONS_BASE_URL
# Things the coach hands them outside the thread (handoffs.py): a long answer as a page, an email draft that
# opens in their own mail app, an add-to-calendar link for someone with no calendar connected. One link in the
# thread each. Off = no tools, and /h/<token> answers 404.
HANDOFFS_ENABLED = os.getenv("HANDOFFS_ENABLED", "false").lower() == "true"
HANDOFFS_BASE_URL = os.getenv("HANDOFFS_BASE_URL", "")
STAT_CARDS_LIVE = os.getenv("STAT_CARDS_LIVE", "true").lower() == "true"
# Default image: the founder's pick after testing all three on the phone (2026-10-05).
STAT_CARDS_MODE = (os.getenv("STAT_CARDS_MODE", "") or ("image" if STAT_CARDS_LIVE else "static")).strip().lower()
# A deadline the coach left out of a morning briefing gets a second look by the coach (briefing_second_look.py),
# in place of code appending "heads up: X due Tuesday". Founder 2026-12-12. Off: code's lines as before.
BRIEFING_SECOND_LOOK_ENABLED = os.getenv("BRIEFING_SECOND_LOOK_ENABLED", "false").lower() == "true"
# The plan beside what they actually eat, their floors, and one principle for when the two stay apart: stop
# restating the target, hold the floors, put the effort where it moves their goal (off_plan.py; founder
# 2026-12-12 on user 128: "we cant force feed her ... make sure she's staying relatively healthy").
OFF_PLAN_FLOORS_ENABLED = os.getenv("OFF_PLAN_FLOORS_ENABLED", "false").lower() == "true"
# What someone asks to be left out ("im just here to track my workouts") is recorded in their words
# (coaching_scope.py, set_coaching_scope) and honoured by everything code writes or prompts about it: the setup
# close, the recap, the intake poll, meal check-ins, the card setup line. With it, the coach can finish setup
# itself (finish_setup) and send the card setup step (send_card_setup), and someone here for their workouts
# gets the card step before the connect menu. Founder 2026-12-12.
FOCUS_HONOURED_ENABLED = os.getenv("FOCUS_HONOURED_ENABLED", "false").lower() == "true"
# What someone trains and where, in their words (what_they_train.py, set_what_they_train). Until this, everything code
# wrote about training assumed a lifter following a program in a gym: "they're a BEGINNER following you", "no known
# split day", a default split at the close. Live 2026-12-22 (user 135): a climber with a +60 lb weighted pull-up was
# told weighted pull-ups come after strict bodyweight ones. With the fact on file and lifting not what they came for,
# those lines are not written. Nobody without a fact sees any change. Founder 2026-12-22.
WHAT_THEY_TRAIN_ENABLED = os.getenv("WHAT_THEY_TRAIN_ENABLED", "true").lower() == "true"       # on for everyone (trial.ON_FOR_EVERYONE)
# Google Calendar: read only the calendars they keep switched on in their own Google Calendar (plus their main
# one, plus any the coach was told to use: calendar_use.py). Off: every calendar on the account that is not
# hidden, as before. Live 2026-12-13 (user 133): 1,235 of 1,247 imported events were other people's.
GCAL_SHOWN_CALENDARS_ONLY_ENABLED = os.getenv("GCAL_SHOWN_CALENDARS_ONLY_ENABLED", "false").lower() == "true"
# Day one is for watching (day_one.py): setup closes by asking to see a normal day of eating, in the founder's own
# words, and gives no number; the coach shares the numbers once it has seen a day. Founder 2026-12-13.
DAY_ONE_OBSERVE_ENABLED = os.getenv("DAY_ONE_OBSERVE_ENABLED", "false").lower() == "true"
# The last 7 days side by side and how much the coach actually knows (weigh-ins, logged days, said vs seen), plus
# what is not known about their goal yet (week_review.py). Founder 2026-12-13 on user 108.
WEEK_REVIEW_FACTS_ENABLED = os.getenv("WEEK_REVIEW_FACTS_ENABLED", "false").lower() == "true"
# The day's totals go as the macros card, with the list as text under it (founder 2026-12-12: "a stat card
# followed by the text would have been great"). On: the coach is told so right under the layout pointer
# (data_layout.CLOSING_DAY_CARD). The tool's `first` option (card before the text) works either way.
DAY_CARD_FIRST_ENABLED = os.getenv("DAY_CARD_FIRST_ENABLED", "false").lower() == "true"
# The coach's send_stat_card tool: queues a card that goes out right after its reply.
STAT_CARD_TOOL_ENABLED = os.getenv("STAT_CARD_TOOL_ENABLED", "true").lower() == "true"
# The coach's send_chart tool (charts.py): anything on file with a number a day, over any stretch of days, as a picture.
CHARTS_ENABLED = os.getenv("CHARTS_ENABLED", "true").lower() == "true"
# The coach can put its own wrong words right inside iMessage's 15 minutes (own_texts.py); 14 leaves time for the call.
TEXT_EDIT_ENABLED = os.getenv("TEXT_EDIT_ENABLED", "true").lower() == "true"
TEXT_EDIT_WINDOW_MIN = int(os.getenv("TEXT_EDIT_WINDOW_MIN", "14"))
# A text typed by hand on the admin page stands, and a number set by hand holds (hand_texts.py): the coach is shown
# which of its recent texts are settled and goes along with them, the target tool can set a number one of them
# names, and the nightly adjust and the plan step leave a hand-set number alone. Founder 2026-12-27: "it needs to
# go along with the texts im sending". Off: a hand-typed text is one more line in the thread, as before.
HAND_TEXTS_STAND_ENABLED = os.getenv("HAND_TEXTS_STAND_ENABLED", "true").lower() == "true"
# A text sent with confetti or fireworks, for a real moment; at most one per this many days for a person.
TEXT_EFFECTS_ENABLED = os.getenv("TEXT_EFFECTS_ENABLED", "true").lower() == "true"
EFFECT_GAP_DAYS = int(os.getenv("EFFECT_GAP_DAYS", "7"))
# calendar_link on iMessage puts the calendar file itself in the thread instead of a link to a page (handoffs.py).
CALENDAR_FILE_ENABLED = os.getenv("CALENDAR_FILE_ENABLED", "true").lower() == "true"
# The first time someone wants something on a calendar the coach can't write to, it offers once to connect Google
# Calendar, so later dates go straight on with nothing to tap (handoffs._connect_offer; founder 2026-12-22).
CALENDAR_CONNECT_OFFER_ENABLED = os.getenv("CALENDAR_CONNECT_OFFER_ENABLED", "false").lower() == "true"      # trial.py: the founder's account first
# An outright ask for a card ("send me my macros", "how packed is rsf", "what's my week
# look like") queues it in CODE before the model turn (agent_loop._stat_card_ask) — live
# 2026-10-08 the model answered two such asks in text and never called the tool. Same
# guards as the tool (availability, repeat window); the tool stays for everything else.
STAT_CARD_ASK_IN_CODE_ENABLED = os.getenv("STAT_CARD_ASK_IN_CODE_ENABLED", "true").lower() == "true"
# Per-provider read/write flags.
GCAL_ENABLED = os.getenv("GCAL_ENABLED", "false").lower() == "true"
# OAuth callback: say "connected" (page + text) right away and pull the calendar in a
# background thread. Live 2026-10-06 (user 48): the first pull ran INLINE in the callback,
# the page hung for 3 minutes, and his two retries hit "link already used".
OAUTH_SYNC_IN_BACKGROUND = os.getenv("OAUTH_SYNC_IN_BACKGROUND", "true").lower() == "true"
# Google Calendar WRITE-BACK (create / move / delete events). OFF by default: turning it
# on requires adding the calendar.events (read/WRITE) scope to the OAuth consent screen AND
# every existing user RE-CONNECTING (readonly grants can't write). When ON, the gcal
# authorize_url requests the write scope and the coach gets create_calendar_event,
# move_calendar_event and delete_calendar_event — each touches ONE event the user named
# and is confirm-gated in code (reflect back → yes in the next turn → write).
CALENDAR_WRITE_ENABLED = os.getenv("CALENDAR_WRITE_ENABLED", "false").lower() == "true"
# Live 2026-10-28 (user 51): manage_log edited our copy of a synced Google event and the next
# sync put it back; edits/deletes of synced rows (gcal / bCourses / Canvas) are refused and
# pointed at move/delete_calendar_event (or log_event for an extension).
SYNCED_EVENT_EDIT_GUARD_ENABLED = os.getenv("SYNCED_EVENT_EDIT_GUARD_ENABLED", "true").lower() == "true"
# log_event's result says the item is only on our side when Google is connected ("on ur
# calendar" for a row nobody else can see → "Which calendar? I'm not seeing it").
LOG_EVENT_WHERE_NOTE_ENABLED = os.getenv("LOG_EVENT_WHERE_NOTE_ENABLED", "true").lower() == "true"
BCOURSES_ENABLED = os.getenv("BCOURSES_ENABLED", "false").lower() == "true"
# Canvas personal access token (Part 1.4b): the richer bCourses connection — planner
# API with submission status. Sits ON TOP of the feed: while a token is valid it
# supersedes the feed's events; revoke → the feed sync resumes. Separate flag.
CANVAS_ENABLED = os.getenv("CANVAS_ENABLED", "false").lower() == "true"
CANVAS_BASE_URL = os.getenv("CANVAS_BASE_URL", "https://bcourses.berkeley.edu")
STRAVA_READ_ENABLED = os.getenv("STRAVA_READ_ENABLED", "false").lower() == "true"
STRAVA_POST_ENABLED = os.getenv("STRAVA_POST_ENABLED", "false").lower() == "true"
# Google Health API (Part 2a): wearable read for Fitbit / Fitbit Air / Pixel Watch —
# daily sleep / steps / resting HR / HRV into wearable_days, scale readings into
# weight_logs. The legacy Fitbit Web API shuts down 2026-09-30; this is its successor
# and it rides on the SAME Google OAuth client as gcal (GOOGLE_OAUTH_CLIENT_ID below)
# with the googlehealth.* scopes added on the consent screen. See rewrite/fitbit/CHANGESPEC.md.
GOOGLE_HEALTH_ENABLED = os.getenv("GOOGLE_HEALTH_ENABLED", "false").lower() == "true"
# Value the webhook subscriber was registered with (endpointAuthorization.secret); Google
# sends it verbatim in the Authorization header of every notification. Empty = webhook
# route refuses everything (polling still works).
GOOGLE_HEALTH_WEBHOOK_SECRET = os.getenv("GOOGLE_HEALTH_WEBHOOK_SECRET", "")
GOOGLE_HEALTH_BACKFILL_DAYS = int(os.getenv("GOOGLE_HEALTH_BACKFILL_DAYS", "14"))   # first sync window
GOOGLE_HEALTH_SYNC_DAYS = int(os.getenv("GOOGLE_HEALTH_SYNC_DAYS", "2"))            # steady-state window
# The coach tool that texts an OAuth connect link (agent_tools.SEND_CONNECT_LINK_TOOL).
SEND_CONNECT_LINK_TOOL_ENABLED = os.getenv("SEND_CONNECT_LINK_TOOL_ENABLED", "false").lower() == "true"
# move_to_imessage (agent_tools, 2026-11-21): an SMS user asks for iMessage / blue bubbles → code
# texts the one-tap Photon invite (green, this thread); their first blue text flips the channel
# (IMESSAGE_INBOUND_FLIPS_CHANNEL_ENABLED). Live 2026-11-20, user 100: "can we go to imsg" →
# "i can't move us over from my end" (false — the link existed; the coach had no tool).
MOVE_TO_IMESSAGE_TOOL_ENABLED = os.getenv("MOVE_TO_IMESSAGE_TOOL_ENABLED", "true").lower() == "true"
IMESSAGE_INBOUND_FLIPS_CHANNEL_ENABLED = os.getenv("IMESSAGE_INBOUND_FLIPS_CHANNEL_ENABLED", "true").lower() == "true"
# Google OAuth consent screen still in "Testing" (2026-10): a Google link only works for an
# account on the Cloud Console test-users list, and refresh tokens die after 7 days. While
# true, the coach asks for the Google account first (set_google_account), the admin marks it
# allowlisted, and only then does a gcal / google_health link go out (connect_offers.py).
# Flip to false once the app is verified — every gate here disappears.
GOOGLE_OAUTH_TESTING_MODE = os.getenv("GOOGLE_OAUTH_TESTING_MODE", "true").lower() == "true"
# Proactive connect offers + the reconnect nudge (connect_offers.sweep, every 10 min).
CONNECT_OFFER_ENABLED = os.getenv("CONNECT_OFFER_ENABLED", "false").lower() == "true"
RECONNECT_NUDGE_ENABLED = os.getenv("RECONNECT_NUDGE_ENABLED", "false").lower() == "true"
# OAuth client credentials (set in prod once the provider apps exist; never logged).
GOOGLE_OAUTH_CLIENT_ID = os.getenv("GOOGLE_OAUTH_CLIENT_ID", "")
GOOGLE_OAUTH_CLIENT_SECRET = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "")
STRAVA_CLIENT_ID = os.getenv("STRAVA_CLIENT_ID", "")
STRAVA_CLIENT_SECRET = os.getenv("STRAVA_CLIENT_SECRET", "")
# Strava webhook subscription verify token (echoed back on the GET handshake).
STRAVA_WEBHOOK_VERIFY_TOKEN = os.getenv("STRAVA_WEBHOOK_VERIFY_TOKEN", "")
INTEGRATIONS_HTTP_TIMEOUT_S = int(os.getenv("INTEGRATIONS_HTTP_TIMEOUT_S", "15"))
# Burn-in fix — render every timestamp in the user's LOCAL zone + a local "now" anchor,
# and inject a code-computed macro totals block. Default ON (these are corrections);
# the flag is rollback insurance if the context reshape ever regresses. See timefmt.py.
CONTEXT_LOCAL_TIME_ENABLED = os.getenv("CONTEXT_LOCAL_TIME_ENABLED", "true").lower() == "true"

# Late-hour / near-sleep priority flip for REACTIVE nutrition nudging. Live 2026-09-28
# ~4am (founder, user 31): late-night snack logs + a low protein day → the coach kept
# pushing "eat some actual protein bro" / "it's 4am… eat some of that beef" toward the
# daily target, ignoring that it was 4am. The heartbeat has sleep/quiet-hours awareness,
# but the reactive replies to the user's own food logs didn't carry a late-hour →
# sleep-first priority. When ON and it's the user's small hours (past their sleep
# pattern), build_loop_context surfaces a compact "prioritize sleep over macro-completion"
# signal so the coach nudges SLEEP and frames remaining protein as a tomorrow thing,
# instead of pushing more food. Advisory only: logging still works and a direct
# food/macro question is still answered honestly. Fail-open (no/unparseable sleep data →
# a small-hours default; any error → today's behavior). See agent_loop._is_late_hour.
LATE_HOUR_SLEEP_FIRST_ENABLED = os.getenv("LATE_HOUR_SLEEP_FIRST_ENABLED", "true").lower() == "true"
# The mirror image: EVENING FOR THEM, NOT LATE. Live 2026-10-05 22:56 (user 48, bed ~3am):
# "it's almost 11, maybe just sleep" — the model read the clock, not his rhythm (and said
# "it's past 11, u eating or calling it?" the next night). When their bedtime is after
# midnight and it's 9pm → their bed hour, build_loop_context says so; the LATE block still
# takes over once it actually is past their bedtime. Fail-open.
EVENING_NOT_LATE_SIGNAL_ENABLED = os.getenv("EVENING_NOT_LATE_SIGNAL_ENABLED", "true").lower() == "true"
# NEW HERE block in the coach loop for the first hours after setup: what to say to "so
# what now" (live 2026-10-05, user 48: "nothing til ur at the gym").
NEW_USER_ORIENTATION_HOURS = float(os.getenv("NEW_USER_ORIENTATION_HOURS", "48"))
# UP SINCE: once today's wake is KNOWN (watch sleep end / first activity), the context says
# they're up and that any "go sleep" earlier in the thread was last night. Live 2026-10-08
# 12:33 PT (user 48, in class, 44 min after a measured 11:50 wake): "but that's later. go
# sleep rn" — the 5am thread carried forward; no code block said late.
UP_SINCE_SIGNAL_ENABLED = os.getenv("UP_SINCE_SIGNAL_ENABLED", "true").lower() == "true"
UP_SINCE_MIN_MINUTES = int(os.getenv("UP_SINCE_MIN_MINUTES", "10"))

# Anti-nagging / nudge-repetition guard. Live 2026-09-28 (founder, user 31): the
# coach delivered essentially the SAME standing nudge ~5× in one day across separate
# interactions ("eat some protein / you got beef and eggs" — reactive replies AND the
# morning brief). It re-derives the same standing exhortation every turn with no
# awareness it already said it → reads as nagging. (Distinct from the per-flush send
# dedup, which only catches identical consecutive SENDS in one flush; this is the same
# nudge TOPIC re-issued across separate turns over hours, on both surfaces.) When ON,
# build_loop_context (and, through it, the heartbeat's _proactive_context) scans the
# user's own recent OUTBOUND messages, classifies them into coarse nudge topics
# (protein/eat/water/sleep/workout/weigh-in), and surfaces an "ALREADY NUDGED TODAY"
# line so the coach varies the angle or lets it rest instead of restating the same line.
# Advisory only (a real number update is still fine). Cheap: ONE bounded query.
# Fail-open: any query error → today's behavior (no block). See nudge_guard.py.
NUDGE_REPETITION_GUARD_ENABLED = os.getenv("NUDGE_REPETITION_GUARD_ENABLED", "true").lower() == "true"
NUDGE_GUARD_LOOKBACK_HOURS = int(os.getenv("NUDGE_GUARD_LOOKBACK_HOURS", "14"))  # clamp within today
NUDGE_GUARD_MAX_SCAN = int(os.getenv("NUDGE_GUARD_MAX_SCAN", "40"))             # cap outbound rows scanned

# Legacy templated scheduler (morning briefing, pre/post-workout, evening wrap,
# weigh-in, meal-adherence). Disabled by default so the heartbeat is the ONLY
# proactive system during burn-in — two uncoordinated proactive systems double-
# message and confound the speak-rate/cost data. Reversible: flip on to restore
# the legacy jobs. Deletion is Phase 6's playbook, gated on a clean burn-in.
LEGACY_SCHEDULER_ENABLED = os.getenv("LEGACY_SCHEDULER_ENABLED", "false").lower() == "true"

# Phase 4 — heartbeat (proactive). A dumb clock, a smart decision, default silent.
# Burn-in runs on the founder's number only (allowlist), on top of the live loop.
HEARTBEAT_ENABLED = os.getenv("HEARTBEAT_ENABLED", "false").lower() == "true"
HEARTBEAT_ALLOWLIST = [p.strip() for p in os.getenv("HEARTBEAT_ALLOWLIST", "").split(",") if p.strip()]
HEARTBEAT_TICK_MINUTES = int(os.getenv("HEARTBEAT_TICK_MINUTES", "45"))     # dumb clock interval
# A new process picks the sweep's clock up from the last sweep on file (job_clock.py) instead of starting
# it from zero; this is the shortest wait after start-up before an overdue sweep runs.
HEARTBEAT_STARTUP_DELAY_SECONDS = int(os.getenv("HEARTBEAT_STARTUP_DELAY_SECONDS", "60"))
HEARTBEAT_JITTER_SECONDS = int(os.getenv("HEARTBEAT_JITTER_SECONDS", "600"))  # 0-10 min offset — kills the :00/:30 tell
HEARTBEAT_MAX_PER_DAY = int(os.getenv("HEARTBEAT_MAX_PER_DAY", "5"))        # hard cap (guardrail)
HEARTBEAT_ACTIVE_CONVO_MINUTES = 30    # a recent inbound => obvious-silence pre-gate
# Mid-workout hard gate: an ACTIVE session touched within this many minutes (a done set, else
# its start) blocks every proactive send and tells the loop they're mid-session (founder 2026-10-19).
HEARTBEAT_SESSION_GUARD_ENABLED = os.getenv("HEARTBEAT_SESSION_GUARD_ENABLED", "true").lower() == "true"
# A workout card goes out when they're GOING, not when they mention going (founder 2026-10-22:
# "shouldn't have sent the workout card unless he's actually at the gym ready to work out").
# The coach tells the two apart (founder 2026-12-29): start_workout_session with for_later parks
# the card, and its next call sends it (workouts/park.py). Off: for_later is ignored and every call sends.
CARD_EARLY_SEND_GATE_ENABLED = os.getenv("CARD_EARLY_SEND_GATE_ENABLED", "true").lower() == "true"
HEARTBEAT_SESSION_GUARD_MINUTES = int(os.getenv("HEARTBEAT_SESSION_GUARD_MINUTES", "120"))
# Standing overnight quiet window for PROACTIVE sends (heartbeat + gym beats), so a
# nudge never lands at 1am. Separate from quiet_until (a transient goodnight). Default
# 9pm–8am LOCAL; a user's parseable sleep_time/wake_time can only EXTEND it (more
# protective), never shrink below this floor. Live 2026-09-21: clearing the allowlist
# exposed 1am/5am sends. ON by default in prod; the test harness sets it false so the
# existing clock-uncontrolled heartbeat tests don't flake.
HEARTBEAT_STANDING_QUIET_ENABLED = os.getenv("HEARTBEAT_STANDING_QUIET_ENABLED", "true").lower() == "true"
HEARTBEAT_QUIET_START_HOUR = int(os.getenv("HEARTBEAT_QUIET_START_HOUR", "21"))  # 9pm local
HEARTBEAT_QUIET_END_HOUR = int(os.getenv("HEARTBEAT_QUIET_END_HOUR", "8"))       # 8am local

# Wearable-aware PROACTIVE outreach (consumption side only — never touches the
# google_health SYNC pipeline). When on and the user has fresh google_health data:
#   • the heartbeat prompt gets recovery guidance (short night → gentler / hold a
#     demanding nudge; good recovery → warm-win hook; low steps on a rest day → walk),
#   • a RECOVERY standing-condition block surfaces last night's sleep + HR/HRV vs
#     baseline (a SOFT tone gate, never a hard suppression), and
#   • the standing quiet floor extends to a measured wake the watch shows is later than
#     their stated wake (don't ping someone the watch says is still asleep).
# Fail-open: with GOOGLE_HEALTH_ENABLED off, no wearable rows, or stale data it is inert
# (behaviour identical to today). ON by default, mirroring the other heartbeat gates.
HEARTBEAT_WEARABLE_AWARE_ENABLED = os.getenv("HEARTBEAT_WEARABLE_AWARE_ENABLED", "true").lower() == "true"

# ─── Recovery thresholds (SHARED by both surfaces) ────────────────────────────
# The wearable "recovery" read used to be ONE-SIDED: the coach only flagged recovery
# when WORSE than baseline (soften/hold a nudge), never when genuinely BETTER. These
# constants define BOTH sides symmetrically and are read by BOTH surfaces so they always
# agree:
#   • REACTIVE  — integrations/google_health_sync.wearable_context (the `## WEARABLE` block)
#   • PROACTIVE — wearable_read.recovery_read → heartbeat._recovery_signal (`## RECOVERY`)
# "worse than baseline":  resting HR >= avg + RHR_WORSE_DELTA  OR  HRV <= avg * HRV_WORSE_RATIO.
# "better / strong recovery" mirrors it:  resting HR <= avg - RHR_BETTER_DELTA  OR
#   HRV >= avg * HRV_BETTER_RATIO  OR  last-night sleep >= avg * SLEEP_BETTER_RATIO
#   (with a GOOD_NIGHT_MIN absolute floor so a short night above a low baseline never counts).
# BETTER_RECOVERY_ENABLED gates ONLY the new positive/"strong recovery" framing; the worse
# side is untouched. Default ON, mirroring the other wearable gates. Fail-open: with no /
# stale wearable data neither side fires (behaviour identical to today).
BETTER_RECOVERY_ENABLED = os.getenv("BETTER_RECOVERY_ENABLED", "true").lower() == "true"
RECOVERY_RHR_WORSE_DELTA = int(os.getenv("RECOVERY_RHR_WORSE_DELTA", "4"))        # resting HR >= avg + this (bpm)
RECOVERY_RHR_BETTER_DELTA = int(os.getenv("RECOVERY_RHR_BETTER_DELTA", "4"))      # resting HR <= avg - this (bpm)
RECOVERY_HRV_WORSE_RATIO = float(os.getenv("RECOVERY_HRV_WORSE_RATIO", "0.85"))   # HRV <= avg * this
RECOVERY_HRV_BETTER_RATIO = float(os.getenv("RECOVERY_HRV_BETTER_RATIO", "1.15")) # HRV >= avg * this
RECOVERY_SLEEP_BETTER_RATIO = float(os.getenv("RECOVERY_SLEEP_BETTER_RATIO", "1.05"))  # sleep >= avg * this
RECOVERY_GOOD_NIGHT_MIN = int(os.getenv("RECOVERY_GOOD_NIGHT_MIN", "420"))        # absolute floor for a "good" night (min asleep)

# When ON, the TDEE activity multiplier prefers a trailing average of REAL wearable
# steps (wearable_read.recent_step_avg) over the static onboarding user.avg_steps,
# for users with a connected wearable and recent data. DEFAULT OFF: this changes
# users' calorie targets, so it stays off until the founder reviews and enables it.
# Fail-open — with the flag off, no wearable, or too few days it uses avg_steps
# exactly as today.
TDEE_WEARABLE_STEPS_ENABLED = os.getenv("TDEE_WEARABLE_STEPS_ENABLED", "false").lower() == "true"

# Prefer the MEASURED sleep/wake window (typical bed + wake hour from recent wearable
# sleep, via wearable_read.measured_sleep_window) over the static onboarding
# sleep_time/wake_time wherever the coach reasons about sleep/quiet hours: the heartbeat
# standing quiet-hours gate (#116) and the reactive late-hour "sleep-first" window (#141).
# Irregular sleepers drift far from what they typed at onboarding; a robust MEDIAN over
# their last ~10 nights tracks reality. Only REPLACES the hours fed into the SAME gates —
# never weakens a guardrail. ON by default, mirroring the other wearable gates. Fail-open:
# with GOOGLE_HEALTH_ENABLED off, not connected, or too few fresh nights it uses the static
# profile times EXACTLY as today. See wearable_read.measured_sleep_window.
MEASURED_SLEEP_WINDOW_ENABLED = os.getenv("MEASURED_SLEEP_WINDOW_ENABLED", "true").lower() == "true"

# Layered wake model (wake_model.py) — "when did they actually wake up TODAY?" with a
# precedence: observed ACTIVITY (an inbound text / tapback / a workout-card open, the
# phone-pickup signal — we have no app, so this is the closest thing to Apple Fitness's
# "you're up") → today's MEASURED wake from the watch (fresh + a real night, used in BOTH
# directions: earlier OR later than the profile) → the measured TYPICAL wake (#146) →
# the profile wake_time (fallback only, never nulled). Two consumers: the standing
# quiet-hours morning END (activity / measured_today REPLACE the end instead of only
# extending it) and the MORNING OPEN anchor (#156 — likewise both directions). Fail-open:
# flag off / no data / any error → every caller behaves byte-for-byte as today.
WAKE_MODEL_ENABLED = os.getenv("WAKE_MODEL_ENABLED", "true").lower() == "true"
# "Still up at 3am" is NOT a wake. Activity only counts as waking when its local hour is
# at/after this AND it is at least MIN_HOURS_AFTER_SLEEP after their sleep start (profile
# sleep_time, or the measured typical bedtime when the watch has one).
WAKE_DETECT_EARLIEST_LOCAL_HOUR = int(os.getenv("WAKE_DETECT_EARLIEST_LOCAL_HOUR", "5"))      # local hour floor
WAKE_DETECT_MIN_HOURS_AFTER_SLEEP = float(os.getenv("WAKE_DETECT_MIN_HOURS_AFTER_SLEEP", "3"))  # hours after bed
# Today's measured wake is a REAL-TIME signal only when the row was synced within this many
# hours of sleep_end (the sync re-stamps synced_at every ~30 min, so in practice the signal
# lives ~this long after the wake; after that the preserved #146/#156 fallbacks govern) and
# the sleep was a real night (>= MIN_SLEEP_MINUTES — naps never count as a wake).
WEARABLE_WAKE_FRESH_HOURS = float(os.getenv("WEARABLE_WAKE_FRESH_HOURS", "3"))                 # synced_at − sleep_end
WEARABLE_WAKE_MIN_SLEEP_MINUTES = int(os.getenv("WEARABLE_WAKE_MIN_SLEEP_MINUTES", "180"))     # exclude naps
# Layer 3b — the OBSERVED typical wake for people without a watch: the EARLIEST first plausible
# activity (still-up guard applied; samples before LATEST_LOCAL_HOUR only) over the last
# WINDOW_DAYS local days, at least MIN_DAYS of them (a first text is an upper bound on the wake —
# a student who texts between classes is held to his earliest, not his median). It only ever pushes the morning LATER than
# the profile wake (by at least MIN_SHIFT_MIN, capped at 14:00 like every late-wake extension).
# Live 2026-10-28 (user 77): stated wake 07:00, first texts 11:05 / 11:20 — the 7:29 briefing,
# the 8:00 gym ping and the 9:00 / 11:00 water GIFs all went out while he slept.
ACTIVITY_TYPICAL_WAKE_ENABLED = os.getenv("ACTIVITY_TYPICAL_WAKE_ENABLED", "true").lower() == "true"
ACTIVITY_WAKE_WINDOW_DAYS = int(os.getenv("ACTIVITY_WAKE_WINDOW_DAYS", "7"))
ACTIVITY_WAKE_MIN_DAYS = int(os.getenv("ACTIVITY_WAKE_MIN_DAYS", "2"))
ACTIVITY_WAKE_LATEST_LOCAL_HOUR = int(os.getenv("ACTIVITY_WAKE_LATEST_LOCAL_HOUR", "13"))
ACTIVITY_WAKE_MIN_SHIFT_MIN = int(os.getenv("ACTIVITY_WAKE_MIN_SHIFT_MIN", "45"))
# The program's standing "gym" ping (reminders.source='program') honours the quiet window like the
# water pings: lands at quiet-end + catch-up when that is within CATCHUP_MIN of its time, else that
# occurrence is skipped. User-asked reminders are never gated — they named the time.
PROGRAM_REMINDER_QUIET_GATE_ENABLED = os.getenv("PROGRAM_REMINDER_QUIET_GATE_ENABLED", "true").lower() == "true"
PROGRAM_REMINDER_QUIET_CATCHUP_MIN = int(os.getenv("PROGRAM_REMINDER_QUIET_CATCHUP_MIN", "90"))
# …and yields to a morning briefing that is still owed (live 2026-10-30, user 77: the quiet-gated
# "gym time" catch-up landed at quiet-end + 5 = 09:04, a `reminder` is a PROACTIVE type, so the
# anti-stack gate held every heartbeat tick for 180 min while the 90-min morning window closed —
# no briefing; same shape as the setup sweep on 2026-10-12 and the water GIF's first slot). While
# heartbeat._morning_open_signal still renders, the ping re-arms WAIT_MIN out instead of sending
# and marks itself held; the sent briefing (it names today's session) folds the HELD ping — today's
# occurrence is skipped. A ping that was never held (7:30 briefing, 8:00 "gym") is untouched. No
# briefing by the time the window closes → it fires inside the QUIET_CATCHUP_MIN lateness
# tolerance, else today's occurrence is skipped as noise. User-asked reminders never wait.
PROGRAM_REMINDER_YIELDS_TO_BRIEFING_ENABLED = os.getenv("PROGRAM_REMINDER_YIELDS_TO_BRIEFING_ENABLED", "true").lower() == "true"
PROGRAM_REMINDER_BRIEFING_WAIT_MIN = int(os.getenv("PROGRAM_REMINDER_BRIEFING_WAIT_MIN", "10"))
# A quiet-gated water slot re-arms to quiet-end + INTERVAL_GATE_CATCHUP_MIN when that comes before
# the next grid slot (off = the next grid slot, as before: the first slot of the day was always lost).
INTERVAL_QUIET_CATCHUP_ENABLED = os.getenv("INTERVAL_QUIET_CATCHUP_ENABLED", "true").lower() == "true"

# Surface a compact, advisory "ACTIVITY TODAY" block (today's steps + active minutes, and a
# coarse "notably active" flag) in build_loop_context so the coach acknowledges real
# movement and doesn't imply someone's been sedentary or over-nudge exercise when the watch
# shows they've clearly been moving. Advisory only. ON by default; fail-open (no wearable /
# no today row → inert, identical to today). See wearable_read.activity_context.
WEARABLE_ACTIVITY_CONTEXT_ENABLED = os.getenv("WEARABLE_ACTIVITY_CONTEXT_ENABLED", "true").lower() == "true"
WEARABLE_ACTIVE_STEPS_THRESHOLD = int(os.getenv("WEARABLE_ACTIVE_STEPS_THRESHOLD", "6000"))     # steps ≥ this → "notably active"
WEARABLE_ACTIVE_MINUTES_THRESHOLD = int(os.getenv("WEARABLE_ACTIVE_MINUTES_THRESHOLD", "30"))   # active min ≥ this → "notably active"

# Daily rhythm (rewrite/daily-rhythm/CHANGESPEC.md) — user 32: "check-ups are way too far
# apart". All five default OFF; flipped in prod after the deploy.
# MEAL GAP standing condition: an unlogged lunch at 2pm was never a reason to speak.
HEARTBEAT_MEAL_GAP_ENABLED = os.getenv("HEARTBEAT_MEAL_GAP_ENABLED", "false").lower() == "true"
# Gates only the every_hours affordance on set_reminder (water); the engine is inert without rows.
WATER_REMINDERS_ENABLED = os.getenv("WATER_REMINDERS_ENABLED", "false").lower() == "true"
# Interval (water) reminders respect the SAME quiet-hours + calendar-block gates the
# heartbeat applies to proactive nudges — a water ping fired at 3am and one mid-exam
# (live incidents). Explicit "remind me at HH:MM" rows always fire (the user asked).
# Protective by default; inert in tests because standing quiet is off there and no events exist.
WATER_REMINDER_GATES_ENABLED = os.getenv("WATER_REMINDER_GATES_ENABLED", "true").lower() == "true"
# Interval (water) gate v2 (live 2026-10-27, user 77: asked at 11:47, Phys 111A lab 12–7pm + a 7–8pm
# discussion → every 2h slot slid, first ping 9pm). Ongoing blocks only (no 90-min lookahead); a block
# ≥ LONG_BLOCK_MIN doesn't gate; an exam title always does; a gated ping re-arms to block end +
# CATCHUP_MIN instead of the next grid slot; a ping deferred MAX_DEFER_H hours fires through a short block.
INTERVAL_GATE_V2_ENABLED = os.getenv("INTERVAL_GATE_V2_ENABLED", "true").lower() == "true"
# A standing water ping does not land mid-conversation: with a text from them in the last
# WATER_LIVE_CONVERSATION_MIN minutes it waits until the conversation has been quiet that long, then lands
# (production 2026-12-04, user 51: the GIF arrived one minute after an angry text). It slides, never drops.
WATER_LIVE_CONVERSATION_GATE_ENABLED = os.getenv("WATER_LIVE_CONVERSATION_GATE_ENABLED", "false").lower() == "true"
WATER_LIVE_CONVERSATION_MIN = int(os.getenv("WATER_LIVE_CONVERSATION_MIN", "15"))
INTERVAL_GATE_LONG_BLOCK_MIN = int(os.getenv("INTERVAL_GATE_LONG_BLOCK_MIN", "120"))
INTERVAL_GATE_CATCHUP_MIN = int(os.getenv("INTERVAL_GATE_CATCHUP_MIN", "5"))
INTERVAL_GATE_MAX_DEFER_H = float(os.getenv("INTERVAL_GATE_MAX_DEFER_H", "4"))
# The exam gate reads a block's title the way the schedule does (schedule._is_deadline: a class-type
# title with a "(friday = quiz)" note is an exam only on that weekday) instead of a bare keyword regex.
# Live 2026-10-28 (user 51): "cs70 Discussion (friday = quiz)" gated a Wednesday water ping as an exam.
EXAM_GATE_TITLE_AWARE_ENABLED = os.getenv("EXAM_GATE_TITLE_AWARE_ENABLED", "true").lower() == "true"
# Quiet = sleep-30min .. wake+15min from the user's own 'HH:MM' profile times, else the global window.
QUIET_HOURS_FROM_PROFILE_ENABLED = os.getenv("QUIET_HOURS_FROM_PROFILE_ENABLED", "false").lower() == "true"
# MORNING OPEN / EVENING CLOSE standing conditions: the rhythm the disabled legacy briefings left behind.
HEARTBEAT_RHYTHM_ENABLED = os.getenv("HEARTBEAT_RHYTHM_ENABLED", "false").lower() == "true"
# set_checkin_level tool: "text me more" / "chill with the texts" becomes a code-enforced cap, not a said ok.
SET_CHECKIN_LEVEL_TOOL_ENABLED = os.getenv("SET_CHECKIN_LEVEL_TOOL_ENABLED", "false").lower() == "true"
# pause_training: "sick" / "travelling" / "exam week" → users.training_paused_until; the RSF beats, the
# program's gym ping and the TRAINING GAP nudge hold until it lapses (training_pause.py).
PAUSE_TRAINING_TOOL_ENABLED = os.getenv("PAUSE_TRAINING_TOOL_ENABLED", "true").lower() == "true"
# Water-reminder OFFER (water_offer.py): the one-line, once-only "want water pings? yes or no"
# after the kickoff (new users) and on a guarded sweep (existing users); the reply is
# handled in code. Founder 2026-09-22: users can't ask for a feature they've never heard of.
WATER_OFFER_ENABLED = os.getenv("WATER_OFFER_ENABLED", "false").lower() == "true"
# A yes/no to the offer with MORE in the same text ("yeah sure. I'm pretty sick at the moment…", live
# 2026-10-28 user 80): the yes is answered in code and the rest still runs as the turn's inbound.
WATER_OFFER_REMAINDER_ENABLED = os.getenv("WATER_OFFER_REMAINDER_ENABLED", "true").lower() == "true"
WATER_OFFER_REMAINDER_MIN_WORDS = int(os.getenv("WATER_OFFER_REMAINDER_MIN_WORDS", "3"))
# A text logged BEFORE the offer went out can't be its answer (live 2026-10-17, user 40).
WATER_OFFER_PREDATES_GUARD_ENABLED = os.getenv("WATER_OFFER_PREDATES_GUARD_ENABLED", "true").lower() == "true"
# Water-break GIF (water_gif.py, founder 2026-10-26: "replace the boring drink-water text
# with a cute gif"): the standing water ping goes out as a loop of the coach's character
# (static/water/*.gif, rotated per fire) instead of a model-composed line — iMessage via
# the sidecar's /send-attachment, SMS via Twilio MMS. GIF alone, no caption. The plain
# line is the fallback whenever the file doesn't land. OFF until the sidecar build with
# /send-attachment is deployed.
WATER_GIF_ENABLED = os.getenv("WATER_GIF_ENABLED", "false").lower() == "true"
# The "sip before bed" loop (water-04-sleepy-stretch.gif, captioned so in #270) only in the last
# BED_WINDOW_H hours before the user's sleep_time (after 21:00 local without one). Live 2026-10-28:
# it went out at 17:05 (user 51) and 17:01 (user 77).
WATER_GIF_BED_WINDOW_ENABLED = os.getenv("WATER_GIF_BED_WINDOW_ENABLED", "true").lower() == "true"
WATER_GIF_BED_WINDOW_H = int(os.getenv("WATER_GIF_BED_WINDOW_H", "3"))
# Photon's ambiguous 502 on /send-attachment ("dispatch may have completed") usually means the GIF
# landed: count it as sent and send no text (live 2026-10-28 08:01, user 53: GIF + "water" double).
WATER_GIF_AMBIGUOUS_AS_SENT_ENABLED = os.getenv("WATER_GIF_AMBIGUOUS_AS_SENT_ENABLED", "true").lower() == "true"
# Public base Twilio fetches the MMS media from. Empty → INTEGRATIONS_BASE_URL.
WATER_GIF_BASE_URL = os.getenv("WATER_GIF_BASE_URL", "")
# Which stickers a water ping draws from (water_gif._pool). "sketch" = the hand-drawn GIF loops
# (static/water/*.gif) — the default, so deploying the polished set changes nothing by itself.
# "polished" = the polished animated-PNG set (static/water/polished/*.png: ring, porthole, ripple,
# glass, type, logo drip, 3D figure — founder 2026-11-05: 60% size, fully transparent, "i like
# them all") for iMessage users; SMS users keep the GIFs (an MMS flattens the animation and the
# alpha). "both" = one shuffle over the two. "clay" = the final mascot, the clay figure
# (static/water/clay/: sip, bottle, thirsty, sleepy — founder 2026-11-29: "update them with how
# our actual final mascot design looks like"), as animated PNGs for iMessage and GIFs for SMS, and
# nothing else: the sketch loops and the polished set's 3D ball are the OLD mascot. Names join
# with "+": "clay+polished" = the clay four plus the polished six that are not a mascot.
WATER_STICKER_SET = os.getenv("WATER_STICKER_SET", "sketch").strip().lower()
# Card setup step at onboarding completion (workouts/card_setup.py): the extension
# framing (an iMessage extension like GamePigeon, not an app), their first card sent
# right then so the install happens at home, and a one-time tour of the card. When ON,
# the water offer leaves the kickoff and arrives via its sweep (~30 min after the
# conversation goes quiet) so only one code-answered question holds the floor.
CARD_SETUP_ENABLED = os.getenv("CARD_SETUP_ENABLED", "false").lower() == "true"
# The first card at workout time goes out by itself (founder 2026-12-27, user 133: eight texts and the card landed in
# 20 seconds while he stood in the gym: the two add-on lines, a two-bubble note with a form video, the card, the
# layout line, then the coach's own two bubbles saying the same numbers). With this on, nothing is texted before or
# after a first card; the coach's reply is the only words, and its tool result says what the person has not been told
# (first card, where the weights came from, that the card is an add-on one tap installs). Later cards are unchanged.
# The at-home setup card and a blank card are unchanged too.
FIRST_CARD_ALONE_ENABLED = os.getenv("FIRST_CARD_ALONE_ENABLED", "true").lower() == "true"
# Setup sequence (setup_sequence.py, founder 2026-10-09): after the summary and the rundown,
# the rest of setup goes out ONE step at a time — the connect offers (calendar, bcourses,
# wearable) first, the first card LAST — each step when the previous one was answered or
# the conversation went quiet for SETUP_STEP_QUIET_MINUTES; on their next text while
# engaged, or from the 10-min sweep inside the heartbeat's guardrails. Inside
# SETUP_WINDOW_HOURS of completion the connect offers don't wait a day. A workout ask at
# any point sends the card right then (the onboarding early exit / the start tool).
SETUP_SEQUENCE_ENABLED = os.getenv("SETUP_SEQUENCE_ENABLED", "true").lower() == "true"
# The setup sweep yields while the morning briefing is still owed (live 2026-10-12, user 50
# day two: water offer at wake+23 → proactive_stack on every tick → no briefing).
SETUP_SEQUENCE_YIELDS_TO_BRIEFING = os.getenv("SETUP_SEQUENCE_YIELDS_TO_BRIEFING", "true").lower() == "true"
# A setup step (the connect menu, the water offer) is not sent right after a reply that ends on a question
# (setup_sequence.on_inbound). Off = it can follow any reply.
SETUP_STEP_WAITS_FOR_ANSWER = os.getenv("SETUP_STEP_WAITS_FOR_ANSWER", "true").lower() == "true"
# The connect menu ("Want to connect any of these?") is the coach's to send (setup_sequence.send_setup_menu): the coach
# is shown that it has not gone yet and sends it right after a reply of its choosing; code no longer puts it behind
# a reply on its own, and the sweep sends it once the thread has been quiet for SETUP_MENU_QUIET_MINUTES.
# Production 2026-12-26 (user 134): the poll landed a second after "Where does 100 come from for you?".
# Off = code sends it after the first reply that does not ask anything, as before.
SETUP_MENU_COACH_TIMED_ENABLED = os.getenv("SETUP_MENU_COACH_TIMED_ENABLED", "true").lower() == "true"
SETUP_MENU_QUIET_MINUTES = int(os.getenv("SETUP_MENU_QUIET_MINUTES", "30"))
# Founder 2026-12-28: "a good time to send it is whether they finished set up and theyve got quiet, then you the ai can
# follow up a casual suggestion/offer" and, of replacing code's own sends with that, "yeah". On: the check-in is shown
# what setup they have not done yet once they have gone quiet (heartbeat._setup_offer_signal) and may offer one thing
# in a line; the setup sweep no longer sends the poll by itself (SETUP_MENU_SWEEP_ENABLED off).
SETUP_OFFER_IN_CHECKIN_ENABLED = os.getenv("SETUP_OFFER_IN_CHECKIN_ENABLED", "true").lower() == "true"
SETUP_OFFER_DAYS = int(os.getenv("SETUP_OFFER_DAYS", "3"))
SETUP_MENU_SWEEP_ENABLED = os.getenv("SETUP_MENU_SWEEP_ENABLED", "false").lower() == "true"
# A tapback on the coach's message advances the setup sequence like a text would (live
# 2026-10-13: 👍 on "connected…" → nothing until quiet hours ended).
SETUP_ADVANCES_ON_REACTION = os.getenv("SETUP_ADVANCES_ON_REACTION", "true").lower() == "true"
SETUP_WINDOW_HOURS = int(os.getenv("SETUP_WINDOW_HOURS", "48"))
SETUP_STEP_QUIET_MINUTES = int(os.getenv("SETUP_STEP_QUIET_MINUTES", "20"))
# The water yes/no is a SETUP STEP (founder 2026-10-09: "quick yes or no, before the card"):
# setup_sequence sends it after the connect offers and before the first card. The hold-off
# below is a knob for existing users only (0 = none).
WATER_OFFER_MIN_HOURS_ONBOARDED = int(os.getenv("WATER_OFFER_MIN_HOURS_ONBOARDED", "0"))
# The wearable (Fitbit / Pixel Watch via Google Health) is NOT offered proactively until
# Google approves the API (founder 2026-10-09). Existing connections keep working
# (GOOGLE_HEALTH_ENABLED); this gates only the first offer and the rundown line.
GOOGLE_HEALTH_OFFER_ENABLED = os.getenv("GOOGLE_HEALTH_OFFER_ENABLED", "false").lower() == "true"

# STOP opt-out (iMessage — SMS is Twilio/carrier-handled). Deliberately high-friction to
# avoid ACCIDENTAL opt-outs losing a user: the trigger is "STOP" or "UNSUBSCRIBE" as the
# WHOLE message (any case, period optional — founder 2026-09-23: the confirmation step is
# the buffer), which then sends a confirmation; only a second STOP actually opts out. "pause" takes a few days off instead. Any inbound
# resumes an opted-out or paused user. Ships flag-gated OFF. See optout.py.
STOP_OPTOUT_ENABLED = os.getenv("STOP_OPTOUT_ENABLED", "false").lower() == "true"
STOP_PAUSE_DAYS = int(os.getenv("STOP_PAUSE_DAYS", "4"))
# "I want to opt out of this service" gets the same confirmation as STOP (optout.is_plain_request). Off = only the
# whole-message STOP / UNSUBSCRIBE, as before.
STOP_PLAIN_WORDS_ENABLED = os.getenv("STOP_PLAIN_WORDS_ENABLED", "true").lower() == "true"
# Decide-call output ceiling — SEPARATE from MAX_RESPONSE_TOKENS (the SMS reply
# governor). One decide turn spends adaptive-thinking tokens + the send_text/
# stay_silent tool JSON (message included) + any inline-search reasoning against a
# single output budget; at 400 a long-reasoning tick truncated mid-decision and
# logged as "no message composed" (Aug 6 prod). Same lesson, same sizing as
# AGENT_LOOP_MAX_TOKENS — output is cheap relative to a silently dropped tick,
# and the ceiling only bills what's actually generated.
HEARTBEAT_DECIDE_MAX_TOKENS = int(os.getenv("HEARTBEAT_DECIDE_MAX_TOKENS", "8000"))
HEARTBEAT_RECENT_TICKS = 8             # tick decisions fed into the next tick (anti-repetition)
HEARTBEAT_TICK_HISTORY_DATED_ENABLED = os.getenv("HEARTBEAT_TICK_HISTORY_DATED_ENABLED", "true").lower() == "true"
# One last message, then silence (gone_quiet.py; founder 2026-12-08). Someone who finished setup, has not
# texted in GONE_QUIET_AFTER_DAYS and has had GONE_QUIET_MIN_UNANSWERED texts the coach started since gets one
# last text, written by the coach, and then nothing the coach starts until they text again.
LAST_MESSAGE_THEN_SILENCE_ENABLED = os.getenv("LAST_MESSAGE_THEN_SILENCE_ENABLED", "false").lower() == "true"
GONE_QUIET_AFTER_DAYS = int(os.getenv("GONE_QUIET_AFTER_DAYS", "21"))
GONE_QUIET_MIN_UNANSWERED = int(os.getenv("GONE_QUIET_MIN_UNANSWERED", "6"))
# Someone who went quiet and did not answer "still want these?" has their repeating pings stopped, and is told
# (quiet_pings.py; founder 2026-12-12: "it should stop them and tell them that"). The ask still goes first, past
# REMINDER_MAX_QUIET_DAYS; QUIET_PINGS_STOP_AFTER_ASK_DAYS later with nothing from them, one text says the pings
# are stopped and that a text brings them back. QUIET_PINGS_ASK_FIRST off: no ask, stopped and told at the limit.
QUIET_PINGS_STOP_ENABLED = os.getenv("QUIET_PINGS_STOP_ENABLED", "false").lower() == "true"
# 1 day (founder 2026-12-12: "waiting 2 days after asking is too long, make it 1 day").
QUIET_PINGS_STOP_AFTER_ASK_DAYS = float(os.getenv("QUIET_PINGS_STOP_AFTER_ASK_DAYS", "1"))
QUIET_PINGS_ASK_FIRST = os.getenv("QUIET_PINGS_ASK_FIRST", "true").lower() == "true"
# The coach can move, skip or hold any text that goes out on a clock (ping_control.py; founder 2026-12-08: "the ai
# should have control over all pings that are hard set"). update_reminder gains `once` (next occurrence only) and a
# standing `time` / `days`; hold_texts holds check-ins, briefings, recaps, follow-ups and reminders until a time.
COACH_MOVES_PINGS_ENABLED = os.getenv("COACH_MOVES_PINGS_ENABLED", "false").lower() == "true"
# How long they have been up, for check-ins (asleep_fact.py; founder 12-08 "we have to be careful on the
# execution"). A fact for the coach, never a block. Off: nothing shown, would-have-shown ticks logged as
# ASLEEP_FACT_SHADOW.
PROBABLY_ASLEEP_FACT_ENABLED = os.getenv("PROBABLY_ASLEEP_FACT_ENABLED", "false").lower() == "true"
# Someone who moved to iMessage AFTER setup never met the workout card: the card step only runs on iMessage, and
# their setup ran on SMS. Production 2026-12-08 (user 110): moved Monday, trained Tuesday with no card, and the
# founder sent the extension line and the card by hand that night. On: the first calm moment after the move, code
# sends that line and the card, once (setup_sequence.late_card_due).
CARD_AFTER_MOVE_ENABLED = os.getenv("CARD_AFTER_MOVE_ENABLED", "false").lower() == "true"
# One full recap a day (day_recap.py; founder 2026-12-08: "make the recap better (food, workouts, everything) while
# also getting rid of the later recap"). The coach gets a recap_day tool that hands it the whole day; calling it
# counts as today's recap, so the automatic nightly one stays home. The nightly line reads the same facts.
DAY_RECAP_ENABLED = os.getenv("DAY_RECAP_ENABLED", "false").lower() == "true"
# The automatic nightly text in the same labelled layout (FOOD / TRAINING / ALSO / TOMORROW) instead of one line;
# the week card still follows. Needs DAY_RECAP_ENABLED. Founder 2026-12-10: "did we ever finish the recap ... work".
NIGHTLY_RECAP_LAYOUT_ENABLED = os.getenv("NIGHTLY_RECAP_LAYOUT_ENABLED", "false").lower() == "true"
# A text that reports data (a meal log with its numbers, a correction, a schedule, reminders set) is laid out like
# the recap: labelled lines the coach writes, rendered as bold-capital labels and bullets (data_layout.py). Founder
# 2026-12-10: "this should also be the default formatting for log texts and stuff like that."
DATA_TEXT_LAYOUT_ENABLED = os.getenv("DATA_TEXT_LAYOUT_ENABLED", "false").lower() == "true"
# Anti-STACK window (guardrail): within this many minutes of an unanswered proactive
# nudge, don't send a second one. Clears on time-elapse (no user reply needed) — the
# fix for the unanswered_gap deadlock. Only proactive (heartbeat) outbounds count;
# reactive replies never gate initiation. See rewrite/heartbeat-calibration.
HEARTBEAT_STACK_WINDOW_MINUTES = int(os.getenv("HEARTBEAT_STACK_WINDOW_MINUTES", "180"))
# Stale-tick skip (stale_skip.py, 2026-10-05). Prod read: 90% of model ticks had nothing
# new since the previous tick and re-derived "already sent X today" at full Opus cost
# (~$3.76 per spoken text). The skip is a CODE rule, narrower than "nothing new": same
# state fingerprint as the last real (silent) decision, nothing landed since, no code
# gate in between, under the floor, no model recheck due. SHADOW records the verdict on
# every tick but still runs the model (HEARTBEAT_STALE_SHADOW_MISS = the false-negative
# audit); ENABLED actually skips. Ships shadow-on / skip-off — flip after a clean week.
HEARTBEAT_STALE_SKIP_SHADOW = os.getenv("HEARTBEAT_STALE_SKIP_SHADOW", "true").lower() == "true"
HEARTBEAT_STALE_SKIP_ENABLED = os.getenv("HEARTBEAT_STALE_SKIP_ENABLED", "false").lower() == "true"
# The floor: a real evaluation at least this often regardless — a trigger the
# fingerprint misses costs at most this delay, never a lost text.
HEARTBEAT_STALE_MAX_HOURS = float(os.getenv("HEARTBEAT_STALE_MAX_HOURS", "3"))
# Dormant-user backoff (stale_skip.backoff_verdict, 2026-10-22). After 13 days of the
# stale rule, users quiet ≥7 days were still 55% of model runs (the daypart bands re-open
# the question ~5×/day) but 41% of texts — the model re-judging "ghosted, hold". The
# backoff is a dormancy-dependent floor that ignores the fingerprint: quiet ≥N days →
# at most one model look per H hours unless they ENGAGE (inbound/tapback/card open or a
# logged meal/workout/weigh-in/calendar/wearable change — our own outbound pings don't
# count). Same shadow→enable rollout as the stale rule.
HEARTBEAT_BACKOFF_SHADOW = os.getenv("HEARTBEAT_BACKOFF_SHADOW", "true").lower() == "true"
HEARTBEAT_BACKOFF_ENABLED = os.getenv("HEARTBEAT_BACKOFF_ENABLED", "false").lower() == "true"
# "days:hours,days:hours" ascending. 7:10 = morning + evening look; 14:20 = one look a
# day, landing on the first tick after quiet hours.
HEARTBEAT_BACKOFF_TIERS = os.getenv("HEARTBEAT_BACKOFF_TIERS", "7:10,14:20")
# Addendum (post-burn-in): ON for burn-in, deliberately — proactive search is part
# of the product claim burn-in exists to validate (a coach that can check hours/
# availability before texting). The managed risk is search UN-BUDGETED, not search
# itself: HEARTBEAT_SEARCH_MAX_PER_DAY below is the code-enforced cap. This flag
# stays the kill switch — false fully disables the tool regardless of budget.
# Reactive search (WEB_SEARCH_TOOL_ENABLED) is separate.
HEARTBEAT_WEB_SEARCH = os.getenv("HEARTBEAT_WEB_SEARCH", "true").lower() == "true"
# Searched TICKS (model actually invoked search) per user-local day — spend, not
# availability; an offered-but-unused tool costs nothing. Enforced in code before
# the tool is offered (guardrail class, like quiet-hours/daily-budget — never a
# prompt rule). At/over budget the tick still runs without the tool; search
# scarcity never suppresses a message. Count derives from HeartbeatTick.search_used
# over timefmt.local_day_bounds (no denormalized counter to drift).
HEARTBEAT_SEARCH_MAX_PER_DAY = int(os.getenv("HEARTBEAT_SEARCH_MAX_PER_DAY", "3"))

# ─── Calendar assistant (proactive, cross-domain; READ-ONLY on calendar data) ──
# Turns the passive Event calendar (gcal / bcourses / canvas / model) into proactive
# heartbeat material. Every piece below is a heartbeat standing-condition / _proactive_
# context addition weighed by the SAME decide() call and routed through the SAME
# guardrail_reason (daily cap, quiet hours, anti-stack, in_class, calendar_block) —
# there is no second scheduler and no new send path. All read-only on the Event store:
# nothing here writes an event or touches the gcal/bcourses/canvas SYNC path or the
# google_health WRITE path. Fail-open: any error or missing calendar data → the signal
# is None / empty and the tick is byte-for-byte what it is today. ON by default,
# mirroring the other heartbeat gates (HEARTBEAT_WEARABLE_AWARE_ENABLED etc.).
# CALENDAR_ASSISTANT_ENABLED is the master kill switch; each feature also has its own.
CALENDAR_ASSISTANT_ENABLED = os.getenv("CALENDAR_ASSISTANT_ENABLED", "true").lower() == "true"
# Feature 1 — deadline radar: surface upcoming deadlines + clusters into context.
CALENDAR_DEADLINE_RADAR_ENABLED = os.getenv("CALENDAR_DEADLINE_RADAR_ENABLED", "true").lower() == "true"
# Feature 2 — schedule-aware training: surface free_blocks as candidate gym windows,
# and on high_load ease intensity + hold demanding training-gap nudges (soft gate).
CALENDAR_SCHEDULE_TRAINING_ENABLED = os.getenv("CALENDAR_SCHEDULE_TRAINING_ENABLED", "true").lower() == "true"
# Feature 3 — exam/deadline-aware tone + recovery: on high_load, prioritise sleep,
# soften accountability, offer stress/recovery support (combines with _recovery_signal).
CALENDAR_HIGH_LOAD_TONE_ENABLED = os.getenv("CALENDAR_HIGH_LOAD_TONE_ENABLED", "true").lower() == "true"
# Feature 4 — daily briefing: a concise morning rundown (classes + due dates + a
# suggested gym window + nutrition status) extending the existing MORNING OPEN condition.
CALENDAR_DAILY_BRIEFING_ENABLED = os.getenv("CALENDAR_DAILY_BRIEFING_ENABLED", "true").lower() == "true"
# The morning briefing is owed, not optional, for anyone who has texted in the last BRIEFING_OWED_DAYS days
# (heartbeat._morning_open_signal). Production 2026-12-05: someone quiet for 44 hours got no briefing because the
# coach judged it "would just get in the way", and the first text of her day was a water GIF. Longer silence keeps
# today's weekly-nudge behaviour. Off = the coach decides, as before.
BRIEFING_OWED_ENABLED = os.getenv("BRIEFING_OWED_ENABLED", "false").lower() == "true"
BRIEFING_OWED_DAYS = int(os.getenv("BRIEFING_OWED_DAYS", "7"))
# Feature 5 — meal timing around schedule: when back-to-back blocks leave no eating gap.
CALENDAR_MEAL_TIMING_ENABLED = os.getenv("CALENDAR_MEAL_TIMING_ENABLED", "true").lower() == "true"
# Feature 6 — deadline-driven reminders: let the coach OFFER to remind/block study time
# (set via the existing reminders mechanism; offer only, never an auto-spam).
CALENDAR_DEADLINE_REMINDERS_ENABLED = os.getenv("CALENDAR_DEADLINE_REMINDERS_ENABLED", "true").lower() == "true"
# Tunables (guardrail class where relevant — the cluster/exam windows).
CALENDAR_FREE_BLOCK_MIN_MINUTES = int(os.getenv("CALENDAR_FREE_BLOCK_MIN_MINUTES", "60"))   # min gap = candidate window
CALENDAR_FREE_BLOCK_HORIZON_HOURS = int(os.getenv("CALENDAR_FREE_BLOCK_HORIZON_HOURS", "36"))  # today + tomorrow
CALENDAR_DEADLINE_DAYS = int(os.getenv("CALENDAR_DEADLINE_DAYS", "14"))                     # deadline_items horizon
CALENDAR_HIGH_LOAD_HOURS = int(os.getenv("CALENDAR_HIGH_LOAD_HOURS", "48"))                 # exam/cluster window
CALENDAR_HIGH_LOAD_CLUSTER = int(os.getenv("CALENDAR_HIGH_LOAD_CLUSTER", "3"))              # N deadlines in-window = dense
# Eating-gap threshold for meal-timing: a run of back-to-back blocks longer than this
# with no free gap ≥ the free-block minimum means "eat before it".
CALENDAR_MEAL_TIMING_BLOCK_HOURS = float(os.getenv("CALENDAR_MEAL_TIMING_BLOCK_HOURS", "3.5"))
# Recent-training guard for the free-window signal: if the user completed a workout within
# this many hours, the open windows are surfaced as study/rest/eating time only — the coach
# must NOT invite another training session the same day (live 2026-09-30: morning briefing
# suggested "hit legs" the morning after a full legs session ~14h earlier).
CALENDAR_RECENT_TRAIN_HOURS = int(os.getenv("CALENDAR_RECENT_TRAIN_HOURS", "20"))
# Heartbeat HARD gate for a connected-calendar block: "class is about to start" — only a
# block ongoing or starting within this many minutes blocks a proactive tick. Longer
# horizons are the free-window planner's job (schedule.free_blocks), not a block: with
# the old 90-min default every free gap on a college day (classes every ~90 min) was
# "within 90 min of a class" and the whole day was starved (live 2026-10-01, user 31:
# every tick 12:04→18:04 guardrail:calendar_block, no morning briefing). The function's
# own default is unchanged — reminders.py keeps its wider horizon.
CALENDAR_HARD_BLOCK_MINUTES = int(os.getenv("CALENDAR_HARD_BLOCK_MINUTES", "20"))
# Founder 2026-12-28: "its time to get rid of blockers such as classes and whatnot, except for like the sleep ones and
# stuff" and, of the principle that code only holds a text for sleep and for what the person said: "i agree". On: a class
# now or starting soon no longer holds a check-in (heartbeat.guardrail_reason in_class / calendar_block) or a water
# ping (reminders._interval_gate calendar_block / exam); the check-in is shown it as a fact (ON THEIR CALENDAR NOW)
# and weighs it. Off puts both rules back. Everything else (sleep, their own holds, a live conversation, an open
# workout, gone quiet, the daily cap, the unanswered-check-in rule) is unchanged.
SCHEDULE_IS_A_FACT_ENABLED = os.getenv("SCHEDULE_IS_A_FACT_ENABLED", "true").lower() == "true"
SCHEDULE_FACT_SOON_MINUTES = int(os.getenv("SCHEDULE_FACT_SOON_MINUTES", "60"))
# Setup's own card step (setup_sequence._code_sends_card): code sending the first card on a sweep. Founder 2026-12-28:
# "i agree we should take it out and get rid of it." Off: the card goes when they ask or when the coach sends it.
SETUP_SENDS_CARD_ENABLED = os.getenv("SETUP_SENDS_CARD_ENABLED", "false").lower() == "true"
# Morning-briefing guarantee: while a MORNING OPEN is still owed today (inside the
# after-wake window, nobody has texted since they woke), the "class SOON" calendar gate
# does not block the tick — a 2-line brief before class is exactly what the user wants.
# Never bypasses in_class (provably mid-class) or any earlier gate (quiet hours, daily
# cap, active conversation, anti-stack).
CALENDAR_BRIEFING_GUARANTEE_ENABLED = os.getenv("CALENDAR_BRIEFING_GUARANTEE_ENABLED", "true").lower() == "true"
# Briefing completeness (live 2026-10-02): the morning material carried "Weather: 69° &
# overcast…" every day for a week and the model dropped it 100% of the time (0 of 8
# briefings) — it read the line as background colour. With this on, the briefing tick
# checks the SENT text: if neither the temperature number nor the condition word made it
# in, a compact weather clause is prepended to the first message. Only the morning-open
# briefing tick, never any other heartbeat; fail-open (any error → the model's text as-is).
# Every dropped material item (weather / due_today / due_soon / gym_window / nutrition) is
# also logged as BRIEFING_DROPPED_ITEM so a drop can't go unnoticed for a week again.
BRIEFING_WEATHER_GUARANTEE_ENABLED = os.getenv("BRIEFING_WEATHER_GUARANTEE_ENABLED", "true").lower() == "true"
# The briefing tells them to drink a big glass of water first thing (founder 2026-10-29) — briefing
# MATERIAL right after the weather, in the model's own varied words; a dropped line gets a short
# code fallback on the first bubble. And that line IS the day's first water ping: a sent briefing
# folds the pending first interval (water GIF) slot into the next one, so the GIF at wake+15 and the
# briefing at wake+30 don't nag twice in one morning.
BRIEFING_WATER_ENABLED = os.getenv("BRIEFING_WATER_ENABLED", "true").lower() == "true"
BRIEFING_WATER_FOLDS_FIRST_PING_ENABLED = os.getenv("BRIEFING_WATER_FOLDS_FIRST_PING_ENABLED", "true").lower() == "true"
# The user texts first in the morning (live 2026-10-29, user 77: "Good morning" at 08:44,
# earlier than the late-wake hold expected): the heartbeat's morning open is then never owed —
# their text, and the reply to it, count as "talked since they woke" — and the briefing is
# simply lost for the day. With this on, the reactive turn that answers the day's first text
# inside the morning window carries the briefing material + instruction, so the REPLY is the
# briefing (one message, no greeting-then-briefing double text); the same send-time check as
# the tick (weather / water / due-today guarantees) runs on it and it folds the first water
# ping. Only while the coach has said nothing since they woke, only before the latest-hour cap
# (an afternoon first text is not a morning), never mid-setup. Fail-open: any error → no block.
REACTIVE_MORNING_BRIEFING_ENABLED = os.getenv("REACTIVE_MORNING_BRIEFING_ENABLED", "true").lower() == "true"
REACTIVE_BRIEFING_LATEST_LOCAL_HOUR = int(os.getenv("REACTIVE_BRIEFING_LATEST_LOCAL_HOUR", "13"))

# Phase 5 — nightly consolidation + episodic digest. The first writers to memory
# NOT triggered by a user turn, so every knob below is a guardrail against silent
# cross-night drift. All default off/safe.
CONSOLIDATION_ENABLED = os.getenv("CONSOLIDATION_ENABLED", "false").lower() == "true"
CONSOLIDATION_STALE_DAYS = int(os.getenv("CONSOLIDATION_STALE_DAYS", "30"))  # never-used non-safety fact older than this -> close
CONSOLIDATION_MAX_DELTA_FRACTION = float(os.getenv("CONSOLIDATION_MAX_DELTA_FRACTION", "0.5"))  # a run removing >this fraction of valid entries ABORTS
CONSOLIDATION_HOUR = int(os.getenv("CONSOLIDATION_HOUR", "4"))               # nightly run hour, off-peak (Pacific; single-tz base)
CONSOLIDATION_MODEL = HAIKU_MODEL                                            # coaching-summary refresh (cheap)
# Episodic digest — a cheap dated prose note of non-fitness life context when a
# conversation goes quiet. Raw material for heartbeat follow-ups; distinct from the
# watermark summarizer (which owns coaching decisions).
EPISODIC_ENABLED = os.getenv("EPISODIC_ENABLED", "false").lower() == "true"
EPISODIC_QUIET_MINUTES = int(os.getenv("EPISODIC_QUIET_MINUTES", "90"))      # conversation "quiet" threshold (the trigger)
EPISODIC_SWEEP_MINUTES = int(os.getenv("EPISODIC_SWEEP_MINUTES", "30"))      # how often the sweep looks for quiet convos
EPISODIC_MODEL = HAIKU_MODEL                                                 # cheap digest pass
EPISODIC_RECENT_DAYS = int(os.getenv("EPISODIC_RECENT_DAYS", "5"))          # window recent_episodic() surfaces into context
EPISODIC_MIN_MESSAGES = int(os.getenv("EPISODIC_MIN_MESSAGES", "4"))        # don't digest a trivial 1-2 line exchange

# ─── Photon / iMessage channel (PHOTON_MIGRATION_HANDOFF_v2) ──────────────────
# Two kill switches, both default OFF so the seam ships dark and is flipped
# deliberately (playbook §IV):
#   IMESSAGE_CHANNEL_ENABLED    — sms.send_sms may route a user whose
#       preferred_channel='imessage' through the sidecar. Off → everyone is SMS,
#       whatever preferred_channel says.
#   PHOTON_PROVISIONING_ENABLED — start_onboarding registers the new user with
#       the Spectrum users API (the Free/Pro allowlist) and flips their
#       preferred_channel. Off → no call; users stay SMS.
IMESSAGE_CHANNEL_ENABLED = os.getenv("IMESSAGE_CHANNEL_ENABLED", "false").lower() == "true"
PHOTON_PROVISIONING_ENABLED = os.getenv("PHOTON_PROVISIONING_ENABLED", "false").lower() == "true"
# iMessage-first signup (2026-09-14): when /signup could mint an opt-in link the
# hook is NOT sent right away — the site shows "Text me on iMessage" (their first
# blue text triggers the hook there) and "I don't have an iPhone" (hook by SMS).
# If they do neither for this many minutes, the hook goes by SMS with the link.
ONBOARDING_HOOK_FALLBACK_MINUTES = int(os.getenv("ONBOARDING_HOOK_FALLBACK_MINUTES", "10"))
# Live sign-ups (founder, 2026-10-15): the site's "text cued" chat posts to /waitlist
# (the route name is historical) and gets a LIVE account — row active, activated_at
# stamped, and the coach's first text goes out by the same iMessage-first rules as
# /signup (first blue text / "no iPhone" / fallback). Off → the 2026-09-19 waitlist:
# pending row, one holding line when they text, admin activates from /admin.
# Rollback = LIVE_SIGNUPS_ENABLED=false in Railway; nothing else changes.
LIVE_SIGNUPS_ENABLED = os.getenv("LIVE_SIGNUPS_ENABLED", "true").lower() == "true"
# A question typed into the sign-up NAME field ("Where do I put the referral code" → name 'Where', live
# 2026-10-28 user 85) is refused with a hint about where the code goes.
SIGNUP_NAME_SANITY_ENABLED = os.getenv("SIGNUP_NAME_SANITY_ENABLED", "true").lower() == "true"
# Sign-up abuse ceilings (2026-10-16, after the launch-night probe showed the per-IP
# limiter keying on Railway's edge hop — request_ip.py). Both are flask-limiter rate
# strings; the decorators read them from config per request, so a Railway env change
# applies on the next restart with no code change.
#   SIGNUP_PHONE_LIMIT  — per PHONE, per route, on /signup /waitlist /activate-sms
#       /signup/channel: a script can't text one number over and over by rotating IPs.
#   SIGNUP_GLOBAL_LIMIT — shared across the text-minting routes (/signup /waitlist
#       /activate-sms), all callers together: bounds a random-number blast to this many
#       Twilio sends even when IP attribution is wrong. Launch night peaked at 19
#       sign-ups in 14 min; 300/hour is ~16× that. Raise before a big event, never lower
#       than the per-IP limit.
SIGNUP_PHONE_LIMIT = os.getenv("SIGNUP_PHONE_LIMIT", "3/hour")
SIGNUP_GLOBAL_LIMIT = os.getenv("SIGNUP_GLOBAL_LIMIT", "30/minute;300/hour")
SIDECAR_URL = os.getenv("SIDECAR_URL", "")                       # http://sidecar.railway.internal:8080
INTERNAL_SHARED_SECRET = os.getenv("INTERNAL_SHARED_SECRET", "")  # same value on the sidecar service
SIDECAR_TIMEOUT_S = int(os.getenv("SIDECAR_TIMEOUT_S", "15"))
# ─── Send reliability (2026-09-26) ────────────────────────────────────────────
# A sidecar READ timeout means our request was sent but the ack didn't come back
# in time — Photon may well have delivered the iMessage anyway. Treating that
# like a hard failure double-sends (iMessage lands AND we fall over to SMS) and
# wrongly trips the breaker. When on, a read timeout on the first bubble does NOT
# trip the breaker and does NOT fall over to SMS. A connect failure or a non-2xx
# still does (nothing landed there). Tradeoff: a genuine timeout where the send
# ALSO failed silently leaves that one message undelivered — the rare cost of
# never double-sending. See sms.send_sms.
SIDECAR_TIMEOUT_NO_FAILOVER = os.getenv("SIDECAR_TIMEOUT_NO_FAILOVER", "true").lower() == "true"
# ─── One number: hold on the line during a Photon outage (2026-09-28) ─────────
# Live 2026-09-28 04:44 UTC: Photon's upstream answered "Service temporarily
# unavailable" for ~14 min. The first bubble hard-failed, we fell over to Twilio,
# tripped the breaker, and three green texts landed in the user's OLD thread from
# a different number. For a user who has opted in to their line (imessage_opted_in_at
# set) that line IS their number — so a transient sidecar failure now retries
# briefly on the same line, then HOLDS the message (held_outbound) and the drain
# job delivers it once Photon answers again, prefixed by a light heads-up when it
# waited a while. The breaker is NOT tripped and Twilio is NOT used. The consent
# gate ("Target not allowed") keeps the SMS path: that user has never seen the
# line, so Twilio is the number they're on. Off → the pre-2026-09-28 failover.
IMESSAGE_HOLD_ON_OUTAGE = os.getenv("IMESSAGE_HOLD_ON_OUTAGE", "true").lower() == "true"
# Inline retries on the same line before holding (seconds between attempts).
IMESSAGE_HOLD_RETRY_BACKOFF_S = [float(x) for x in os.getenv("IMESSAGE_HOLD_RETRY_BACKOFF_S", "2,5").split(",") if x.strip()]
# While an outage is flagged (a send just failed transiently), new sends for
# opted-in users skip the inline retries and queue straight behind — one probe
# per drain tick, not every reply burning its own retries.
IMESSAGE_HOLD_OUTAGE_COOLDOWN_S = int(os.getenv("IMESSAGE_HOLD_OUTAGE_COOLDOWN_S", "60"))
# Drain cadence + how long a held message stays deliverable. Proactive types
# (heartbeat, reminder, goodnight, gym beat, session probe) go stale fast — a
# "water break" an hour late is noise, so they expire sooner and are simply
# dropped (Message row → 'failed', never re-sent). Replies wait much longer.
IMESSAGE_HOLD_DRAIN_SECONDS = int(os.getenv("IMESSAGE_HOLD_DRAIN_SECONDS", "30"))
IMESSAGE_HOLD_MAX_AGE_MIN = int(os.getenv("IMESSAGE_HOLD_MAX_AGE_MIN", "720"))
IMESSAGE_HOLD_PROACTIVE_MAX_AGE_MIN = int(os.getenv("IMESSAGE_HOLD_PROACTIVE_MAX_AGE_MIN", "60"))
# The heads-up bubble goes out before the first held message only when it waited
# at least this long — a 20-second blip needs no explanation.
IMESSAGE_HOLD_NOTE_MIN_AGE_S = int(os.getenv("IMESSAGE_HOLD_NOTE_MIN_AGE_S", "120"))
IMESSAGE_HOLD_NOTE = os.getenv(
    "IMESSAGE_HOLD_NOTE",
    "Heads up, my texts got stuck on my end for a bit. All good now, here's what I was going to say",
)
# Suppress a coach reply that is (normalized) identical to the last one sent to
# the same user inside this window — the backstop for the buffer race that
# produced two near-identical turns ("same 4 messages"). See sms._is_duplicate_send.
OUTBOUND_DEDUP_ENABLED = os.getenv("OUTBOUND_DEDUP_ENABLED", "true").lower() == "true"
OUTBOUND_DEDUP_WINDOW_S = int(os.getenv("OUTBOUND_DEDUP_WINDOW_S", "90"))
# Byte-identical is not the only shape the buffer race takes: the coach also sent
# PARAPHRASED near-duplicates moments apart ("got it — so pullups, then u alternate
# bis and back" vs "got it — pullups, then bi/back alternating"). Also suppress a
# reply whose token-set (Jaccard) similarity to the last one is at/above this HIGH
# threshold, within the same window + same user. Conservative by design — genuinely
# distinct replies stay well below it. Fail-open. See sms._is_duplicate_send.
OUTBOUND_NEAR_DEDUP_ENABLED = os.getenv("OUTBOUND_NEAR_DEDUP_ENABLED", "true").lower() == "true"
OUTBOUND_NEAR_DEDUP_THRESHOLD = float(os.getenv("OUTBOUND_NEAR_DEDUP_THRESHOLD", "0.85"))
# A message landing within this many seconds of the buffer timer firing is a
# candidate for the timer-vs-append race; logged for observability. The actual
# absorption is done by the per-timer token guard in message_buffer._flush_buffer.
BUFFER_JOIN_WINDOW_S = float(os.getenv("BUFFER_JOIN_WINDOW_S", "2.0"))
# The inbound buffer is in-memory. Live 2026-10-08 13:44 PT (user 48): a photo landed 2 min
# before a deploy swapped the container; its 45–60s timer died with the process and the turn
# vanished (inbound row stored, no reply, image bytes gone). Two layers:
#   • SIGTERM drain — pending buffers are flushed synchronously before the process exits;
#   • inbound_pending markers — a row per pending turn, cleared at flush; on boot, a marker
#     older than INBOUND_RECOVERY_MIN_AGE_S is an orphan: a TEXT turn is replayed from the
#     stored inbound rows, a PHOTO turn gets one honest "send it again" line (the bytes never
#     persist). Markers older than INBOUND_RECOVERY_MAX_AGE_MIN are dropped.
INBOUND_DRAIN_ON_SIGTERM_ENABLED = os.getenv("INBOUND_DRAIN_ON_SIGTERM_ENABLED", "true").lower() == "true"
INBOUND_RECOVERY_ENABLED = os.getenv("INBOUND_RECOVERY_ENABLED", "true").lower() == "true"
INBOUND_RECOVERY_MIN_AGE_S = int(os.getenv("INBOUND_RECOVERY_MIN_AGE_S", "90"))
INBOUND_RECOVERY_MAX_AGE_MIN = int(os.getenv("INBOUND_RECOVERY_MAX_AGE_MIN", "15"))
# Text burst + photo close together (live 2026-10-02 13:16, 2026-10-01 18:19 — 3 in
# 24h): the photo must ride the SAME turn as the pending texts, not become a second
# turn that restates the outcome. Layer A (message_buffer.buffer_message): a photo
# joining a PENDING text turn folds in and extends that turn to the photo band (a
# photo with a caption included — a trailing "also log this" often follows). A text
# joining a pending photo already folds (the caption's band applies). The #119
# per-timer token is untouched: a flush already in progress keeps its turn and the
# photo starts a fresh one — that residual is what layer B (below) covers.
INBOUND_FOLD_PHOTO_INTO_PENDING_TEXT = os.getenv("INBOUND_FOLD_PHOTO_INTO_PENDING_TEXT", "true").lower() == "true"
# Layer B — restatement guard (agent_loop._apply_restatement_guard): a reactive turn
# that made NO writes (no log/edit/delete/remember… tool succeeded) and whose reply
# restates the outbound sent inside this window — same day-total figure ("N cal",
# "N for the day", "ur at N") or near-dup similarity at/above the threshold — is
# replaced by a minimal ack (👍 tapback on iMessage, else "got it"). A reply with a
# NEW day-total figure, a question, or a correction marker is never suppressed, nor
# is a reply to a question. Below the 0.85 near-dup send guard on purpose: that one
# catches paraphrases; this one catches "same outcome, different words".
OUTBOUND_RESTATEMENT_GUARD_ENABLED = os.getenv("OUTBOUND_RESTATEMENT_GUARD_ENABLED", "true").lower() == "true"
OUTBOUND_RESTATEMENT_WINDOW_S = int(os.getenv("OUTBOUND_RESTATEMENT_WINDOW_S", "180"))
OUTBOUND_RESTATEMENT_NEAR_DUP_THRESHOLD = float(os.getenv("OUTBOUND_RESTATEMENT_NEAR_DUP_THRESHOLD", "0.6"))
OUTBOUND_RESTATEMENT_NOVELTY_GATE_ENABLED = os.getenv("OUTBOUND_RESTATEMENT_NOVELTY_GATE_ENABLED", "true").lower() == "true"
OUTBOUND_RESTATEMENT_NOVEL_WORDS = int(os.getenv("OUTBOUND_RESTATEMENT_NOVEL_WORDS", "10"))
OUTBOUND_RESTATEMENT_SUBSTANTIVE_WORDS = int(os.getenv("OUTBOUND_RESTATEMENT_SUBSTANTIVE_WORDS", "6"))
# Onboarding continuation fold (2026-10-09, founder's own run msgs 5783-5786 / 5797-5801):
# people text in 2-3 rapid bursts; the second text lands while the first turn is still
# generating (or seconds after it flushed) and becomes its own turn → the coach asks the
# same question twice. The buffer marks such a turn `continuation=True` and waits for the
# in-flight turn to finish; the onboarding path then (a) tells the model the previous
# reply already went and it may answer with nothing, and (b) suppresses a reply whose
# question near-duplicates the one just sent (a 👍 tapback goes instead).
ONBOARDING_CONTINUATION_FOLD_ENABLED = os.getenv("ONBOARDING_CONTINUATION_FOLD_ENABLED", "true").lower() == "true"
ONBOARDING_DUP_QUESTION_THRESHOLD = float(os.getenv("ONBOARDING_DUP_QUESTION_THRESHOLD", "0.45"))
ONBOARDING_DUP_QUESTION_WINDOW_S = int(os.getenv("ONBOARDING_DUP_QUESTION_WINDOW_S", "180"))
# Re-asking the half of a multi-field ask the turn left unanswered (while answering the other
# half) is finishing the question, not repeating it (live 2026-10-17, user 40: diet + injuries).
ONBOARDING_HALF_ANSWERED_REASK_ENABLED = os.getenv("ONBOARDING_HALF_ANSWERED_REASK_ENABLED", "true").lower() == "true"
# A same-topic ask is a FOLLOW-UP, not a repeat, when their text was about that topic and the
# field is still open (live 2026-10-28, user 80: "what do u study, and any part time job" →
# "yeah early ass job" → "what's the job, r u on ur feet" was dropped; no question went out).
# Same flag: a shared topic ANSWERED this turn is context when the reply moves on to a new open
# one (user 86, 21:26: "…working at the dining hall, do u end up eating most of ur meals there too?").
ONBOARDING_FOLLOWUP_NOT_REPEAT_ENABLED = os.getenv("ONBOARDING_FOLLOWUP_NOT_REPEAT_ENABLED", "true").lower() == "true"
# Under-18 targets: IOM overweight equation at BMI ≥ 25, the teen PA category (10k steps =
# low active), and a ceiling at the adult path × 1.15 (live 2026-10-17, user 40: 4150 cal).
TEEN_EER_OVERWEIGHT_ENABLED = os.getenv("TEEN_EER_OVERWEIGHT_ENABLED", "true").lower() == "true"
# Ten Haaf (the athlete RMR equation) needs a training history, not a plan: "none"/"beginner"
# stay on Mifflin however many days they plan (live 2026-10-27, user 77: never trained, "6 days"
# → 3100 cal). Ramp: the first target never sits more than 20% above what they say they eat now
# (users.reported_intake, asked at setup / set_targets current_intake); the adaptive cycle grows it.
TEN_HAAF_EXPERIENCE_GATE_ENABLED = os.getenv("TEN_HAAF_EXPERIENCE_GATE_ENABLED", "true").lower() == "true"
TARGET_RAMP_ENABLED = os.getenv("TARGET_RAMP_ENABLED", "true").lower() == "true"
# The step-up from reported intake is for people gaining (founder, 2026-12-05). On a cut the first
# target is the computed deficit, never "what you eat now plus a step". Off = stepped up on a cut too.
TARGET_RAMP_GAIN_ONLY_ENABLED = os.getenv("TARGET_RAMP_GAIN_ONLY_ENABLED", "true").lower() == "true"

# Facts, not orders, batch 1 (founder 2026-12-17: "yeah go ahead and do 1-5"). Five places where every turn carried an
# order now carry the fact: a past event says it has ended; the watch connection says it is not live and no date is
# known; the profile page says what the tool does; the wearable block gives the numbers; a card with no routine saved
# says its exercises are the app's defaults.
PLAIN_FACTS_ENABLED = os.getenv("PLAIN_FACTS_ENABLED", "false").lower() == "true"

# One path for a text Cued starts on its own (outreach.py): the person's state, the situation in full, the coach
# decides and words it, and the decision is recorded. On it so far: the quiet-gym nudge and the pings-paused notice.
OUTREACH_PATH_ENABLED = os.getenv("OUTREACH_PATH_ENABLED", "false").lower() == "true"
GYM_QUIET_ASK_AGAIN_HOURS = float(os.getenv("GYM_QUIET_ASK_AGAIN_HOURS", "3"))

# Situations, not orders (founder 2026-12-16: build the coach's judgment "by removing orders, giving it situations
# instead of verdicts, and measuring with frozen moments").
# EATING_DAY_FACT_ENABLED: the totals show their targets as facts (no code-computed "remaining vs target"), with where
# they are in their own eating day (week_review.eating_day); the log result gives the total without a "left" figure.
# BRIEFING_WATER_COACH_DECIDES_ENABLED: the morning water line is the coach's choice, told whether they have water
# pings on, paused or none; code no longer requires it or adds "big glass of water first" back.
EATING_DAY_FACT_ENABLED = os.getenv("EATING_DAY_FACT_ENABLED", "false").lower() == "true"
BRIEFING_WATER_COACH_DECIDES_ENABLED = os.getenv("BRIEFING_WATER_COACH_DECIDES_ENABLED", "false").lower() == "true"

# One page on each person, rewritten every night from their thread (person_page.py; founder 2026-12-17: "its go on
# the buildings"). PERSON_PAGE_ENABLED writes the pages and shows them in the admin console; nothing that talks to
# people reads them. PERSON_PAGE_SHOWN_ENABLED puts the page in front of the coach on every reply and every check-in
# (agent_loop.build_loop_context), beside the notes it already has, once a few have been read.
PERSON_PAGE_ENABLED = os.getenv("PERSON_PAGE_ENABLED", "false").lower() == "true"
PERSON_PAGE_SHOWN_ENABLED = os.getenv("PERSON_PAGE_SHOWN_ENABLED", "false").lower() == "true"
# Where the coach reads the page, its lessons about that person are kept on the page (WHAT WE GOT WRONG) and leave
# their own list the night a page that had them is saved (person_page.hands_over). The page is read on replies for
# the trial list only, so today this reaches the founder's account and nobody else. Off: lessons stay on the list.
LESSONS_TO_PAGE_ENABLED = os.getenv("LESSONS_TO_PAGE_ENABLED", "true").lower() == "true"
PERSON_PAGE_MODEL = os.getenv("PERSON_PAGE_MODEL", "")          # empty: the coach's own model
PERSON_PAGE_HOUR = int(os.getenv("PERSON_PAGE_HOUR", "4"))      # Pacific; after the night's last texts

# The check-in decision reads who it is texting (checkin_person.py; founder 2026-12-17: "what would a real person,
# not just a coach do"). The "don't ration yourself" paragraph gives way to one that puts the person first; the
# decision is given the page on them, their silence counted, and which kinds of our texts they answer; and in a
# stretch of silence (days 3-7, 7-14, 14-21) at most one text the coach started goes.
# On for everyone since the 2026-12-24 batch (founder: "turn on these"). CHECKIN_READS_PERSON_ENABLED=false puts it back.
CHECKIN_READS_PERSON_ENABLED = os.getenv("CHECKIN_READS_PERSON_ENABLED", "true").lower() == "true"

# A tool's how-to lives on the tool (prompt_tool_rules.py; founder 2026-12-17). The voice file's routing list repeats
# what the tools' own descriptions say; with this on, the bullets named in prompt_tool_rules.DROPS are left out of
# the voice prompt. Batch 1: a time said with a meal, food not eaten yet, a menu to log from, a body-weight number.
# On for everyone since the 2026-12-24 batch (founder: "turn on these"). TOOL_RULES_ON_TOOLS_ENABLED=false puts it back.
TOOL_RULES_ON_TOOLS_ENABLED = os.getenv("TOOL_RULES_ON_TOOLS_ENABLED", "true").lower() == "true"

# ── The flexible workout card (workouts/kinds.py, card_layout.py) ──────────────────────────────────────────────
# Founder, 2026-12-27: "the normal traditional workout logging cards are for people who weight train, however, he
# climbs, and then theres people who mostly run ... we want to make this adaptable and flexible to different goals
# and workouts, and the coach should be able to make changes to the ui to fit their needs". The coach describes the
# card, code draws it. Three switches, one per step that can go to everyone by itself, each off by default and asked
# through trial.on (the founder's account first). With all three off nobody's card, summary or totals change.
#   CARD_ROW_KINDS_ENABLED     a row has a kind (weight x reps, reps, added weight, a timed hold); the card, the
#                              summary and PRs read it; the goal line on top of the card. Code only.
#   CARD_COACH_LAYOUT_ENABLED  the coach's card tools take the kind, and set_card_layout picks what the card shows
#                              (goal line, benchmarks, timer). Tool text: going on for everyone is a batch item.
#   CARD_INTERVALS_ENABLED     distance-and-time rows (400 m in 1:32) and the hold timer.
CARD_ROW_KINDS_ENABLED = os.getenv("CARD_ROW_KINDS_ENABLED", "true").lower() == "true"
CARD_COACH_LAYOUT_ENABLED = os.getenv("CARD_COACH_LAYOUT_ENABLED", "true").lower() == "true"
CARD_INTERVALS_ENABLED = os.getenv("CARD_INTERVALS_ENABLED", "true").lower() == "true"
# Founder, 2026-12-28, on warm-up tags: "can we actually add these". A set can be a warm-up: ticked like any set and
# left out of PRs, totals, set counts, last time and what the next card plans (workouts/warmups.py). The card can
# add a ramp of them to a lift, and with the coach's switch on the coach can plan them. Off by default, the trial
# list first; it needs CARD_ROW_KINDS_ENABLED for the card's side.
CARD_WARMUPS_ENABLED = os.getenv("CARD_WARMUPS_ENABLED", "true").lower() == "true"

# The card in kilograms (workouts/units.py). Founder, 2026-12-27: "can we add some sort of way to switch between lb
# system and kg system". A person picks lb or kg on their own card; pounds stay what is stored and what the coach's
# tools take and give, and the card, its PR lines and bests, the bubble, the summary and the story card show the
# weights in their unit. Off by default and asked through trial.on (the founder's account first), on its own: it does
# not need row kinds. Off, or with nothing chosen, nobody's card or summary changes. Code only.
CARD_UNITS_ENABLED = os.getenv("CARD_UNITS_ENABLED", "true").lower() == "true"

# On for everyone since 2026-12-28 (founder: "lets make this open to everyone"): the five card switches above
# default to true, so every card has row kinds, the coach's layout tool, distance rows and the hold timer, warm-ups
# and the lb/kg switch. The comments above still say what each one does; trial.ON_FOR_EVERYONE lists them.

# The words around a workout card are the coach's (founder, 2026-12-28, on a new person's thread: "getting rid of all
# of the automated messages that get sent out with a card request and when a card is completed. it seems like the ai
# gets very confused and isnt good at following instructions here"). With this on, a card the coach sends goes out
# by itself: no plan text, no demo link, no add-on framing, no tour offer from code; the tool result gives the coach
# what is on the card and why, and its reply is the only words with it. A finished card sends nothing either: no
# summary, no review, no first-workout line. The review still runs, silently, so the next card's numbers move
# (users.training_decisions), and the coach's context shows the finished session (session_ops.recent_close_brief).
# Cards code sends with no coach reply around them (the setup sweep, a re-planned setup card) keep their line.
# Off = the texts as before.
CARD_WORDS_FROM_COACH_ENABLED = os.getenv("CARD_WORDS_FROM_COACH_ENABLED", "true").lower() == "true"
# A first card with nothing known about what they lift goes out with 0 on the loaded lifts for them to fill in, instead
# of the coach asking what they bench first (workouts/start.first_card_zeros). Founder 2026-12-28: "what if we just give
# them the either an empty card or cards with exercises and zeros for place holders".
FIRST_CARD_ZEROS_ENABLED = os.getenv("FIRST_CARD_ZEROS_ENABLED", "true").lower() == "true"
# The places someone trains, and which one each workout is for (training_places.py): replaces the one gym field and the
# one equipment setting for what the coach sees and what a card is built for. Founder 2026-12-28, of "places, not gyms;
# each workout is built for a place; no current-gym setting": "i agree with this". Off for everyone, on for the list.
TRAINING_PLACES_ENABLED = os.getenv("TRAINING_PLACES_ENABLED", "false").lower() == "true"
# The plan card (plan_card.py): at the end of setup, their week as a card that opens their page, with the coach's line
# under it, and the page shows their next workout before its card exists. The extension asked for once, as the first
# thing it gives them. Founder 2026-12-28, on the mockup: "yes" (his number first), and "no" to naming the app it adds.
PLAN_CARD_ENABLED = os.getenv("PLAN_CARD_ENABLED", "true").lower() == "true"   # on for everyone (founder 12-29: "go ahead and do that"; trial.ON_FOR_EVERYONE)
# Everything the watch sends (wearable_full.py): sleep stages, each awake stretch, naps, how regular their nights are,
# heart, breathing, oxygen and skin temperature, the day's movement by zone, and two weeks of nights, kept at the sync
# and put in front of the coach. Founder 2026-12-29: "lets give it all the info that google health currently gives
# us, we need as much as possible for a detailed informed coaching". Off for everyone, on for the list.
WEARABLE_FULL_ENABLED = os.getenv("WEARABLE_FULL_ENABLED", "false").lower() == "true"
# Card pictures in the phone's own appearance (card_theme.py): a page of ours that opens on their phone (the workout
# card, a tapped stat card) says whether it is in light or dark, and the stat, plan and progress card pictures are
# drawn to match. Founder 2026-12-29, on matching each phone's setting: "yes". Off for everyone, on for the list.
CARD_THEME_ENABLED = os.getenv("CARD_THEME_ENABLED", "false").lower() == "true"
# The nights the full read lays out one by one, and the days the sync reaches back the first time it keeps them.
WEARABLE_FULL_NIGHTS = int(os.getenv("WEARABLE_FULL_NIGHTS", "14"))
WEARABLE_FULL_BACKFILL_DAYS = int(os.getenv("WEARABLE_FULL_BACKFILL_DAYS", "30"))

# One view of what went out (went_out.py): the "should we text now?" checks read every text the coach started on its
# own, by its type or by the job that sent it (messages.sender), instead of each keeping its own partial list. With it,
# the anti-stack rule also knows the nightly recap and the card after it, the Sunday review, a gym beat, a workout review
# and the setup steps; the one-text-per-silence ceiling knows a check-in sent as a poll; the last message's count
# leaves out tapbacks and texts that never landed. Off = each check counts what it counted before. Off for everyone,
# on for the list.
SENT_VIEW_GATES_ENABLED = os.getenv("SENT_VIEW_GATES_ENABLED", "false").lower() == "true"
# In RECENT CONVERSATION, each text the coach started says which part sent it and when: "Coach (recap, Mon Dec 29
# 9:06pm): …" (went_out.label). Replies and texts typed by hand stay "Coach:". Every model call that reads the
# conversation sees it: a reply, a check-in, a follow-up, a lookup. Off for everyone, on for the list.
CONVERSATION_WHO_SENT_ENABLED = os.getenv("CONVERSATION_WHO_SENT_ENABLED", "false").lower() == "true"
# The nightly recap is written by the coach (coach_recap.py): the recap job hands the coach the evening as an event, with
# its whole context (what it remembers, its lessons, the conversation) and the day's facts (all four macros, tonight's
# commitments with what was said and the follow-up time apart, every text that went today), and the coach writes it or
# decides on none. A "how did it go" due within the hour of the recap rides in it. Off = the recap's own writer, as
# before. Off for everyone, on for the list.
RECAP_FROM_COACH_ENABLED = os.getenv("RECAP_FROM_COACH_ENABLED", "false").lower() == "true"

# The trial list: the founder's own account (user 51) gets every build that is merged and not yet on for everyone,
# whatever its switch says. Founder, 2026-12-22, on these three: first "only turn them on for me", then "lets just
# turn on all the switches for everyone as well? how bad could that be?"; an audit of the 14 current pages that
# evening found lines the thread does not support on every one. Founder, 2026-12-23, on all ten builds waiting on a
# merge: "test them and then merge them and turn on switches only for me". So the three switches above are off, and
# so is every switch in trial.SWITCHES; the list gets them all (trial.on). Turning one on for everyone is its default
# here, in a daily-batch pull request. Empty the list (PERSON_FIRST_TRIAL_USER_IDS=) to end the trial.
PERSON_FIRST_TRIAL_USER_IDS: frozenset = frozenset(
    int(x) for x in os.getenv("PERSON_FIRST_TRIAL_USER_IDS", "51").replace(" ", "").split(",") if x.isdigit())

# ── A listed set of people answered by an OpenAI model (openai_bridge.py) ────────────────────────────────────
# Founder, 2026-12-24: his own number runs on OpenAI's gpt-6.2-sol, paid from a key with $1,000 of credits, "instead
# of using my own money" (his number was $49 of that week's $210). Replies and check-in decisions for the people
# listed go to OpenAI; everything else about them, and everyone else, stays on Claude and is sent what it was sent
# before. Nothing happens without OPENAI_API_KEY (a Railway secret): the list alone changes nothing. If OpenAI
# cannot answer, that turn is answered by Claude. Empty the list (OPENAI_USER_IDS=) to put everyone back.
# Giving it to anyone else is a change of model for them: a daily-batch pull request with its Changelog line.
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
OPENAI_REPLY_MODEL = os.getenv("OPENAI_REPLY_MODEL", "gpt-6.2-sol")
OPENAI_USER_IDS: frozenset = frozenset(
    int(x) for x in os.getenv("OPENAI_USER_IDS", "51").replace(" ", "").split(",") if x.isdigit())
OPENAI_TIMEOUT_S = float(os.getenv("OPENAI_TIMEOUT_S", "120"))
OPENAI_MAX_RETRIES = int(os.getenv("OPENAI_MAX_RETRIES", "2"))
# The credits on that key, for the admin console's "used so far / left" line. Not a limit enforced here.
OPENAI_CREDITS_USD = float(os.getenv("OPENAI_CREDITS_USD", "1000"))
# The builds of the 2026-12-23 merge that had no switch of their own (trial.py). Off: what was sent before the merge.
# The poll's guide says to offer likely answers as the options, with a way out (imessage_guide.GUESS; founder 12-22).
GUESS_AS_OPTIONS_ENABLED = os.getenv("GUESS_AS_OPTIONS_ENABLED", "true").lower() == "true"       # on for everyone (trial.ON_FOR_EVERYONE)
# The summary writer keeps food numbers as foods eaten before, never as food on hand (app.py; a protein bar last
# eaten abroad was suggested for someone's bag five mornings running).
EATEN_BEFORE_NOT_ON_HAND_ENABLED = os.getenv("EATEN_BEFORE_NOT_ON_HAND_ENABLED", "true").lower() == "true"       # on for everyone (trial.ON_FOR_EVERYONE)
# The background lesson writer on LESSONS_MODEL with the instruction that asks for the miss and the person's words,
# shown the lessons already held, and yielding to a lesson archived this turn (lessons.py). Off: the writer as it was.
LESSONS_FROM_CORRECTIONS_ENABLED = os.getenv("LESSONS_FROM_CORRECTIONS_ENABLED", "true").lower() == "true"       # on for everyone (trial.ON_FOR_EVERYONE)

# The computer's tool tells the coach to reach for it first on the jobs that serve the coaching: a restaurant's own
# nutrition calculator, another school's dining and gym pages, a gym near home over break and its day pass, the
# cheapest place for their protein or groceries (computer.COACHING_JOBS; founder 2026-12-24, "yeah i like these").
# Off: the description everyone has had since 2026-12-14, which leads with study rooms and flights.
COMPUTER_FOR_COACHING_ENABLED = os.getenv("COMPUTER_FOR_COACHING_ENABLED", "false").lower() == "true"
# Before the coach looks anything up or sends its computer it breaks the ask down to the decision behind it and the
# facts that decide it, and it sizes a computer job quick or full (ask_breakdown.py; founder 2026-12-26: "we first
# break down each task. like going back to first principles"). Off: nothing is said and every job is one size.
ASK_BREAKDOWN_ENABLED = os.getenv("ASK_BREAKDOWN_ENABLED", "false").lower() == "true"
# Something they will copy or tap (a link, a code, an address, an email, a number) goes alone in its own text, on
# every path (data_layout.COPYABLE, under the shape pointer every context ends on; founder 2026-12-24, "yeah do this
# also"). Off: nothing is said about it, and a file link the computer's text forgot is added on a new line as before.
COPYABLE_OWN_TEXT_ENABLED = os.getenv("COPYABLE_OWN_TEXT_ENABLED", "true").lower() == "true"
# A finished workout as a 1080x1920 picture made for an Instagram story, in five styles (workouts/share_card.py draws
# it, workouts/share_send.py decides when it goes; founder 2026-12-27: "make some sort of card for workouts that can
# be shared/posted on IG stories when workouts are completed"). iMessage only. Their first finished session gets all
# five and they heart one; after that a session with a PR gets that one; and the coach has a tool to make one when
# asked or to put it on a picture they send. Off: nothing is drawn or sent and the coach has no such tool.
SHARE_CARD_ENABLED = os.getenv("SHARE_CARD_ENABLED", "false").lower() == "true"

# Better meal estimates (2026-12-26, founder: "go ahead and do 1-4"). Four builds, each off by default and asked
# through trial.on (the founder's account first). Off: log_meal, the prompts and the tool results are what they were.
# Measured by scripts/meal_truth.py (meals with known true numbers, run through the coach's real path).
#
# The coach gives each food's amount eaten and the numbers it has with the amount they are for, and code multiplies
# (meal_parts.py). Of the calorie numbers changed after logging in the 30 days to 2026-12-26, a quarter were a clean
# half, double or triple. A correction to the amount is one field, and the row keeps what its numbers are per.
# Measured the same day: with the numbers stated in a text the coach already multiplies correctly (49 of 50 with
# this off), so this is about corrections and a record of where a number came from, not a more accurate first log.
#
# What the four cost, measured the same day against the same turns with them off. Text meals and corrections: the
# same price and the same time. A photo on gpt-6.2-sol: no slower (13.4 s against 15.6 s), 0.3 cent more, a little
# closer. A photo on Opus 5.5: the same price and the same tokens call for call, and 1 to 2 seconds slower
# (10 s to 12 s over 60 plates, 9.5 s to 10.2 s over 9), all of it inside the model calls and not explained.
# Settle that before any of these is on for everyone. When one is, it rides the shared tool list
# (agent_loop.reply_tools), so nobody's tools are sent as their own block.
MEAL_AMOUNTS_ENABLED = os.getenv("MEAL_AMOUNTS_ENABLED", "false").lower() == "true"
# A reference number held here (food_reference.py): USDA's tables in the repository, and the numbers the coach has
# already read off a label or a maker's page, shared. One tool in place of usda_food_lookup, and after a log an
# item on the coach's own estimate is compared with them. Items carry where their numbers came from only with
# MEAL_AMOUNTS_ENABLED, so the comparison and the saving of look-ups need both.
FOOD_REFERENCE_ENABLED = os.getenv("FOOD_REFERENCE_ENABLED", "false").lower() == "true"
# Portions (meal_portions.py): after a log the amounts sized by eye are listed with the calories resting on each,
# largest first, and one short block asks for the size of what they eat from every day to be kept once it is
# known. Nothing is added to a photo turn (two added paragraphs cost thinking time and bought no accuracy).
MEAL_PORTIONS_ENABLED = os.getenv("MEAL_PORTIONS_ENABLED", "false").lower() == "true"
# A texted photo is kept MEAL_PHOTO_KEEP_HOURS so the coach can look at it again when they correct what it read
# (photo_keep.py, tool look_at_photo). Off: the picture is gone when its turn ends, as before.
MEAL_PHOTO_KEPT_ENABLED = os.getenv("MEAL_PHOTO_KEPT_ENABLED", "false").lower() == "true"
MEAL_PHOTO_KEEP_HOURS = float(os.getenv("MEAL_PHOTO_KEEP_HOURS", "6"))
MEAL_PHOTO_KEEP_MAX = int(os.getenv("MEAL_PHOTO_KEEP_MAX", "6"))                 # per person, newest kept
MEAL_PHOTO_KEEP_MAX_EDGE = int(os.getenv("MEAL_PHOTO_KEEP_MAX_EDGE", "1568"))    # px, long edge, as stored

# What the coach saw on each reply turn, kept TURN_CONTEXT_KEEP_DAYS (turn_context.py), so a real moment can be frozen
# exactly for the release check. Read by nothing that talks to people.
TURN_CONTEXT_SAVE_ENABLED = os.getenv("TURN_CONTEXT_SAVE_ENABLED", "false").lower() == "true"
TURN_CONTEXT_KEEP_DAYS = int(os.getenv("TURN_CONTEXT_KEEP_DAYS", "14"))
# The same for each check-in decision (heartbeat._save_seen): the per-person block it was shown, the tools it had,
# and what it chose. So a week of real decisions can be put to another model or a slimmer prompt in an afternoon
# (scripts/checkin_replay.py), where before each idea needed a week of live shadow. Needs TURN_CONTEXT_SAVE_ENABLED.
CHECKIN_CONTEXT_SAVE_ENABLED = os.getenv("CHECKIN_CONTEXT_SAVE_ENABLED", "true").lower() == "true"

# The plan, together (day_one.py plan mode; founder 2026-12-15). The setup close gives the formula's number as a starting
# point to take with a grain of salt; the coach watches (no short/over); after READY_FULL_DAYS full days (or a week with
# READY_MIN_FULL) it proposes a plan built from what they eat, they talk it over, and set_plan sets it when they agree.
FIRST_PLAN_ENABLED = os.getenv("FIRST_PLAN_ENABLED", "false").lower() == "true"
# The plan from facts (day_one.py; founder 2026-12-27): in that step the coach is handed what the formula says they
# burn and what it rests on, what their goal needs, and each day seen with what code can tell about it (the setup day,
# barely logged, typed in later, a public holiday), in place of a number averaged from whatever was logged. It asks
# them how a normal week goes, may set habits first and leave the number for a normal week, and set_plan takes a
# number inside the rules that already exist (day_one.allowed). Off: the step as before.
PLAN_FROM_FACTS_ENABLED = os.getenv("PLAN_FROM_FACTS_ENABLED", "true").lower() == "true"   # on for everyone since 2026-12-29 (trial.ON_FOR_EVERYONE)

# The pace, set with the person (pace.py; founder 2026-12-28). A goal weight and its date are saved when they state
# them; code works back to what that needs a week and a day; the coach prescribes one of three paces and says what it
# costs; the range set_targets and set_plan take follows the pace; with a pace agreed the coach names the days that
# missed the number; and code steps a pace down when the scale or the lifts say it is too much. A number set by hand
# stands (pace.hand_set). On for everyone since 2026-12-29 (founder: "yes"). Off: everything as before.
PACE_WITH_PERSON_ENABLED = os.getenv("PACE_WITH_PERSON_ENABLED", "true").lower() == "true"
# The paces: the most the weekly average weigh-in may fall, in percent of bodyweight a week. Change them here.
PACE_ADULT = {"steady": 0.5, "firm": 0.75, "hard": 1.0}
# Under 18, each pace is also held to a share of what they burn, and the stricter of the two wins. Steady has no
# percent of its own: it is the rule the formula already uses for someone under 18 (10% under their burn). Firm is
# the toned-down push (0.6 since 2026-12-28: at 0.5 it sat within 50 calories of steady for an active teen); hard is the most an under-18 ever gets (never the adult 1%) and is locked behind the sit-down.
PACE_UNDER_18 = {"firm": 0.6, "hard": 0.75}
PACE_UNDER_18_MAX_UNDER_BURN = {"steady": 0.10, "firm": 0.15, "hard": 0.20}
# The floor under a pace is the person's own (founder 2026-12-28: someone who burns 1,300 at rest is not set to 900):
# a share of their resting burn by the plain resting equation (pace.resting). 18 and over: steady and firm never go
# under resting burn; an agreed, time-boxed hard pace may go to 90% of it. Under 18: never under resting burn on any
# pace. And nothing goes under the backstop, because the resting figure is itself an estimate and a wrong height or
# weight on file would otherwise give a silly floor. With the switch off, macro_calculator.CALORIE_FLOOR is as before.
PACE_FLOOR_SHARE_OF_RESTING = {"steady": 1.0, "firm": 1.0, "hard": 0.90}
PACE_FLOOR_SHARE_OF_RESTING_UNDER_18 = {"steady": 1.0, "firm": 1.0, "hard": 1.0}
PACE_FLOOR_BACKSTOP = 1200
# A logged day this close under their floor is not called too little: a day's log is itself an estimate, and a number
# that sits on the floor would otherwise have every day a few calories under it flagged.
PACE_FLOOR_DAY_SLACK = 50
# How long a hard pace runs before it is firm again (never past the goal's date).
PACE_HARD_WEEKS_ADULT = 12
PACE_HARD_WEEKS_UNDER_18 = 6
# Under 18, the hard pace needs weigh-ins on file first: this many different days, at least this far apart end to
# end, inside this many days. Six across two weeks is about every other morning.
PACE_UNLOCK_MIN_WEIGHINS = 6
PACE_UNLOCK_MIN_SPAN_DAYS = 13
PACE_UNLOCK_WEIGHIN_WINDOW_DAYS = 28
# A recorded sit-down opens the hard pace for this many days; after that its numbers are stale and it is had again.
PACE_TALK_GOOD_DAYS = 14
# With a pace agreed, a day this far over the number (as a share of it, and never less than 100 cal) is a miss.
PACE_MISS_MARGIN = 0.10
# A burn measured from their logs and weigh-ins is kept within this share of the estimate before it.
PACE_MEASURED_BURN_MAX_OFF = 0.15

# Easy numbers to remember (macro_calculator.easy_calories / easy_protein): computed targets round calories to the
# nearest 100 and protein up to the next 10. A number they picked themselves is never rounded.
EASY_NUMBERS_ENABLED = os.getenv("EASY_NUMBERS_ENABLED", "false").lower() == "true"

# The quiet-gym nudge is decided and written by the coach (gym_beats.coach_decides): code notices the quiet gym, the
# coach sends nothing (SKIP) or one line naming the session their plan has today (founder 2026-12-15).
GYM_PING_COACH_DECIDES_ENABLED = os.getenv("GYM_PING_COACH_DECIDES_ENABLED", "false").lower() == "true"

# A workout card with no set logged on it is not closed by the 6-hour sweep; it waits up to
# session_ops.UNTOUCHED_KEEP_DAYS for them, and a new card replaces it (live 2026-12-15, user 120).
UNOPENED_CARD_KEEPS_ENABLED = os.getenv("UNOPENED_CARD_KEEPS_ENABLED", "false").lower() == "true"
# A session left open with sets logged on it is a workout that happened: the sweep closes it as done at the time of
# its last set instead of abandoning it. Production, 30 days to 2026-12-18: 3 of 7 sessions with sets on them were
# never closed (the person texted their numbers or tapped some sets and never slid the card shut). User 119 logged
# all 13 sets of a lower day by text on 12-14; it was abandoned six hours later, no workout was on record, and on
# 12-18 he was told "Your last lift was upper, so today is lower".
STALE_SESSION_WITH_SETS_COUNTS_ENABLED = os.getenv("STALE_SESSION_WITH_SETS_COUNTS_ENABLED", "true").lower() == "true"

# Lower activity factors for training days listed on the form (macro_calculator.training_day_factor):
# 1.3 / 1.35 / 1.4 / 1.45 / 1.5 instead of 1.375 / 1.55 / 1.65 / 1.75. New targets only; stored
# targets are not recomputed by this switch. Steps, when known, still decide.
TRAINING_DAY_FACTORS_LOWER_ENABLED = os.getenv("TRAINING_DAY_FACTORS_LOWER_ENABLED", "false").lower() == "true"
# A second look before a text goes out (second_look.py): the nightly recap is read once more against what the coach
# knows (leave-out, day one, the last 7 days, named training days, the time); a reply whose tool results say
# something was NOT done is shown its draft against those results once (agent_loop).
SECOND_LOOK_ENABLED = os.getenv("SECOND_LOOK_ENABLED", "false").lower() == "true"
# Learned, not assumed (2026-12-14, users 128 and 51). CALENDAR_NOT_THEIRS_ENABLED: mark_calendar_entry records an
# entry they say is not theirs (hidden locally, kept out by the sync, their calendar untouched) and the coach phrases
# never-mentioned entries as what the calendar shows. HOW_THEY_TALK_ENABLED: until the coach has learned how someone
# talks, it is told so and given the cautious default. LESSONS_MODEL_GATE_ENABLED: the lesson writer runs after
# every reply and the model decides whether it was a correction (no phrase list).
CALENDAR_NOT_THEIRS_ENABLED = os.getenv("CALENDAR_NOT_THEIRS_ENABLED", "false").lower() == "true"
HOW_THEY_TALK_ENABLED = os.getenv("HOW_THEY_TALK_ENABLED", "false").lower() == "true"
LESSONS_MODEL_GATE_ENABLED = os.getenv("LESSONS_MODEL_GATE_ENABLED", "false").lower() == "true"
INTAKE_ASK_ENABLED = os.getenv("INTAKE_ASK_ENABLED", "true").lower() == "true"   # the setup ask itself
# What they eat, read off their log instead of asked (intake_from_logs.py). Founder 2026-12-10: "do we really need
# to keep asking the 'do you know how many cals you normally eat?' i feel like no one has known and we can find a
# better approach for this that isnt blocking the complete set up thing". On: setup never asks it and does not wait
# for it; once a few full days are logged the coach is shown their real average beside the target.
INTAKE_FROM_LOGS_ENABLED = os.getenv("INTAKE_FROM_LOGS_ENABLED", "false").lower() == "true"
# Intake in the loop (intake.py, founder 2026-11-21): a mid-setup turn is the agent loop's turn
# with the SETUP block in context — every tool the coach has, minus the post-setup ones — instead
# of the separate intake agent (which had no tools: "i can't move us over from my end"). Off by
# default; INTAKE_IN_LOOP_USER_IDS narrows the flag to named users for a staged rollout.
INTAKE_IN_LOOP_ENABLED = os.getenv("INTAKE_IN_LOOP_ENABLED", "false").lower() == "true"
INTAKE_IN_LOOP_USER_IDS = frozenset(
    int(x) for x in os.getenv("INTAKE_IN_LOOP_USER_IDS", "").replace(" ", "").split(",") if x.isdigit())


def parse_since(raw):
    """An ISO time from the environment as a naive UTC datetime (how users.created_at is stored);
    None when unset or unreadable, so a typo opens nothing."""
    from datetime import datetime, timezone
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        t = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t.astimezone(timezone.utc).replace(tzinfo=None) if t.tzinfo else t


# The second door (2026-12-04): a list of ids cannot name someone who signs up and finishes setup
# minutes later. Everyone whose row was created at or after this UTC moment gets the one loop from
# their first text; people already part-way through the old setup stay on it unless named above.
INTAKE_IN_LOOP_SINCE = parse_since(os.getenv("INTAKE_IN_LOOP_SINCE", ""))
# Setup closes with "here's your week one" (week_one.py, build plan step 3.2): two bubbles and one
# question instead of the summary + three program bubbles; the card first when a workout is owed.
# The same group's setup features are coach-led (setup_sequence.coach_led): one short "want to
# connect any of these" message, then the coach brings them up when they fit.
# Only for the people the one loop is on for (the same ids / since doors). Off = today's close.
WEEK_ONE_CLOSE_ENABLED = os.getenv("WEEK_ONE_CLOSE_ENABLED", "false").lower() == "true"
# A question the coach asks mid-sentence after a comma, no "?" ("…berkeley student, what major and
# any part time job") counts as the reply's question, so the always-ask backstop doesn't glue a
# second copy on (live 2026-10-27, user 77: two doubled asks in one setup).
ONBOARDING_EMBEDDED_QUESTION_ENABLED = os.getenv("ONBOARDING_EMBEDDED_QUESTION_ENABLED", "true").lower() == "true"
# First card (live 2026-10-27, user 77): with no split pointer the card is the PROGRAM's day for the
# next session (today's mapped day unless they've trained today, else the next mapped weekday), not
# the cycle's first day; a past-tense report ("this morning i did…") never lands inside a planned
# setup card — it logs on its own and the waiting card is re-planned to the next day in place.
SETUP_CARD_PROGRAM_DAY_ENABLED = os.getenv("SETUP_CARD_PROGRAM_DAY_ENABLED", "true").lower() == "true"
PAST_REPORT_SKIPS_PLANNED_CARD_ENABLED = os.getenv("PAST_REPORT_SKIPS_PLANNED_CARD_ENABLED", "true").lower() == "true"
# Whether code itself re-plans that waiting card and texts a line about it when they log today's session (the
# 2026-10-27 step above). Off: the coach is told the card is still waiting, what day it is and when it went out, and
# decides whether to change it (start_workout_session with reuse_from) and what to say. Production 2026-12-30: a
# full body card from three days before was still waiting; he logged legs, and code sent "You already got full body
# in today, so your card's now upper day for 8am" with a new card he had not asked for.
SETUP_CARD_REPLAN_BY_CODE_ENABLED = os.getenv("SETUP_CARD_REPLAN_BY_CODE_ENABLED", "false").lower() == "true"
# Live 2026-10-27 (user 77): a lift text that REPORTS a finished session ("this morning I did 3x10…",
# "all time PRs…") confirms the day's workout but no longer sets session_state at_gym; a mid-turn
# "No… It's Tuesday lunch" is flagged to the coach as a CORRECTION to act on, never [silent].
AT_GYM_SKIPS_PAST_REPORT_ENABLED = os.getenv("AT_GYM_SKIPS_PAST_REPORT_ENABLED", "true").lower() == "true"
CONTINUATION_CORRECTION_HINT_ENABLED = os.getenv("CONTINUATION_CORRECTION_HINT_ENABLED", "true").lower() == "true"
# The brief's "those days work?" takes a bare yes/no only while the brief is still the newest asking
# outbound AND the text is one short clause; a list of days / a swap keeps the 48h window (live
# 2026-10-27, user 77: "Ok. Also as a heads up, I will be dropping Eleng 105…" 47 min later → "locked in").
PROGRAM_DAYS_REPLY_BOUNDS_ENABLED = os.getenv("PROGRAM_DAYS_REPLY_BOUNDS_ENABLED", "true").lower() == "true"
# The PROGRAM block's "today" follows the split pointer (what the card builder would build), naming
# the calendar slot when they differ. Live 2026-10-28 (user 77): push done on the calendar's pull
# day → the briefing said "legs at 8" (calendar), the card would build pull (pointer), the loop
# said "u missed yesterday" — three stories about one day.
PROGRAM_BLOCK_FOLLOWS_POINTER_ENABLED = os.getenv("PROGRAM_BLOCK_FOLLOWS_POINTER_ENABLED", "true").lower() == "true"
# The DAY TOTAL NOW suffix names the EVENING meal (local hour ≥ EVENING_MEAL_LOCAL_HOUR) as the one
# where the protein gap gets said, when the gap is real (≥ EVENING_PROTEIN_GAP_MIN_G and ≥ 15% of
# the target). Live 2026-10-28 18:16 (user 77): dinner logged, 44g short, both bubbles calories only.
# RETIRED 2026-12-16 (default off). It ordered the coach, on any meal logged after EVENING_MEAL_LOCAL_HOUR, to say
# "they're Ng short … say the gap now". Live 12-15 (user 108, who eats most of her food after 10pm): "You're 33g short
# on protein" at 8:22pm; and it overrode the off-plan floors for someone eating far under target. Replaced by a fact:
# where they are in their eating day (EATING_DAY_FACT_ENABLED). The coach decides when a gap is worth saying.
EVENING_PROTEIN_NUDGE_ENABLED = os.getenv("EVENING_PROTEIN_NUDGE_ENABLED", "false").lower() == "true"
EVENING_MEAL_LOCAL_HOUR = int(os.getenv("EVENING_MEAL_LOCAL_HOUR", "17"))
EVENING_PROTEIN_GAP_MIN_G = int(os.getenv("EVENING_PROTEIN_GAP_MIN_G", "20"))
# "never used a bar" / "machines only" / "scared of the bar" → users.equipment = machines, so every
# card (not just a one-off) is machine-based (live 2026-10-17, user 40: wrist surgery, barbell card).
EQUIPMENT_PREFERENCE_CAPTURE_ENABLED = os.getenv("EQUIPMENT_PREFERENCE_CAPTURE_ENABLED", "true").lower() == "true"
BUFFER_INFLIGHT_WAIT_S = float(os.getenv("BUFFER_INFLIGHT_WAIT_S", "90"))
# Burst replay (live 2026-10-10 02:33, user 49): three texts in 18s. The first turn's model
# saw all three in the thread and answered them (it even pegged sleep itself, 11/3); then
# each held text was replayed as its own turn — a second peg with different numbers
# (code's 11/2), and 58s later "it's late. go sleep, we can do all this tomorrow" to
# "look at the time rn", right after the rundown said "ask me anything".
#   ONBOARDING_BURST_SCAN_ENABLED — the code sleep classifier reads the whole unanswered
#   burst (every inbound since the coach's last text), so the estimate is pinned and
#   stated ONCE, by code, in the turn that answers the burst; a continuation turn that
#   completes onboarding skips the reaction bubble (the previous reply WAS the reaction)
#   and sends the summary only.
#   CONTINUATION_LOOP_BLOCK_ENABLED — the coach loop learns that a turn is a continuation:
#   a CONTINUATION block quotes the reply that already went out after this text; when it
#   covers it, the model answers [silent] and code puts a 👍 on the text instead.
ONBOARDING_BURST_SCAN_ENABLED = os.getenv("ONBOARDING_BURST_SCAN_ENABLED", "true").lower() == "true"
CONTINUATION_LOOP_BLOCK_ENABLED = os.getenv("CONTINUATION_LOOP_BLOCK_ENABLED", "true").lower() == "true"
# Sleep: asked ONCE as a rough range; a qualitative answer ("hella late", "all over the
# place") pins an estimate in code, the reply says the assumption, and the field never
# blocks completion. Measured sleep (wearable) overrides it later.
ONBOARDING_SLEEP_ESTIMATE_ENABLED = os.getenv("ONBOARDING_SLEEP_ESTIMATE_ENABLED", "true").lower() == "true"
# "I already told you (about the knees)" when injuries is the open field → the joint
# work-around already in memory is the answer (live 2026-10-11 19:07, user 50).
ONBOARDING_INJURIES_FROM_MEMORY_ENABLED = os.getenv("ONBOARDING_INJURIES_FROM_MEMORY_ENABLED", "true").lower() == "true"
# While fields are unknown every onboarding reply carries a question; a model reply with
# none gets the next field's plain ask appended (founder, 2026-10-13: "no question with
# that message puts the whole thing on the user").
ONBOARDING_ALWAYS_ASK_ENABLED = os.getenv("ONBOARDING_ALWAYS_ASK_ENABLED", "true").lower() == "true"
# "mon thru sat" is six days (build simulation 2026-12-04: stored as "mon,sat" → a 2-day program),
# and a day named as the rest day is not a training day. Off = list the day names seen.
DAY_RANGE_PARSE_ENABLED = os.getenv("DAY_RANGE_PARSE_ENABLED", "true").lower() == "true"
# Naming weekdays is not asking to train on them (workouts.program.reads_as_days_request; sim
# 2026-12-04: "the card says tue … tomorrows wed" rebuilt the program on tue/wed). Off = any two
# weekdays in a reply to the week are taken as the new days, as before.
PROGRAM_DAYS_MENTION_GUARD_ENABLED = os.getenv("PROGRAM_DAYS_MENTION_GUARD_ENABLED", "true").lower() == "true"
# Setup never asks the same thing forever (build simulation 2026-12-04: "also, roughly how many
# steps u get in a day?" glued onto 29 replies in a row after "ill check steps later"). The
# backstop never appends an ask the coach has already made ONBOARDING_ASK_LIMIT times, and a
# step count stops being required after ONBOARDING_STEPS_OPTIONAL_AFTER_ASKS asks (the calorie
# math falls back to how active they said they are).
ONBOARDING_ASK_LIMIT_ENABLED = os.getenv("ONBOARDING_ASK_LIMIT_ENABLED", "true").lower() == "true"
ONBOARDING_ASK_LIMIT = int(os.getenv("ONBOARDING_ASK_LIMIT", "2"))
ONBOARDING_STEPS_OPTIONAL_AFTER_ASKS = int(os.getenv("ONBOARDING_STEPS_OPTIONAL_AFTER_ASKS", "2"))
# A workout asked for during setup is owed until it is sent (build simulation 2026-12-04: "im at
# the gym rn can i get a workout" → one card question → four more setup questions before the
# card). A clear request in the last WINDOW minutes still counts on the turns after it.
ONBOARDING_WORKOUT_ASK_STICKS_ENABLED = os.getenv("ONBOARDING_WORKOUT_ASK_STICKS_ENABLED", "true").lower() == "true"
ONBOARDING_WORKOUT_ASK_WINDOW_MIN = int(os.getenv("ONBOARDING_WORKOUT_ASK_WINDOW_MIN", "30"))
# The stated sleep guess is code's numbers (live 2026-10-13: code pinned 9/1, the reply said 11/2).
ONBOARDING_SLEEP_CLAUSE_IN_CODE_ENABLED = os.getenv("ONBOARDING_SLEEP_CLAUSE_IN_CODE_ENABLED", "true").lower() == "true"
# iMessage typing bubble from the moment an inbound is buffered until the reply lands
# (typing_indicator.py). ON by default (ships on + instrumented: grep TYPING_SIGNAL);
# reactive replies only.
# The heartbeat is separate and OFF: decide() may choose silence, and a bubble that
# appears and then nothing arrives reads as a glitch — founder's call after feeling it.
TYPING_INDICATOR_ENABLED = os.getenv("TYPING_INDICATOR_ENABLED", "true").lower() == "true"
# Typing dots, made dependable (founder 2026-12-17, his top speed item). Measured 12-13 → 12-17:
#   - 30% of typing requests "timed out" at 2s, but the sidecar completed every one of them (195 of
#     195; median 2.2s, max 3.8s). The dots showed; we had only stopped waiting. So: a longer wait
#     (TYPING_SIGNAL_TIMEOUT_S) and one more try on a real failure (TYPING_SIGNAL_RETRIES).
#   - the dots were asked for once when a reply began and never again, and iMessage takes them down
#     when a tapback lands or after a while. So: re-asserted every TYPING_REASSERT_S while the reply is
#     being written, up to TYPING_KEEP_MAX_S, and right after a tapback; released just before the send.
#     TYPING_REASSERT_S=0 turns the re-assert off.
# The sidecar side of the same work (one Photon call per request instead of three; dots started the
# moment a text arrives) is in spectrum-sidecar/src/index.ts.
TYPING_SIGNAL_TIMEOUT_S = float(os.getenv("TYPING_SIGNAL_TIMEOUT_S", "4"))
TYPING_SIGNAL_RETRIES = int(os.getenv("TYPING_SIGNAL_RETRIES", "1"))
TYPING_REASSERT_S = float(os.getenv("TYPING_REASSERT_S", "8"))
TYPING_KEEP_MAX_S = float(os.getenv("TYPING_KEEP_MAX_S", "120"))
# Tapback reactions + threaded replies as coach tools (agent_tools.REACT_TOOL /
# THREAD_REPLY_TOOL), offered only when the user's resolved channel is iMessage.
# The WHEN rules live in voice.md; the never-a-strike rule in engagement_tracker.
IMESSAGE_REACTIONS_ENABLED = os.getenv("IMESSAGE_REACTIONS_ENABLED", "true").lower() == "true"
# Their tapbacks on our texts: kept on the text, and a turn when one answers something (tapbacks.py).
TAPBACKS_ENABLED = os.getenv("TAPBACKS_ENABLED", "true").lower() == "true"
TYPING_INDICATOR_HEARTBEAT = os.getenv("TYPING_INDICATOR_HEARTBEAT", "false").lower() == "true"
# "Read 11:04" on the user's message the moment it is logged (read_receipts.py),
# re-asserted when generation begins. ON by default; every reactive path incl. the ack 👍.
READ_RECEIPTS_ENABLED = os.getenv("READ_RECEIPTS_ENABLED", "true").lower() == "true"

SPECTRUM_PROJECT_ID = os.getenv("SPECTRUM_PROJECT_ID", "")
SPECTRUM_PROJECT_SECRET = os.getenv("SPECTRUM_PROJECT_SECRET", "")
SPECTRUM_API_URL = os.getenv("SPECTRUM_API_URL", "https://spectrum.photon.codes")
PHOTON_TIMEOUT_S = int(os.getenv("PHOTON_TIMEOUT_S", "10"))
